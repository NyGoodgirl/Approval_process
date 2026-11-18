"""Test: find the hr source of a company, and the blank-Source path of the SharePoint sync.

Read-only. Needs the wide tables and the hr views of datatank_thai, and registered sources
NON_SAP_UPPC (company 6590) and SAP_0740 (company 0740).

  1 classify         : view names -> source / system / id column (demo views, sap_no_company ignored)
  2 resolve (pure)   : one source, none, several
  3 discovery        : the real hr schema gives 6590 -> NON_SAP_UPPC and 0740 -> SAP_0740
  4 check            : a view of the wrong shape is refused before registering
  5 blank Source     : resolved from Company + System; unknown company / wrong system / blank
                       system are rejected with a reason; explicit Source rows pass through
  6 registration     : a source that is not registered yet is planned (nothing written),
                       refused when the check fails, refused when auto-register is off

Run: py tests/test_source_discovery.py
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))

from _db import connect  # noqa: E402
import source_discovery as sd  # noqa: E402
import source_registration as sr  # noqa: E402
import sync_routing_from_sharepoint as sy  # noqa: E402

_PASS, _FAIL = [], []


def _check(name, cond, detail=""):
    (_PASS if cond else _FAIL).append(name)
    print(f"  {'PASS' if cond else 'FAIL'} {name} {detail}")


def _item(item_id, company, system, source=""):
    return {"item_id": item_id, "source": source, "company": company, "system": system,
            "owner": "a@example.com", "admin": "", "active": True, "company_name": "X",
            "short_name": "", "modified_by": "", "sync_status": "", "sync_message": ""}


def main() -> int:
    # 1) classify (pure)
    c = sd.classify("v_sap_0740")
    _check("classify sap", c == sd.Candidate("SAP_0740", "SAP", "hr.v_sap_0740", "personnel_number"), f"({c})")
    c = sd.classify("v_non_sap_uppc")
    _check("classify non-sap", c == sd.Candidate("NON_SAP_UPPC", "NON_SAP", "hr.v_non_sap_uppc",
                                                  "scg_employee_id"), f"({c})")
    ignored = ["v_sap_no_company", "v_demo21_emp_current", "v_demo21_sap_0250_current",
               "test_view_table", "sap_0740", "v_sap_", "v_non_sap_", "v_sap_07x40", "v_sap_0740; DROP"]
    _check("other names are not candidates", all(sd.classify(n) is None for n in ignored),
           f"({[n for n in ignored if sd.classify(n)]})")

    # 2) resolve (pure)
    a = sd.Candidate("SAP_1", "SAP", "hr.v_sap_1", "personnel_number")
    b = sd.Candidate("SAP_2", "SAP", "hr.v_sap_2", "personnel_number")
    cmap = {("SAP", "1"): [a], ("SAP", "9"): [a, b]}
    _check("resolve one", sd.resolve(cmap, "1", "SAP") == (a, ""))
    got, why = sd.resolve(cmap, "2", "SAP")
    _check("resolve none -> reason", got is None and "ไม่พบข้อมูลของบริษัท 2" in why, f"({why})")
    got, why = sd.resolve(cmap, "1", "NON_SAP")
    _check("resolve respects System", got is None, f"({why})")
    got, why = sd.resolve(cmap, "9", "SAP")
    _check("resolve several -> asks for Source", got is None and "SAP_1" in why and "SAP_2" in why, f"({why})")

    conn = connect()
    try:
        cur = conn.cursor()

        # 3) discovery on the real hr schema
        cands = sd.list_candidates(cur)
        keys = {x.source_key for x in cands}
        _check("hr candidates include the known sources", {"SAP_0740", "NON_SAP_UPPC"} <= keys, f"({sorted(keys)})")
        _check("no demo / no_company object is a candidate",
               not any("DEMO" in k.upper() or "NO_COMPANY" in k.upper() for k in keys))
        cmap, warns = sd.company_map(cur, cands)
        _check("company map has no read warnings", warns == [], f"({warns})")
        r1, _ = sd.resolve(cmap, "6590", "NON_SAP")
        r2, _ = sd.resolve(cmap, "0740", "SAP")
        _check("6590 -> NON_SAP_UPPC", r1 is not None and r1.source_key == "NON_SAP_UPPC")
        _check("0740 -> SAP_0740", r2 is not None and r2.source_key == "SAP_0740")
        r3, why3 = sd.resolve(cmap, "6590", "SAP")
        _check("6590 is not a SAP company", r3 is None, f"({why3})")

        # 4) the check refuses a view of the wrong shape (and never writes)
        n = sr.check_registration(cur, "SAP_0740", "SAP", "hr.v_sap_0740", "personnel_number")
        _check("check passes for a real SAP view", n == 312, f"({n} data columns)")
        try:
            sr.check_registration(cur, "SAP_0740", "NON_SAP", "hr.v_sap_0740", "personnel_number")
            _check("check refuses a SAP view against the non-SAP tables", False)
        except sr.RegistrationError as exc:
            _check("check refuses a SAP view against the non-SAP tables", "ไม่ตรงกับตาราง snapshot" in str(exc),
                   f"({str(exc)[:70]})")
        try:
            sr.check_registration(cur, "bad key", "SAP", "hr.v_sap_0740", "personnel_number")
            _check("check refuses a bad source key", False)
        except sr.RegistrationError:
            _check("check refuses a bad source key", True)

        # 5) blank Source rows
        known = sy.load_sources(conn)
        cur.execute("SELECT COUNT(*) FROM approval.source_registry")
        reg_before = cur.fetchone()[0]
        items = [
            _item("1", "0740", "SAP"),                         # -> SAP_0740
            _item("2", "6590", "NON_SAP"),                     # -> NON_SAP_UPPC
            _item("3", "9999", "SAP"),                         # no such company
            _item("4", "6590", "SAP"),                         # right company, wrong System
            _item("5", "0740", ""),                            # System missing
            _item("6", "0740", "SAP", source="SAP_0740"),     # explicit Source: untouched
            _item("7", "", "SAP"),                             # no company: left to validate_items
        ]
        out, bad, to_reg, auto = sy.resolve_blank_sources(conn, items, known)
        by_id = {r.item_id: r.reason for r in bad}
        _check("blank rows resolved to the right source", auto == {"1": "SAP_0740", "2": "NON_SAP_UPPC"}, f"({auto})")
        _check("resolved rows carry the Source", {x["item_id"]: x["source"] for x in out}.get("1") == "SAP_0740"
               and {x["item_id"]: x["source"] for x in out}.get("2") == "NON_SAP_UPPC")
        _check("unknown company rejected with a reason", "ไม่พบข้อมูลของบริษัท 9999" in by_id.get("3", ""),
               f"({by_id.get('3')})")
        _check("wrong System rejected", "ไม่พบข้อมูลของบริษัท 6590" in by_id.get("4", ""), f"({by_id.get('4')})")
        _check("blank System rejected", "System ต้องเป็น" in by_id.get("5", ""), f"({by_id.get('5')})")
        _check("explicit Source and blank company pass through",
               {x["item_id"] for x in out} == {"1", "2", "6", "7"}, f"({[x['item_id'] for x in out]})")
        _check("explicit row not auto", "6" not in auto)
        _check("nothing to register when the sources already exist", to_reg == {})
        # blank company still ends as a rejection in validate_items
        ok, bad2 = sy.validate_items([x for x in out if x["item_id"] == "7"], sources=known, resolve=None)
        _check("blank company rejected by validate_items",
               not ok and bad2 and bad2[0].reason == "ต้องระบุ Company", f"({[b.reason for b in bad2]})")

        # 6) a source that is not registered yet (pretend: registry lookup finds nothing)
        real_get = sr.get_registered
        real_check = sr.check_registration
        try:
            sr.get_registered = lambda cur_, key: None
            out, bad, to_reg, auto = sy.resolve_blank_sources(conn, [_item("1", "0740", "SAP")], [])
            _check("new source is planned for registration", list(to_reg) == ["SAP_0740"] and not bad,
                   f"({list(to_reg)} {[b.reason for b in bad]})")
            out, bad, to_reg, auto = sy.resolve_blank_sources(conn, [_item("1", "0740", "SAP")], [],
                                                              auto_register=False)
            _check("auto-register off -> rejected", len(bad) == 1 and "ปิดการลงทะเบียนอัตโนมัติ" in bad[0].reason
                   and not to_reg, f"({[b.reason for b in bad]})")

            def refuse(*_a, **_k):
                raise sr.RegistrationError("ขาดคอลัมน์: x")
            sr.check_registration = refuse
            out, bad, to_reg, auto = sy.resolve_blank_sources(conn, [_item("1", "0740", "SAP")], [])
            _check("failed check -> rejected, not registered",
                   len(bad) == 1 and "ลงทะเบียน SAP_0740 อัตโนมัติไม่ได้" in bad[0].reason and not to_reg,
                   f"({[b.reason for b in bad]})")
        finally:
            sr.get_registered, sr.check_registration = real_get, real_check

        # an inactive registry row must not be revived by a list row
        real_get = sr.get_registered
        try:
            sr.get_registered = lambda cur_, key: ("SAP", "hr.v_sap_0740", "WIDE", False)
            out, bad, to_reg, auto = sy.resolve_blank_sources(conn, [_item("1", "0740", "SAP")], [])
            _check("inactive registry row -> rejected", len(bad) == 1 and "active = 0" in bad[0].reason,
                   f"({[b.reason for b in bad]})")
        finally:
            sr.get_registered = real_get

        cur.execute("SELECT COUNT(*) FROM approval.source_registry")
        reg_after = cur.fetchone()[0]
        _check("the test wrote nothing to source_registry", reg_after == reg_before,
               f"({reg_before} -> {reg_after})")
    finally:
        conn.close()

    print(f"\n{len(_PASS)} passed, {len(_FAIL)} failed")
    return 0 if not _FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
