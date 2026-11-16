"""Check whether the current Service Principal can WRITE to SharePoint, not only read.

Uses Microsoft Graph (app-only, client secret) — the same credentials
src/sharepoint_export.py uses for its Graph backend, read from the project .env:
    SP_TENANT, SP_SITE_URL, SP_DOC_LIBRARY, SP_CLIENT_ID, SP_CLIENT_SECRET

Tests (each one creates a test record, then removes it unless --keep is given):
  1. Read        : list files and list items (baseline)
  2. Folder      : create a test folder in the document library
  3. File write  : upload a small text file into that folder
  4. File update : overwrite the same file with new content
  5. List create : create a temp list + add an item to it
  6. List update : update the item
  7. New list    : add columns to the list and add a fully-populated row
  8. Cleanup     : delete the file, folder and the new list (removes its items too)

It also prints the application roles found in the access token
(for example Sites.Read.All, Sites.ReadWrite.All, Sites.Selected).

Run:
    python sandbox/test_write.py
    python sandbox/test_write.py --keep      # do not delete test data afterwards
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent

try:
    from dotenv import load_dotenv
    load_dotenv(_ROOT / ".env")
except Exception:  # noqa: BLE001 — .env optional ถ้า export env มาแล้ว
    pass

import requests  # noqa: E402

_GRAPH = "https://graph.microsoft.com/v1.0"
_TS = datetime.now(timezone(timedelta(hours=7))).strftime("%Y%m%d_%H%M%S")  # เวลาไทย (ICT)


def _token(tenant: str, client_id: str, secret: str) -> str:
    import msal

    app = msal.ConfidentialClientApplication(
        client_id=client_id, client_credential=secret,
        authority=f"https://login.microsoftonline.com/{tenant}",
    )
    res = app.acquire_token_for_client(scopes=["https://graph.microsoft.com/.default"])
    if "access_token" not in res:
        raise SystemExit(f"Token error: {res.get('error')}: {res.get('error_description')}")
    return res["access_token"]


def _roles(token: str) -> list[str]:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload)).get("roles", []) or []
    except Exception:  # noqa: BLE001
        return []


def _step(results: list, name: str, func):
    try:
        value = func()
        results.append((name, True))
        print(f"  [PASS] {name}")
        return value
    except Exception as e:  # noqa: BLE001
        results.append((name, False))
        msg = str(e).replace("\n", " ")[:200]
        print(f"  [FAIL] {name}\n         {msg}")
        return None


def main() -> int:
    ap = argparse.ArgumentParser(description="Probe SharePoint write access (Graph app-only)")
    ap.add_argument("--keep", action="store_true", help="ไม่ลบข้อมูลทดสอบหลังรัน")
    args = ap.parse_args()

    tenant = os.environ.get("SP_TENANT", "").strip()
    site_url = os.environ.get("SP_SITE_URL", "").strip()
    doc_library = os.environ.get("SP_DOC_LIBRARY", "Shared Documents").strip() or "Shared Documents"
    client_id = os.environ.get("SP_CLIENT_ID", "").strip()
    secret = os.environ.get("SP_CLIENT_SECRET", "").strip()

    if not (tenant and site_url):
        print("ยังไม่ตั้ง SP_TENANT / SP_SITE_URL ใน .env", file=sys.stderr)
        return 2
    if not (client_id and secret):
        print("สคริปต์นี้ต้องใช้ Graph app-only — ตั้ง SP_CLIENT_ID + SP_CLIENT_SECRET ใน .env ก่อน\n"
              "(ถ้ายังไม่มี ดู docs/sharepoint_export_setup.md วิธี A)", file=sys.stderr)
        return 2

    host = site_url.split("/")[2]
    site_rel = "/" + "/".join(site_url.split("/")[3:])
    print(f"Site     : {site_url}")
    print(f"Library  : {doc_library}")

    token = _token(tenant, client_id, secret)
    H = {"Authorization": f"Bearer {token}"}
    roles = _roles(token)
    print(f"Auth     : Graph app-only (client secret)")
    print(f"Roles    : {', '.join(roles) if roles else '(none in token)'}")
    print("-" * 60)

    # resolve site + drive
    r = requests.get(f"{_GRAPH}/sites/{host}:{site_rel}", headers=H, timeout=30)
    r.raise_for_status()
    site_id = r.json()["id"]
    drives = requests.get(f"{_GRAPH}/sites/{site_id}/drives", headers=H, timeout=30).json()["value"]
    drive_id = next((d["id"] for d in drives if d["name"] == doc_library), None)
    if not drive_id:
        print(f"ไม่พบ library {doc_library!r}", file=sys.stderr)
        return 1

    results: list = []
    folder = f"_wtest_{_TS}"
    file_path = f"{folder}/probe.txt"
    created = {"folder": None, "file": None, "list": None, "item": None}

    # 1. READ
    _step(results, "1. Read files", lambda: requests.get(
        f"{_GRAPH}/drives/{drive_id}/root/children", headers=H, timeout=30
    ).raise_for_status())

    # 2. FOLDER
    def mk_folder():
        rr = requests.post(f"{_GRAPH}/drives/{drive_id}/root/children", headers=H, timeout=30,
                           json={"name": folder, "folder": {},
                                 "@microsoft.graph.conflictBehavior": "fail"})
        rr.raise_for_status()
        return rr.json()
    created["folder"] = _step(results, "2. Folder create", mk_folder)

    # 3-4. FILE write + update
    def upload(content: bytes):
        rr = requests.put(f"{_GRAPH}/drives/{drive_id}/root:/{file_path}:/content",
                          headers={**H, "Content-Type": "text/plain"}, data=content, timeout=60)
        rr.raise_for_status()
        return rr.json()
    if created["folder"]:
        created["file"] = _step(results, "3. File write", lambda: upload(b"probe v1\n"))
        if created["file"]:
            _step(results, "4. File update", lambda: upload(b"probe v2 updated\n"))

    # 5. NEW LIST + 6/7 items & columns
    def mk_list():
        rr = requests.post(f"{_GRAPH}/sites/{site_id}/lists", headers=H, timeout=30,
                           json={"displayName": f"WTest {_TS}",
                                 "list": {"template": "genericList"},
                                 "columns": [{"name": "ProbeNote", "text": {}},
                                             {"name": "Score", "number": {}}]})
        rr.raise_for_status()
        return rr.json()
    created["list"] = _step(results, "5. New list create", mk_list)

    if created["list"]:
        list_id = created["list"]["id"]

        def add_item():
            rr = requests.post(f"{_GRAPH}/sites/{site_id}/lists/{list_id}/items", headers=H,
                               timeout=30, json={"fields": {"Title": "probe", "ProbeNote": "created",
                                                            "Score": 1}})
            rr.raise_for_status()
            return rr.json()
        created["item"] = _step(results, "6. List item create", add_item)

        if created["item"]:
            item_id = created["item"]["id"]
            _step(results, "7. List item update", lambda: requests.patch(
                f"{_GRAPH}/sites/{site_id}/lists/{list_id}/items/{item_id}/fields",
                headers=H, timeout=30, json={"ProbeNote": "updated", "Score": 99}
            ).raise_for_status())

    # 8. CLEANUP
    if args.keep:
        print("  [SKIP] 8. Cleanup — --keep")
    else:
        if created["file"]:
            _step(results, "8a. File delete", lambda: requests.delete(
                f"{_GRAPH}/drives/{drive_id}/items/{created['file']['id']}", headers=H, timeout=30
            ).raise_for_status())
        if created["folder"]:
            _step(results, "8b. Folder delete", lambda: requests.delete(
                f"{_GRAPH}/drives/{drive_id}/items/{created['folder']['id']}", headers=H, timeout=30
            ).raise_for_status())
        if created["list"]:
            _step(results, "8c. List delete", lambda: requests.delete(
                f"{_GRAPH}/sites/{site_id}/lists/{created['list']['id']}", headers=H, timeout=30
            ).raise_for_status())

    # verdict
    print("-" * 60)
    write = [(n, ok) for n, ok in results if not n.startswith("1.")]
    read_ok = any(n.startswith("1.") and ok for n, ok in results)
    all_write = write and all(ok for _, ok in write)
    print(f"Read  : {'YES' if read_ok else 'NO'}")
    if all_write:
        print("Write : YES — Service Principal อ่าน/เขียน SharePoint ได้ครบ")
    elif any(ok for _, ok in write):
        print("Write : PARTIAL — ดูบรรทัด FAIL ด้านบน")
    else:
        print("Write : NO — เขียนไม่ได้ (ปกติ 403 = SP ไม่มีสิทธิ์ Write บน site นี้)\n"
              "        ให้ grant Sites.ReadWrite.All หรือผูก Sites.Selected + Write รายไซต์ "
              "แล้ว admin consent")
    return 0 if read_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
