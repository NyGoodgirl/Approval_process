"""Create the SharePoint lists used by the approval system (idempotent).

  Approver Config : Company, CompanyName, ShortName, System, DataOwnerEmail,
                    AdminEmail, Active, SyncStatus, SyncMessage

One row per company; everything a user edits lives in this list.
  ApprovalLog     : event_id, request_id, cycle_id, card_version, action, responded_at,
                    responder_email, process_status
Power Automate adds one item per card recipient (action=pending) and updates it on click;
src/callback_app.py reads the items, records the result and deletes them. Give Power Automate's connection add-only access to this list.
Existing lists are kept; only the list, missing columns and missing rows are added.
Rows are seeded from the current approval.routing_rule joined to data/Companycode-name.xlsx
(for company name, short name and SAP/NON_SAP). Nothing is overwritten.

Needs the Entra app (SP_CLIENT_ID) to be allowed to create lists on the site, e.g.
Sites.Manage.All, or Sites.Selected granted with the "write"/"owner" role on this site.

Run:
  py scripts/setup_sharepoint_lists.py --dry-run
  py scripts/setup_sharepoint_lists.py
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))

from sync_routing_from_sharepoint import (  # noqa: E402
    COL_ACTIVE, COL_ADMIN, COL_COMPANY, COL_MASTER_NAME, COL_MASTER_SHORT,
    COL_MASTER_SYSTEM, COL_OWNER, COL_SYNC_MESSAGE, COL_SYNC_STATUS, Graph,
    _GRAPH)

_XLSX = _ROOT / "data" / "Companycode-name.xlsx"


def _text(name: str, display: str, **extra: Any) -> dict:
    return {"name": name, "displayName": display, "text": {}, **extra}


def _choice(name: str, display: str, choices: List[str], **extra: Any) -> dict:
    return {"name": name, "displayName": display,
            "choice": {"allowTextEntry": False, "choices": choices,
                       "displayAs": "dropDownMenu"}, **extra}


def _person(name: str, display: str, **extra: Any) -> dict:
    return {"name": name, "displayName": display,
            "personOrGroup": {"allowMultipleSelection": False,
                              "chooseFromType": "peopleOnly"}, **extra}


def config_columns() -> List[dict]:
    return [
        _text(COL_COMPANY, "Company", required=True,
              description="Company code เช่น 0740"),
        _text(COL_OWNER, "Data Owner Email", required=True,
              description="อีเมลคนที่รับการ์ดและกดอนุมัติ (1 คน)"),
        _text(COL_ADMIN, "Admin Email",
              description="อีเมล admin ที่กดแทน owner ได้ (1 คน ไม่บังคับ)"),
        {"name": COL_ACTIVE, "displayName": "Active", "boolean": {},
         "defaultValue": {"value": "1"}},
        _text(COL_MASTER_NAME, "Company Name", required=True),
        _text(COL_MASTER_SHORT, "Short Name"),
        _choice(COL_MASTER_SYSTEM, "System", ["SAP", "NON_SAP"], required=True),
        _text(COL_SYNC_STATUS, "Sync Status", description="ระบบเขียน ห้ามแก้"),
        _text(COL_SYNC_MESSAGE, "Sync Message", description="ระบบเขียน ห้ามแก้"),
    ]


def results_columns() -> List[dict]:
    return [
        _text("event_id", "event_id", description="event_id จาก payload การ์ดของผู้รับคนนั้น (PA เขียน)"),
        _text("request_id", "request_id", description="request_id จาก payload การ์ด (PA เขียน)"),
        _text("cycle_id", "cycle_id", description="cycle_id จาก payload การ์ด (PA เขียน)"),
        {"name": "card_version", "displayName": "card_version", "number": {"decimalPlaces": "none"}},
        _choice("action", "action", ["pending", "approve", "reject", "no_response", "error"],
                description="PA เขียน: pending ตอนส่งการ์ด → approve/reject ตอนกด หรือ no_response/error",
                defaultValue={"value": "pending"}),
        {"name": "responded_at", "displayName": "responded_at",
         "dateTime": {"displayAs": "default", "format": "dateTime"},
         "description": "PA เขียนตอนผู้รับกด (เวลาปัจจุบัน) ใช้เรียงลำดับ ใครกดก่อนชนะ"},
        _text("responder_email", "responder_email", description="อีเมลคนที่กด (PA เขียน)"),
        _choice("process_status", "process_status", ["new", "recorded", "failed"],
                description="ระบบเขียน ห้ามแก้ (PA ปล่อยว่าง): recorded = บันทึก DB แล้ว รอส่งอีเมล/ลบ, "
                            "failed = บันทึก DB ไม่สำเร็จ ลองใหม่",
                defaultValue={"value": "new"}),
    ]
class Provisioner(Graph):
    def post(self, url: str, body: dict) -> dict:
        r = self._requests.post(url, headers=self._h, json=body, timeout=60)
        if not r.ok:
            raise RuntimeError(f"POST {url.replace(_GRAPH, '')} -> {r.status_code}: {r.text[:300]}")
        return r.json()

    def patch(self, url: str, body: dict) -> dict:
        r = self._requests.patch(url, headers=self._h, json=body, timeout=60)
        if not r.ok:
            raise RuntimeError(f"PATCH {url.replace(_GRAPH, '')} -> {r.status_code}: {r.text[:300]}")
        return r.json()

    def find_list(self, name: str) -> Optional[dict]:
        url = f"{_GRAPH}/sites/{self.site_id}/lists"
        for lst in self._pages(url, {"$select": "id,name,displayName"}):
            if lst.get("displayName") == name or lst.get("name") == name:
                return lst
        return None

    def column_names(self, list_id: str) -> set:
        url = f"{_GRAPH}/sites/{self.site_id}/lists/{list_id}/columns"
        return {c["name"] for c in self._pages(url, {"$select": "name"})}


def ensure_list(p: Provisioner, name: str, columns: List[dict], dry: bool) -> Optional[str]:
    lst = p.find_list(name)
    if lst is None:
        print(f"  [CREATE list] {name}")
        if dry:
            for c in columns:
                print(f"    [ADD column] {c['name']}")
            return None
        lst = p.post(f"{_GRAPH}/sites/{p.site_id}/lists", {
            "displayName": name, "list": {"template": "genericList"}})
    else:
        print(f"  [EXISTS list] {name}")
    list_id = lst["id"]
    have = p.column_names(list_id)
    for c in columns:
        if c["name"] in have:
            continue
        print(f"    [ADD column] {c['name']}")
        if not dry:
            p.post(f"{_GRAPH}/sites/{p.site_id}/lists/{list_id}/columns", c)
    return list_id


def relax_title(p: Provisioner, list_id: str) -> None:
    """These lists do not use Title, so make it optional (best effort)."""
    try:
        p.patch(f"{_GRAPH}/sites/{p.site_id}/lists/{list_id}/columns/Title", {"required": False})
    except Exception as exc:  # noqa: BLE001
        print(f"    [WARN] ตั้ง Title เป็น optional ไม่ได้ ({str(exc)[:120]}) — ตั้งเองใน List settings")


def retire_person_columns(p: Provisioner, list_id: str, name: str, dry: bool) -> None:
    """Drop the old Person columns (replaced by email columns) when the list holds no rows."""
    old = {"DataOwner", "Admin"}
    have = p.column_names(list_id) & old
    if not have:
        return
    if p.list_items(name):
        print(f"    [SKIP] ยังมีข้อมูลใน {name} — ไม่ลบคอลัมน์ Person เดิม {sorted(have)}")
        return
    for col in sorted(have):
        print(f"    [DROP column] {col} (Person เดิม)")
        if dry:
            continue
        r = p._requests.delete(
            f"{_GRAPH}/sites/{p.site_id}/lists/{list_id}/columns/{quote(col)}",
            headers=p._h, timeout=30)
        if not r.ok:
            print(f"    [WARN] ลบคอลัมน์ {col} ไม่ได้: {r.status_code}")


def seed_config(p: Provisioner, list_id: str, name: str, dry: bool) -> None:
    """Fill Approver Config from the current routing_rule rows (skips rows already listed)."""
    from _db import connect

    master = {c["Title"]: c for c in read_companies()}
    have = set()
    backfill = []
    for it in p.list_items(name):
        f = it.get("fields", {})
        company = str(f.get(COL_COMPANY, "")).strip()
        have.add(company)
        m = master.get(company)
        if m and not f.get(COL_MASTER_SHORT) and m[COL_MASTER_SHORT]:
            backfill.append((it["id"], m[COL_MASTER_SHORT]))
    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT source_key, routing_value, approver_upn, admin_upn, active "
                    "FROM [approval].[routing_rule] ORDER BY source_key, routing_value")
        rules = cur.fetchall()
    finally:
        conn.close()
    todo, skipped = [], []
    for source, company, owner, admin, active in rules:
        m = master.get(company)
        if m is None:
            skipped.append(company)
        elif company not in have:
            have.add(company)  # one row per company, even when several rules exist for it
            todo.append((company, owner, admin, active, m))
    print(f"  Approver Config: เพิ่ม {len(todo)} แถว จาก routing_rule"
          + (f" (ข้ามเพราะไม่มีชื่อบริษัทใน data/Companycode-name.xlsx: {', '.join(skipped)})" if skipped else ""))
    print(f"  เติม Short Name ให้แถวเดิม {len(backfill)} แถว")
    if dry:
        return
    for item_id, short in backfill:
        p.patch(f"{_GRAPH}/sites/{p.site_id}/lists/{list_id}/items/{item_id}/fields",
                {COL_MASTER_SHORT: short})
    for company, owner, admin, active, m in todo:
        p.post(f"{_GRAPH}/sites/{p.site_id}/lists/{list_id}/items", {"fields": {
            "Title": f"{company} - {m[COL_MASTER_NAME]}",
            COL_COMPANY: company,
            COL_OWNER: (owner or "").strip(), COL_ADMIN: (admin or "").strip(),
            COL_ACTIVE: bool(active),
            COL_MASTER_NAME: m[COL_MASTER_NAME], COL_MASTER_SHORT: m[COL_MASTER_SHORT],
            COL_MASTER_SYSTEM: m[COL_MASTER_SYSTEM]}})


def sync_column_settings(p: Provisioner, list_id: str, columns: List[dict], dry: bool) -> None:
    """Bring required/description of already-existing columns in line with the definition."""
    have = p.column_names(list_id)
    for c in columns:
        if c["name"] not in have:
            continue
        patch = {k: c[k] for k in ("required", "description") if k in c}
        if not patch or dry:
            continue
        try:
            p.patch(f"{_GRAPH}/sites/{p.site_id}/lists/{list_id}/columns/{quote(c['name'])}", patch)
        except Exception as exc:  # noqa: BLE001
            print(f"    [WARN] ปรับคอลัมน์ {c['name']} ไม่ได้: {str(exc)[:100]}")


def read_companies() -> List[Dict[str, str]]:
    import openpyxl

    ws = openpyxl.load_workbook(_XLSX, read_only=True)["Company"]
    out = []
    for code, full, short, sap, *_ in list(ws.iter_rows(values_only=True))[1:]:
        code = str(code).strip() if code is not None else ""
        if code:
            out.append({"Title": code, COL_MASTER_NAME: (full or "").strip(),
                        COL_MASTER_SHORT: (short or "").strip(),
                        COL_MASTER_SYSTEM: "SAP" if str(sap or "").strip().upper() == "Y" else "NON_SAP"})
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="สร้าง SharePoint List สำหรับ approver config")
    ap.add_argument("--dry-run", action="store_true", help="แสดงสิ่งที่จะทำ ไม่สร้างจริง")
    args = ap.parse_args()

    config_name = os.environ.get("SP_APPROVER_LIST", "Approver Config").strip()
    try:
        p = Provisioner()
        print(f"site: {os.environ.get('SP_SITE_URL')}")
        config_id = ensure_list(p, config_name, config_columns(), args.dry_run)
        if config_id:
            if not args.dry_run:
                relax_title(p, config_id)
            sync_column_settings(p, config_id, config_columns(), args.dry_run)
            retire_person_columns(p, config_id, config_name, args.dry_run)
            seed_config(p, config_id, config_name, args.dry_run)
        results_name = os.environ.get("SP_RESULT_LIST", "ApprovalLog").strip()
        results_id = ensure_list(p, results_name, results_columns(), args.dry_run)
        if results_id and not args.dry_run:
            relax_title(p, results_id)
    except Exception as exc:  # noqa: BLE001
        print(f"[FATAL] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print("เสร็จ (dry-run)" if args.dry_run else "เสร็จ")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
