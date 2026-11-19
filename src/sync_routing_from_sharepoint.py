"""Sync approver config from a SharePoint List into approval.routing_rule.

Users edit the "Approver Config" list (1 row per source + company: one data owner
and one admin). This job validates every row and applies only the valid ones to
routing_rule, which stays the single source the sender and the callback read.
It runs once a day before the card-send round, so a change takes effect at the
next round and never lands in the middle of a send.

Fail-closed rules: a row is skipped (and routing_rule is left untouched for it)
when the company or source is unknown, the owner is missing, owner and admin are
the same person, an email is malformed or outside SYNC_ALLOWED_DOMAINS, a person
cannot be found (or is disabled) in Entra, or the (source, company) pair appears
twice. The Entra object id is resolved for owner and admin because the callback
trusts the object id over the UPN once one is stored.

Rows missing from the list are left alone unless --deactivate-missing is given.

Source column is optional. A row that leaves it blank names only a company (and System): the job
finds the one hr source that holds that company (src/source_discovery.py), registers it in
source_registry when it is new (src/source_registration.py checks the columns first) and then
treats the row as that source's. A user never names a table. Rows that fill Source in keep working
as before. --no-auto-register turns the registration off.

Run:
  py src/sync_routing_from_sharepoint.py --dry-run     # plan only, no DB/list writes
  py src/sync_routing_from_sharepoint.py               # apply
  py src/sync_routing_from_sharepoint.py --deactivate-missing

Exit code: 0 all rows applied, 1 some rows were rejected, 2 fatal error.
See docs/sharepoint_config_list_setup.md for the list columns and permissions.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote

_SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(_SRC.parent / "scripts"))
sys.path.insert(0, str(_SRC))

_GRAPH = "https://graph.microsoft.com/v1.0"
_SCHEMA = os.environ.get("AZURE_SQL_SCHEMA", "approval")
_RULE = f"[{_SCHEMA}].[routing_rule]"
_REG = f"[{_SCHEMA}].[source_registry]"
_HIST = f"[{_SCHEMA}].[routing_rule_history]"
_STATUS = f"[{_SCHEMA}].[approval_status]"

_DEFAULT_TARGET_TABLE = os.environ.get("SYNC_DEFAULT_TARGET_TABLE", "dbo.non_sap_target")


def _entra_lookup_enabled() -> bool:
    """SYNC_ENTRA_LOOKUP=1 resolves Entra object ids; default 0 = UPN-only (POC).

    The approval email in the current flow does not tell the callback who clicked, so
    the callback matches by UPN. Storing an object id in that mode would lock everyone
    out, so object ids stay NULL unless lookup is explicitly turned on.
    """
    return os.environ.get("SYNC_ENTRA_LOOKUP", "0").strip() == "1"


def target_table_for(system: Optional[str]) -> str:
    """routing_rule.target_table for a system: the final WIDE table (fixed whitelist in wide_layout)."""
    import target_systems as ts
    import wide_layout as wl
    return wl.target_table(ts.normalize(system)).replace("[", "").replace("]", "")
_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_SYSTEMS = ("SAP", "NON_SAP")

# internal column names of the two SharePoint lists (create them with exactly these names)
COL_SOURCE, COL_COMPANY, COL_OWNER, COL_ADMIN, COL_ACTIVE = (
    "Source", "Company", "DataOwnerEmail", "AdminEmail", "Active")
COL_SYNC_STATUS, COL_SYNC_MESSAGE = "SyncStatus", "SyncMessage"
COL_MASTER_NAME, COL_MASTER_SHORT, COL_MASTER_SYSTEM = "CompanyName", "ShortName", "System"


# ---------------------------------------------------------------------------
# Data shapes
# ---------------------------------------------------------------------------

@dataclass
class Person:
    email: str
    object_id: str


@dataclass
class Desired:
    item_id: str
    source_key: str
    routing_value: str
    owner: Person
    admin: Optional[Person]
    active: bool
    company_name: Optional[str]
    company_short_name: Optional[str]
    source_system: Optional[str]
    modified_by: Optional[str]


@dataclass
class Rejected:
    item_id: str
    source_key: str
    routing_value: str
    reason: str


@dataclass
class Change:
    kind: str                      # INSERT / UPDATE / DEACTIVATE
    desired: Optional[Desired]     # None for DEACTIVATE of a row missing from the list
    source_key: str
    routing_value: str
    old: Optional[Dict[str, Any]]


# resolver(email) -> object id of an enabled user, or None. Injected so tests need no Graph.
Resolver = Callable[[str], Optional[str]]


def _norm(v: Any) -> str:
    return str(v).strip() if v is not None else ""


# ---------------------------------------------------------------------------
# Validation + planning (pure, no I/O)
# ---------------------------------------------------------------------------

def _allowed_domains() -> List[str]:
    raw = os.environ.get("SYNC_ALLOWED_DOMAINS", "")
    return [d.strip().lower().lstrip("@") for d in raw.split(",") if d.strip()]


def _check_email(label: str, email: str, domains: List[str]) -> Optional[str]:
    if not _EMAIL_RE.fullmatch(email):
        return f"{label}: รูปแบบอีเมลไม่ถูกต้อง ({email!r})"
    if domains and email.split("@", 1)[1].lower() not in domains:
        return f"{label}: โดเมนไม่อยู่ในรายการที่อนุญาต ({email.split('@', 1)[1]})"
    return None


def validate_items(
    items: Iterable[Dict[str, Any]], *,
    sources: Iterable[str], resolve: Optional[Resolver], domains: Optional[List[str]] = None,
) -> Tuple[List[Desired], List[Rejected]]:
    """Turn raw list rows into validated Desired rows plus Rejected rows with reasons.

    Each raw item is a dict: item_id, source, company, owner, admin, active, modified_by,
    where owner/admin are already plain emails (or empty).
    """
    domains = _allowed_domains() if domains is None else domains
    known_sources = set(sources)
    items = list(items)

    seen: Dict[Tuple[str, str], int] = {}
    for it in items:
        key = (_norm(it.get("source")), _norm(it.get("company")))
        seen[key] = seen.get(key, 0) + 1

    ok: List[Desired] = []
    bad: List[Rejected] = []
    for it in items:
        item_id = _norm(it.get("item_id"))
        source = _norm(it.get("source"))
        company = _norm(it.get("company"))

        def reject(reason: str, item_id=item_id, source=source, company=company) -> None:
            bad.append(Rejected(item_id, source, company, reason))

        if not company:
            reject("ต้องระบุ Company")
            continue
        if not source:
            reject("ต้องระบุ Source หรือเว้นว่างให้ระบบหาจาก Company (ต้องมี System)")
            continue
        if seen[(source, company)] > 1:
            reject("มีแถว Company ซ้ำใน List (ต้องเหลือแถวเดียวต่อบริษัท)")
            continue
        if source not in known_sources:
            reject(f"ไม่พบ Source นี้ใน source_registry ({source})")
            continue
        company_name = _norm(it.get("company_name"))
        if not company_name:
            reject("ต้องระบุ Company Name")
            continue
        system = _norm(it.get("system")).upper()
        if system not in _SYSTEMS:
            reject(f"System ต้องเป็น SAP หรือ NON_SAP ({system or 'ว่าง'})")
            continue

        owner_email = _norm(it.get("owner")).lower()
        admin_email = _norm(it.get("admin")).lower()
        if not owner_email:
            reject("ต้องระบุ Data Owner")
            continue
        err = _check_email("Data Owner", owner_email, domains)
        if err is None and admin_email:
            err = _check_email("Admin", admin_email, domains)
        if err is None and admin_email == owner_email:
            err = "Data Owner และ Admin ต้องเป็นคนละคน"
        if err:
            reject(err)
            continue

        # resolve=None = UPN-only mode: no Entra lookup, no object id stored
        owner_oid = resolve(owner_email) if resolve else ""
        if resolve and not owner_oid:
            reject(f"หา Data Owner ไม่เจอใน Entra หรือบัญชีถูกปิด ({owner_email})")
            continue
        admin: Optional[Person] = None
        if admin_email:
            admin_oid = resolve(admin_email) if resolve else ""
            if resolve and not admin_oid:
                reject(f"หา Admin ไม่เจอใน Entra หรือบัญชีถูกปิด ({admin_email})")
                continue
            admin = Person(admin_email, admin_oid)

        active = it.get("active")
        ok.append(Desired(
            item_id=item_id, source_key=source, routing_value=company,
            owner=Person(owner_email, owner_oid), admin=admin,
            active=True if active is None else bool(active),
            company_name=company_name,
            company_short_name=_norm(it.get("short_name")) or None,
            source_system=system, modified_by=_norm(it.get("modified_by")) or None,
        ))
    return ok, bad


def _lc(v: Any) -> str:
    return _norm(v).lower()


def _differs(row: Dict[str, Any], d: Desired) -> bool:
    return any((
        _lc(row.get("approver_upn")) != d.owner.email,
        _lc(row.get("approver_object_id")) != d.owner.object_id.lower(),
        _lc(row.get("admin_upn")) != (d.admin.email if d.admin else ""),
        _lc(row.get("admin_object_id")) != (d.admin.object_id.lower() if d.admin else ""),
        bool(row.get("active")) != d.active,
        d.source_system is not None
        and _norm(row.get("target_table")) != target_table_for(d.source_system),
        _norm(row.get("company_name")) != _norm(d.company_name),
        _norm(row.get("company_short_name")) != _norm(d.company_short_name),
        # NULL in the DB means "use the source default", so only compare when the list has one
        d.source_system is not None and _norm(row.get("source_system")) != d.source_system,
    ))


def reject_system_changes(
    desired: List[Desired], existing: Dict[Tuple[str, str], Dict[str, Any]],
) -> Tuple[List[Desired], List[Rejected]]:
    """Refuse a System (SAP/NON_SAP) that differs from the one already in effect.

    System picks the final table. Changing it later would strand the company's old rows
    in the previous table and reload everything into the new one, so it needs a manual move.
    """
    ok: List[Desired] = []
    bad: List[Rejected] = []
    for d in desired:
        row = existing.get((d.source_key, d.routing_value))
        current = _norm((row or {}).get("effective_system")).upper()
        if row is not None and current and d.source_system and current != d.source_system:
            bad.append(Rejected(
                d.item_id, d.source_key, d.routing_value,
                f"System เปลี่ยนไม่ได้หลังตั้งแล้ว (ใน DB = {current}, ใน List = {d.source_system}) "
                "ต้องให้ผู้ดูแลย้ายข้อมูลและแก้ใน DB"))
        else:
            ok.append(d)
    return ok, bad


def reject_unknown_companies(
    desired: List[Desired], existing: Dict[Tuple[str, str], Dict[str, Any]],
    has_data: Callable[[str, str], bool],
) -> Tuple[List[Desired], List[Rejected]]:
    """A company new to routing_rule must already have rows in its source's ODS table.

    Users may add companies themselves; this catches a mistyped code (0470 for 0740),
    which would otherwise create an approver for a company that does not exist and an
    empty card every month. Companies already in routing_rule are not checked again.
    """
    ok: List[Desired] = []
    bad: List[Rejected] = []
    for d in desired:
        if (d.source_key, d.routing_value) in existing or has_data(d.source_key, d.routing_value):
            ok.append(d)
        else:
            bad.append(Rejected(
                d.item_id, d.source_key, d.routing_value,
                f"ไม่พบข้อมูลของ Company {d.routing_value} ใน ODS ของ {d.source_key} "
                "(พิมพ์ code ผิด หรือข้อมูลยังไม่เข้า ODS)"))
    return ok, bad


def ods_has_data(conn) -> Callable[[str, str], bool]:
    """has_data(source_key, company) backed by the ODS table that source_registry points to."""
    from snapshot_source import _get_src_table, _q

    cur = conn.cursor()
    cache: Dict[str, Optional[str]] = {}

    def check(source_key: str, company: str) -> bool:
        if source_key not in cache:
            cache[source_key] = _get_src_table(cur, source_key)
        table = cache[source_key]
        if not table:
            return False
        cur.execute(f"SELECT TOP 1 1 FROM {_q(table)} WHERE company_code = ?", company)
        return cur.fetchone() is not None

    return check


def resolve_blank_sources(conn, items: List[Dict[str, Any]], known_sources: Iterable[str],
                          *, auto_register: bool = True):
    """Fill in Source for list rows that left it blank, from their Company and System.

    Returns (items, rejected, to_register, auto):
      items        the rows to validate (blank ones now carry their Source; rows that could not be
                   resolved are left out and appear in rejected)
      rejected     Rejected entries for rows that could not be resolved
      to_register  {source_key: Candidate} for sources that are not in source_registry yet and
                   passed the column check (nothing is written here)
      auto         {item_id: source_key} for the rows resolved automatically
    Reads the database only.
    """
    import source_discovery as sd
    import source_registration as sr

    if not any(not _norm(it.get("source")) and _norm(it.get("company")) for it in items):
        return items, [], {}, {}

    cur = conn.cursor()
    cmap, warnings = sd.company_map(cur, sd.list_candidates(cur))
    for w in warnings:
        print(f"  [WARN] {w}", file=sys.stderr)

    known = set(known_sources)
    out: List[Dict[str, Any]] = []
    bad: List[Rejected] = []
    to_register: Dict[str, Any] = {}
    auto: Dict[str, str] = {}
    problem: Dict[str, Optional[str]] = {}   # source_key -> why it cannot be used (None = fine)
    already_registered: set = set()          # active in source_registry but missing from known_sources

    for it in items:
        company = _norm(it.get("company"))
        if _norm(it.get("source")) or not company:
            out.append(it)          # explicit Source, or no company: validate_items decides
            continue
        item_id = _norm(it.get("item_id"))
        system = _norm(it.get("system")).upper()
        if system not in _SYSTEMS:
            bad.append(Rejected(item_id, "", company,
                                f"System ต้องเป็น SAP หรือ NON_SAP ({system or 'ว่าง'})"))
            continue
        cand, reason = sd.resolve(cmap, company, system)
        if cand is None:
            bad.append(Rejected(item_id, "", company, reason))
            continue
        key = cand.source_key
        if key not in known:
            if key not in problem:
                row = sr.get_registered(cur, key)
                if row is not None and not row[3]:
                    problem[key] = f"{key} ถูกปิดไว้ใน source_registry (active = 0)"
                elif row is not None:
                    problem[key] = None          # registered and active: nothing to register
                    already_registered.add(key)
                elif not auto_register:
                    problem[key] = f"ยังไม่ได้ลงทะเบียน {key} (ปิดการลงทะเบียนอัตโนมัติอยู่)"
                else:
                    try:
                        sr.check_registration(cur, key, cand.system, cand.view, cand.id_col)
                        problem[key] = None
                    except sr.RegistrationError as exc:
                        problem[key] = f"ลงทะเบียน {key} อัตโนมัติไม่ได้: {exc}"
            if problem[key]:
                bad.append(Rejected(item_id, key, company, problem[key] or ""))
                continue
            if key not in already_registered:
                to_register[key] = cand
        resolved = dict(it)
        resolved["source"] = key
        out.append(resolved)
        auto[item_id] = key
    return out, bad, to_register, auto


def plan_changes(
    desired: List[Desired], existing: Dict[Tuple[str, str], Dict[str, Any]],
    *, deactivate_missing: bool = False, scope_sources: Iterable[str] = (),
) -> List[Change]:
    """Diff desired rows against routing_rule. Missing rows are only deactivated on request."""
    changes: List[Change] = []
    listed = set()
    for d in desired:
        key = (d.source_key, d.routing_value)
        listed.add(key)
        row = existing.get(key)
        if row is None:
            changes.append(Change("INSERT", d, d.source_key, d.routing_value, None))
        elif _differs(row, d):
            kind = "DEACTIVATE" if (row.get("active") and not d.active) else "UPDATE"
            changes.append(Change(kind, d, d.source_key, d.routing_value, row))
    if deactivate_missing:
        scope = set(scope_sources)
        for key, row in existing.items():
            if key not in listed and row.get("active") and key[0] in scope:
                changes.append(Change("DEACTIVATE", None, key[0], key[1], row))
    return changes


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

def load_sources(conn) -> List[str]:
    cur = conn.cursor()
    cur.execute(f"SELECT source_key FROM {_REG} WHERE active = 1")
    return [r[0] for r in cur.fetchall()]


def load_existing(conn) -> Tuple[Dict[Tuple[str, str], Dict[str, Any]], Dict[str, str]]:
    """Return ({(source, company): row}, {source: most common target_table})."""
    cols = ("source_key", "routing_value", "approver_upn", "approver_object_id",
            "admin_upn", "admin_object_id", "target_table", "active",
            "company_name", "company_short_name", "source_system", "effective_system")
    cur = conn.cursor()
    cur.execute(
        "SELECT r.source_key, r.routing_value, r.approver_upn, r.approver_object_id, "
        "r.admin_upn, r.admin_object_id, r.target_table, r.active, r.company_name, "
        "r.company_short_name, r.source_system, COALESCE(r.source_system, reg.source_system) "
        f"FROM {_RULE} r LEFT JOIN {_REG} reg ON reg.source_key = r.source_key")
    rows: Dict[Tuple[str, str], Dict[str, Any]] = {}
    tally: Dict[str, Dict[str, int]] = {}
    for r in cur.fetchall():
        d = dict(zip(cols, r))
        rows[(d["source_key"], d["routing_value"])] = d
        t = tally.setdefault(d["source_key"], {})
        t[d["target_table"]] = t.get(d["target_table"], 0) + 1
    targets = {s: max(t, key=t.get) for s, t in tally.items()}
    return rows, targets


def _history(cur, c: Change, changed_by: Optional[str], item_id: Optional[str]) -> None:
    d, old = c.desired, c.old or {}
    cur.execute(
        f"INSERT INTO {_HIST} (source_key, routing_value, change_type, "
        "old_approver_upn, new_approver_upn, old_admin_upn, new_admin_upn, "
        "old_active, new_active, changed_by, sp_item_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        c.source_key, c.routing_value, c.kind,
        old.get("approver_upn"), d.owner.email if d else old.get("approver_upn"),
        old.get("admin_upn"), (d.admin.email if d.admin else None) if d else old.get("admin_upn"),
        (None if not old else bool(old.get("active"))), (d.active if d else False),
        changed_by, item_id or None,
    )


def apply_changes(conn, changes: List[Change], targets: Dict[str, str]) -> None:
    """Apply every change in one transaction; roll everything back on any error."""
    cur = conn.cursor()
    try:
        for c in changes:
            d = c.desired
            if c.kind == "DEACTIVATE" and d is None:
                cur.execute(
                    f"UPDATE {_RULE} SET active = 0, "
                    "updated_at = DATEADD(HOUR,7,SYSUTCDATETIME()) "
                    "WHERE source_key = ? AND routing_value = ?",
                    c.source_key, c.routing_value)
                _history(cur, c, "sync:deactivate-missing", None)
                continue
            assert d is not None
            if c.kind == "INSERT":
                cur.execute(
                    f"INSERT INTO {_RULE} (source_key, routing_value, approver_upn, "
                    "approver_object_id, admin_upn, admin_object_id, target_table, active, "
                    "company_name, company_short_name, source_system) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    d.source_key, d.routing_value, d.owner.email, d.owner.object_id or None,
                    d.admin.email if d.admin else None,
                    (d.admin.object_id or None) if d.admin else None,
                    (target_table_for(d.source_system) if d.source_system
                     else targets.get(d.source_key, _DEFAULT_TARGET_TABLE)),
                    1 if d.active else 0,
                    d.company_name, d.company_short_name, d.source_system)
            else:
                cur.execute(
                    f"UPDATE {_RULE} SET approver_upn = ?, approver_object_id = ?, "
                    "admin_upn = ?, admin_object_id = ?, active = ?, company_name = ?, "
                    "company_short_name = ?, source_system = COALESCE(?, source_system), "
                    "target_table = COALESCE(?, target_table), "
                    "updated_at = DATEADD(HOUR,7,SYSUTCDATETIME()) "
                    "WHERE source_key = ? AND routing_value = ?",
                    d.owner.email, d.owner.object_id or None,
                    d.admin.email if d.admin else None,
                    (d.admin.object_id or None) if d.admin else None,
                    1 if d.active else 0, d.company_name, d.company_short_name,
                    d.source_system,
                    target_table_for(d.source_system) if d.source_system else None,
                    d.source_key, d.routing_value)
            _history(cur, c, d.modified_by, d.item_id)
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def pending_cards_affected(conn, changes: List[Change]) -> List[Tuple[str, str]]:
    """Companies whose owner/admin changed while a PENDING card is out (needs a manual look)."""
    out = []
    cur = conn.cursor()
    for c in changes:
        d, old = c.desired, c.old
        if c.kind == "INSERT" or d is None or old is None:
            continue
        who_changed = (_lc(old.get("approver_upn")) != d.owner.email or
                       _lc(old.get("admin_upn")) != (d.admin.email if d.admin else ""))
        if not who_changed:
            continue
        cur.execute(
            f"SELECT COUNT(*) FROM {_STATUS} WHERE source_key = ? AND routing_value = ? "
            "AND status = 'PENDING'", c.source_key, c.routing_value)
        if cur.fetchone()[0]:
            out.append((c.source_key, c.routing_value))
    return out


# ---------------------------------------------------------------------------
# Microsoft Graph (SharePoint lists + Entra users)
# ---------------------------------------------------------------------------

class Graph:
    """Thin app-only Graph client. Reuses the SP_* settings of sharepoint_export."""

    def __init__(self) -> None:
        import requests
        from sharepoint_export import _graph_enabled, _graph_token

        if not _graph_enabled():
            raise RuntimeError("ต้องตั้ง SP_CLIENT_ID + SP_CLIENT_SECRET (Graph app-only) ใน .env")
        site_url = os.environ.get("SP_SITE_URL", "").strip()
        tenant = os.environ.get("SP_TENANT", "").strip()
        if not site_url or not tenant:
            raise RuntimeError("ยังไม่ตั้ง SP_SITE_URL / SP_TENANT ใน .env")
        self._requests = requests
        self._h = {"Authorization": f"Bearer {_graph_token(tenant)}"}
        host = site_url.split("/")[2]
        site_rel = "/" + "/".join(site_url.split("/")[3:])
        self.site_id = self._get(f"{_GRAPH}/sites/{host}:{site_rel}")["id"]
        self._user_cache: Dict[str, str] = {}

    def _get(self, url: str, params: Optional[dict] = None) -> dict:
        r = self._requests.get(url, headers=self._h, params=params, timeout=30)
        r.raise_for_status()
        return r.json()

    def _pages(self, url: str, params: Optional[dict] = None) -> Iterable[dict]:
        while url:
            data = self._get(url, params)
            params = None
            for v in data.get("value", []):
                yield v
            url = data.get("@odata.nextLink")

    def list_items(self, list_name: str) -> List[dict]:
        url = f"{_GRAPH}/sites/{self.site_id}/lists/{quote(list_name)}/items"
        return list(self._pages(url, {"$expand": "fields", "$top": "200"}))

    def site_user_email(self, lookup_id: str) -> str:
        """Email of a Person-column value (a user id in the site's hidden user list)."""
        if lookup_id not in self._user_cache:
            url = (f"{_GRAPH}/sites/{self.site_id}/lists/{quote('User Information List')}"
                   f"/items/{quote(str(lookup_id))}")
            f = self._get(url, {"$expand": "fields($select=EMail)"}).get("fields", {})
            self._user_cache[lookup_id] = _norm(f.get("EMail")).lower()
        return self._user_cache[lookup_id]

    def resolve_user(self, email: str) -> Optional[str]:
        """Object id of an enabled Entra user with this mail/UPN, else None."""
        if not _EMAIL_RE.fullmatch(email):  # also keeps the OData filter free of quotes
            return None
        try:
            data = self._get(f"{_GRAPH}/users", {
                "$filter": f"mail eq '{email}' or userPrincipalName eq '{email}'",
                "$select": "id,accountEnabled"})
        except self._requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code in (401, 403):
                raise RuntimeError("Entra app ไม่มีสิทธิ์ User.Read.All (ต้องให้ admin "
                                   "grant consent) — ค้นหา object id ของ owner/admin ไม่ได้") from exc
            raise
        for u in data.get("value", []):
            if u.get("accountEnabled", True):
                return u["id"]
        return None

    def write_status(self, list_name: str, item_id: str, status: str, message: str) -> None:
        url = f"{_GRAPH}/sites/{self.site_id}/lists/{quote(list_name)}/items/{item_id}/fields"
        body = {COL_SYNC_STATUS: status, COL_SYNC_MESSAGE: message[:250]}
        r = self._requests.patch(url, headers=self._h, timeout=30, json=body)
        r.raise_for_status()


def _person_email(g: Graph, fields: dict, col: str) -> str:
    """Email from a Person column (LookupId) or, as a fallback, a plain-text column."""
    lookup = fields.get(f"{col}LookupId")
    if lookup:
        return g.site_user_email(str(lookup))
    v = fields.get(col)
    return _norm(v) if isinstance(v, str) else ""


def read_config_items(g: Graph, list_name: str) -> List[dict]:
    items = []
    for it in g.list_items(list_name):
        f = it.get("fields", {})
        items.append({
            "item_id": str(it.get("id")),
            "source": _norm(f.get(COL_SOURCE)),
            "company": _norm(f.get(COL_COMPANY)),
            "owner": _person_email(g, f, COL_OWNER),
            "admin": _person_email(g, f, COL_ADMIN),
            "active": f.get(COL_ACTIVE),
            "company_name": _norm(f.get(COL_MASTER_NAME)),
            "short_name": _norm(f.get(COL_MASTER_SHORT)),
            "system": _norm(f.get(COL_MASTER_SYSTEM)),
            "modified_by": (it.get("lastModifiedBy", {}).get("user", {}) or {}).get("email"),
            "sync_status": _norm(f.get(COL_SYNC_STATUS)),
            "sync_message": _norm(f.get(COL_SYNC_MESSAGE)),
        })
    return items


# ---------------------------------------------------------------------------

def run(*, dry_run: bool, deactivate_missing: bool, writeback: bool,
        auto_register: bool = True) -> int:
    from _db import connect
    import source_registration as sr

    approver_list = os.environ.get("SP_APPROVER_LIST", "Approver Config").strip()

    g = Graph()
    items = read_config_items(g, approver_list)
    print(f"อ่าน List: {len(items)} แถว")
    if deactivate_missing and not items:
        print("[ABORT] --deactivate-missing แต่ List ว่าง — ไม่ปิดอะไรเลย (กัน List อ่านพลาด)",
              file=sys.stderr)
        return 2

    conn = connect()
    try:
        sources = load_sources(conn)
        existing, targets = load_existing(conn)
        lookup = _entra_lookup_enabled()
        print("โหมด: " + ("ค้นหา Entra object id" if lookup else "UPN เท่านั้น (SYNC_ENTRA_LOOKUP=0)"))
        all_items = items
        # rows that leave Source blank: find the hr source that holds the company
        items, unresolved, to_register, auto = resolve_blank_sources(
            conn, all_items, sources, auto_register=auto_register)
        ok, bad = validate_items(items, sources=list(sources) + list(to_register),
                                 resolve=g.resolve_user if lookup else None)
        ok, locked = reject_system_changes(ok, existing)
        # a company found by discovery has data by construction (it was read from the view)
        found = {(auto[d.item_id], d.routing_value) for d in ok if d.item_id in auto}
        table_has_data = ods_has_data(conn)
        ok, unknown = reject_unknown_companies(
            ok, existing, lambda s, c: (s, c) in found or table_has_data(s, c))
        bad = unresolved + bad + locked + unknown
        changes = plan_changes(ok, existing, deactivate_missing=deactivate_missing,
                               scope_sources={d.source_key for d in ok})
        # only sources that a valid row will really use are registered
        new_sources = [to_register[k] for k in sorted(set(to_register) & {d.source_key for d in ok})]

        for r in bad:
            print(f"  [REJECT] {r.source_key}/{r.routing_value} (item {r.item_id}): {r.reason}")
        for cand in new_sources:
            print(f"  [REGISTER] {cand.source_key} -> {cand.view} (id_col={cand.id_col})")
        for c in changes:
            via = " (Source หาอัตโนมัติจาก Company)" if (
                c.desired is not None and c.desired.item_id in auto) else ""
            print(f"  [{c.kind}] {c.source_key}/{c.routing_value}{via}")
        unchanged = len(ok) - sum(1 for c in changes if c.desired is not None)
        print(f"สรุป: เปลี่ยน {len(changes)}, ไม่เปลี่ยน {unchanged}, ปฏิเสธ {len(bad)}")

        if dry_run:
            print("[DRY-RUN] ไม่เขียน DB และไม่เขียนสถานะกลับ List")
            return 1 if bad else 0

        if new_sources:
            cur = conn.cursor()
            for cand in new_sources:
                sr.register(cur, cand.source_key, cand.system, cand.view, cand.id_col)
            conn.commit()

        if changes:
            apply_changes(conn, changes, targets)
            for s, c in pending_cards_affected(conn, changes):
                print(f"  [WARN] {s}/{c}: เปลี่ยน owner/admin ขณะมีการ์ด PENDING ค้างอยู่ — "
                      "ผู้รับใหม่จะไม่ได้การ์ดใบเดิม ต้อง resend ด้วยมือ", file=sys.stderr)

        if writeback:
            ok_ids = {d.item_id for d in ok}
            for it in all_items:
                rej = next((r for r in bad if r.item_id == it["item_id"]), None)
                if rej is None and it["item_id"] not in ok_ids:
                    continue
                synced = f"synced; Source={auto[it['item_id']]}" if it["item_id"] in auto else "synced"
                status, msg = ("ERROR", rej.reason) if rej else ("OK", synced)
                if (it["sync_status"], it["sync_message"]) == (status, msg[:250]):
                    continue
                try:
                    g.write_status(approver_list, it["item_id"], status, msg)
                except Exception as exc:  # noqa: BLE001 — status write-back must not fail the sync
                    print(f"  [WARN] เขียน SyncStatus กลับ item {it['item_id']} ไม่สำเร็จ: "
                          f"{type(exc).__name__}", file=sys.stderr)
        return 1 if bad else 0
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="Sync SharePoint List -> approval.routing_rule")
    ap.add_argument("--dry-run", action="store_true", help="แสดงแผน ไม่เขียน DB/List")
    ap.add_argument("--deactivate-missing", action="store_true",
                    help="ปิด (active=0) rule ที่ไม่อยู่ใน List แล้ว (default: ไม่แตะ)")
    ap.add_argument("--no-writeback", action="store_true",
                    help="ไม่เขียน SyncStatus/SyncMessage กลับ List")
    ap.add_argument("--no-auto-register", action="store_true",
                    help="แถวที่เว้น Source ว่าง: หา source จาก Company ได้ แต่ไม่ลงทะเบียน source ใหม่ให้")
    args = ap.parse_args()
    try:
        return run(dry_run=args.dry_run, deactivate_missing=args.deactivate_missing,
                   writeback=not args.no_writeback, auto_register=not args.no_auto_register)
    except Exception as exc:  # noqa: BLE001
        print(f"[FATAL] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
