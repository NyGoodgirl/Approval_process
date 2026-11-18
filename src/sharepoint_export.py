"""Export source rows from Azure SQL to Excel and upload to SharePoint.

Returns a file URL for the card's "View records" button. Table and column
names come from source_registry.

Upload backend (auto-selected):
  - Microsoft Graph (app-only, client secret) when SP_CLIENT_ID + SP_CLIENT_SECRET
    are set. This is the preferred path: no interactive login, works in the
    scheduler, and Graph accepts secret-based app-only tokens.
  - SharePoint REST via Office365-REST-Python-Client otherwise:
      * certificate app-only when SP_CERT_PATH + SP_CERT_THUMBPRINT are set
      * MSAL device-flow (a person signs in at run time) as a last resort
SharePoint settings: SP_SITE_URL / SP_TENANT / SP_DOC_LIBRARY / SP_ROOT_FOLDER.
See docs/sharepoint_export_setup.md.
"""

from __future__ import annotations

import io
import os
import re
import sys
from pathlib import Path
from urllib.parse import quote

_SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(_SRC.parent / "scripts"))
sys.path.insert(0, str(_SRC))

from _db import connect  # noqa: E402
import wide_layout as wl  # noqa: E402

# public client id ของ SharePoint ใช้ขอ token อ่าน/เขียนในนาม user (device-flow)
_PUBLIC_CLIENT_ID = "9bc3ab49-b65d-410a-85ad-de819febfddc"
_GRAPH = "https://graph.microsoft.com/v1.0"

_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

_MSAL_APP = None
_MSAL_ACCOUNT = None


def _safe_segment(value: str, label: str) -> str:
    if not _SAFE_SEGMENT.fullmatch(value or ""):
        raise ValueError(f"{label} ต้องเป็นค่าปลอดภัยสำหรับชื่อไฟล์/โฟลเดอร์: {value!r}")
    return value


# --------------------------------------------------------------------------
# Backend A — Microsoft Graph (app-only via client secret) — preferred
# --------------------------------------------------------------------------

def _graph_enabled() -> bool:
    return bool(os.environ.get("SP_CLIENT_ID", "").strip()
                and os.environ.get("SP_CLIENT_SECRET", "").strip())


def _graph_token(tenant: str) -> str:
    """App-only Graph token via client secret — ไม่ต้อง login ใช้กับ scheduler ได้."""
    import msal

    app = msal.ConfidentialClientApplication(
        client_id=os.environ["SP_CLIENT_ID"].strip(),
        client_credential=os.environ["SP_CLIENT_SECRET"].strip(),
        authority=f"https://login.microsoftonline.com/{tenant}",
    )
    res = app.acquire_token_for_client(scopes=["https://graph.microsoft.com/.default"])
    if "access_token" not in res:
        raise RuntimeError(f"Graph app-only sign-in failed: {res.get('error')}: "
                           f"{res.get('error_description')}")
    return res["access_token"]


def _graph_upload(site_url: str, tenant: str, doc_library: str,
                  rel_path: str, file_name: str, file_bytes: bytes) -> str:
    """Upload bytes to {library}/{rel_path}/{file_name} via Graph; return a browser URL.

    rel_path is the folder path under the library (e.g. "Approval_Exports/2026-11").
    Folders are created implicitly by uploading to a nested path.
    """
    import requests

    host = site_url.split("/")[2]
    site_rel = "/" + "/".join(site_url.split("/")[3:])  # /sites/<name>
    headers = {"Authorization": f"Bearer {_graph_token(tenant)}"}

    # resolve site id and the drive for the target library
    r = requests.get(f"{_GRAPH}/sites/{host}:{site_rel}", headers=headers, timeout=30)
    r.raise_for_status()
    site_id = r.json()["id"]

    drive_id = None
    url = f"{_GRAPH}/sites/{site_id}/drives"
    while url:
        r = requests.get(url, headers=headers, timeout=30)
        r.raise_for_status()
        data = r.json()
        for d in data.get("value", []):
            if d.get("name") == doc_library:
                drive_id = d["id"]
                break
        if drive_id:
            break
        url = data.get("@odata.nextLink")
    if not drive_id:
        raise RuntimeError(f"ไม่พบ document library ชื่อ {doc_library!r} ใน site")

    item_path = f"{rel_path}/{file_name}".lstrip("/")
    up = requests.put(
        f"{_GRAPH}/drives/{drive_id}/root:/{quote(item_path)}:/content",
        headers={**headers, "Content-Type": "application/octet-stream"},
        data=file_bytes, timeout=120)
    up.raise_for_status()
    item = up.json()
    # webUrl = ลิงก์เปิดในเบราว์เซอร์; ถ้าไม่มีให้ประกอบเอง
    return item.get("webUrl") or f"https://{host}{site_rel}/{doc_library}/{item_path}"


# --------------------------------------------------------------------------
# Backend B — SharePoint REST (certificate app-only / device-flow)
# --------------------------------------------------------------------------

def _get_cert_token(site_url: str, tenant: str, client_id: str,
                    cert_path: str, thumbprint: str) -> str:
    """App-only token via certificate — SharePoint REST ไม่รับ token ที่ออกด้วย secret."""
    import msal

    host = site_url.split("/")[2]
    app = msal.ConfidentialClientApplication(
        client_id=client_id,
        client_credential={"private_key": Path(cert_path).read_text(encoding="utf-8"),
                           "thumbprint": thumbprint},
        authority=f"https://login.microsoftonline.com/{tenant}",
    )
    res = app.acquire_token_for_client(scopes=[f"https://{host}/.default"])
    if "access_token" not in res:
        raise RuntimeError(f"App-only sign-in failed: {res.get('error')}: "
                           f"{res.get('error_description')}")
    return res["access_token"]


def _get_token(site_url: str, tenant: str) -> str:
    """SharePoint REST token: certificate app-only, else MSAL device-flow."""
    global _MSAL_APP, _MSAL_ACCOUNT
    import msal

    client_id = os.environ.get("SP_CLIENT_ID", "").strip()
    cert_path = os.environ.get("SP_CERT_PATH", "").strip()
    thumbprint = os.environ.get("SP_CERT_THUMBPRINT", "").strip()
    if client_id and cert_path and thumbprint:
        return _get_cert_token(site_url, tenant, client_id, cert_path, thumbprint)

    host = site_url.split("/")[2]
    scopes = [f"https://{host}/.default"]
    if _MSAL_APP is None:
        _MSAL_APP = msal.PublicClientApplication(
            client_id=_PUBLIC_CLIENT_ID,
            authority=f"https://login.microsoftonline.com/{tenant}",
        )
    if _MSAL_ACCOUNT is not None:
        silent = _MSAL_APP.acquire_token_silent(scopes, account=_MSAL_ACCOUNT)
        if silent and "access_token" in silent:
            return silent["access_token"]
    # รันใน scheduler/ไม่มี terminal = ไม่มีใครกดรหัสได้ ล้มทันทีแทนการรอจนหมดเวลา
    if not sys.stdin.isatty():
        raise RuntimeError(
            "ต้อง login device-flow แต่ไม่มี terminal — ตั้ง SP_CLIENT_ID/SP_CLIENT_SECRET "
            "(Graph app-only) หรือ SP_CERT_PATH/SP_CERT_THUMBPRINT เพื่อรันแบบไม่มีคน "
            "ดู docs/sharepoint_export_setup.md")
    flow = _MSAL_APP.initiate_device_flow(scopes=scopes)
    if "user_code" not in flow:
        raise RuntimeError(f"Device flow ไม่เริ่ม: {flow.get('error_description', flow)}")
    print("=" * 60)
    print("ACTION REQUIRED — sign in to continue")
    print(f"1. เปิด: {flow['verification_uri']}")
    print(f"2. ใส่ code: {flow['user_code']}")
    print("3. login ด้วยบัญชี SharePoint ของคุณ")
    print("=" * 60, flush=True)
    result = _MSAL_APP.acquire_token_by_device_flow(flow)
    if "access_token" not in result:
        raise RuntimeError(f"Sign-in failed: {result.get('error')}: {result.get('error_description')}")
    accounts = _MSAL_APP.get_accounts()
    if accounts:
        _MSAL_ACCOUNT = accounts[0]
    return result["access_token"]


def _rest_upload(site_url: str, tenant: str, doc_library: str,
                 rel_path: str, file_name: str, file_bytes: bytes) -> str:
    """Upload via SharePoint REST (Office365-REST-Python-Client); return a browser URL."""
    from office365.sharepoint.client_context import ClientContext

    token = _get_token(site_url, tenant)

    class _Token:
        tokenType = "Bearer"
        accessToken = token

    ctx = ClientContext(site_url).with_access_token(lambda: _Token())
    site_rel = "/" + "/".join(site_url.split("/")[3:])
    base_rel = f"{site_rel}/{doc_library}"
    # สร้างทีละชั้น (REST ไม่สร้างโฟลเดอร์ซ้อนให้อัตโนมัติ)
    acc = base_rel
    for seg in rel_path.split("/"):
        acc = f"{acc}/{seg}"
        ctx.web.folders.add(acc).execute_query()
    target = ctx.web.get_folder_by_server_relative_url(f"{base_rel}/{rel_path}")
    uploaded = target.upload_file(file_name, file_bytes).execute_query()
    host = site_url.split("/")[2]
    return f"https://{host}{quote(uploaded.serverRelativeUrl)}"


# --------------------------------------------------------------------------

# Columns kept out of the "View records" file of WIDE sources: national id, tax and social
# security ids, passport, bank account, and pay amounts. They are still stored and merged; only
# the file that goes to SharePoint leaves them out.
# Override with EXPORT_HIDE_COLUMNS=col1,col2 (replaces this list); EXPORT_HIDE_COLUMNS=- hides none.
_DEFAULT_HIDDEN = (
    "identification_card_id", "tax_id", "passport_number", "passport_expiration_date",
    "social_security_id", "spouse_tax_id",
    "bank_name_primary", "branch_name_primary", "account_id",
    "salary", "salary_effective_date", "pa_change_amount", "pa_effective_date",
    "sa_sa_lumpsum_change_amount", "sa_sa_lumpsum_effective_date",
    "last_merit_merit_lumpsum_change_amount", "last_merit_merit_lumpsum_date",
)


def hidden_columns() -> frozenset:
    """Column names left out of the WIDE export (lower-case)."""
    raw = os.environ.get("EXPORT_HIDE_COLUMNS")
    if raw is None:
        return frozenset(c.lower() for c in _DEFAULT_HIDDEN)
    return frozenset(c.strip().lower() for c in raw.split(",") if c.strip() and c.strip() != "-")


def visible_columns(data_cols):
    """data_cols without the hidden ones, order kept."""
    hide = hidden_columns()
    return [c for c in data_cols if c.lower() not in hide]


def build_xlsx(cols, rows) -> bytes:
    """Build the Excel file in memory: one sheet 'records', bold frozen header.

    A text value that starts with '=' would be read by Excel as a formula, and these values
    come from HR data, so such cells are forced to plain text.
    """
    import pandas as pd

    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        pd.DataFrame(rows, columns=list(cols)).to_excel(writer, index=False, sheet_name="records")
        ws = writer.sheets["records"]
        from openpyxl.styles import Font
        from openpyxl.utils import get_column_letter
        bold = Font(bold=True)
        for idx, name in enumerate(cols, start=1):
            ws.cell(row=1, column=idx).font = bold
            ws.column_dimensions[get_column_letter(idx)].width = min(max(len(str(name)) + 2, 12), 40)
        ws.freeze_panes = "A2"
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                if isinstance(cell.value, str) and cell.value.startswith("="):
                    cell.data_type = "s"
    return buffer.getvalue()


def _read_snapshot_rows(conn, source_key: str, routing_value: str, cycle_id: str):
    """Read rows from the snapshot the approver saw, using the latest card_version.

    View records must show the approved set, not live ODS. Returns (columns, rows).
    """
    schema = os.environ.get("AZURE_SQL_SCHEMA", "approval")
    coll = "COLLATE Latin1_General_100_CS_AS"
    cur = conn.cursor()

    # WIDE: snapshot เก็บคอลัมน์ของ hr ตรงๆ — export company_code + คอลัมน์ข้อมูล
    # ยกเว้นคอลัมน์ที่ซ่อน (เลขบัตร/เลขภาษี/บัญชีธนาคาร/เงินเดือน ฯลฯ) ซึ่งยังถูก merge ตามปกติ
    scfg = wl.get_source_cfg(cur, source_key)
    if scfg is not None and scfg["layout"] == "WIDE":
        snap = wl.snapshot_table(scfg["source_system"])
        data_cols = visible_columns(wl.snapshot_data_columns(cur, scfg["source_system"]))
        wcols = ["company_code"] + data_cols
        col_sql = ", ".join(f"[{c}]" for c in wcols)
        cur.execute(
            f"SELECT {col_sql} FROM {snap} "
            f"WHERE cycle_id = ? AND source_key = ? {coll} AND company_code = ? {coll} "
            f"AND card_version = (SELECT MAX(card_version) FROM {snap} "
            f"  WHERE cycle_id = ? AND source_key = ? {coll} AND company_code = ? {coll}) "
            f"ORDER BY business_key",
            cycle_id, source_key, routing_value, cycle_id, source_key, routing_value)
        return wcols, [list(r) for r in cur.fetchall()]

    cols = ["business_key", "record_name", "record_status", "effective_date",
            "attributes_json", "source_as_of"]
    cur.execute(
        f"SELECT {', '.join(cols)} FROM [{schema}].[approval_snapshot] "
        f"WHERE cycle_id = ? AND source_key = ? {coll} AND company_code = ? {coll} "
        f"AND card_version = (SELECT MAX(card_version) FROM [{schema}].[approval_snapshot] "
        f"  WHERE cycle_id = ? AND source_key = ? {coll} AND company_code = ? {coll}) "
        f"ORDER BY business_key",
        cycle_id, source_key, routing_value, cycle_id, source_key, routing_value)
    rows = [list(r) for r in cur.fetchall()]
    return cols, rows


def export_cycle(*, source_key: str, routing_value: str, cycle_id: str) -> dict:
    """Export a scope to Excel, upload to SharePoint, and return a dict with view_url."""
    site_url = os.environ.get("SP_SITE_URL", "").strip()
    tenant = os.environ.get("SP_TENANT", "").strip()
    doc_library = os.environ.get("SP_DOC_LIBRARY", "Shared Documents").strip() or "Shared Documents"
    root_folder = _safe_segment(os.environ.get("SP_ROOT_FOLDER", "Approval_Exports").strip()
                                or "Approval_Exports", "SP_ROOT_FOLDER")
    if not site_url or not tenant:
        raise RuntimeError("ยังไม่ตั้ง SP_SITE_URL / SP_TENANT ใน .env")

    cycle_seg = _safe_segment(cycle_id, "cycle_id")
    company_seg = _safe_segment(routing_value, "routing_value")

    # อ่านจาก snapshot ที่ผู้อนุมัติเห็น ไม่ใช่ ODS สด
    conn = connect()
    try:
        cols, rows = _read_snapshot_rows(conn, source_key, routing_value, cycle_id)
    finally:
        conn.close()

    # ทำ Excel ในหน่วยความจำ
    file_bytes = build_xlsx(cols, rows)
    # ใส่ source_key ในชื่อไฟล์ กัน 2 source ของบริษัทเดียวกันใน cycle เดียวกันเขียนทับกัน
    source_seg = _safe_segment(source_key, "source_key")
    file_name = f"{source_seg}_{company_seg}_{cycle_seg}.xlsx"

    # อัปขึ้น SharePoint {library}/{root}/{cycle}/{file} — Graph ก่อน ถ้าไม่ตั้งค่อย REST
    rel_path = f"{root_folder}/{cycle_seg}"
    if _graph_enabled():
        backend = "graph"
        file_url = _graph_upload(site_url, tenant, doc_library, rel_path, file_name, file_bytes)
    else:
        backend = "rest"
        file_url = _rest_upload(site_url, tenant, doc_library, rel_path, file_name, file_bytes)

    return {
        "status": "EXPORTED", "cycle_id": cycle_id, "company": company_seg,
        "row_count": len(rows), "file_name": file_name, "view_url": file_url,
        "backend": backend,
    }


if __name__ == "__main__":
    import argparse
    import json

    ap = argparse.ArgumentParser(description="Export source -> Excel -> SharePoint")
    ap.add_argument("--source-key", required=True)
    ap.add_argument("--routing-value", required=True)
    ap.add_argument("--cycle", required=True)
    a = ap.parse_args()
    r = export_cycle(source_key=a.source_key, routing_value=a.routing_value, cycle_id=a.cycle)
    print(json.dumps(r, ensure_ascii=False, indent=2))
