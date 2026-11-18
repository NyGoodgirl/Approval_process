"""Find which hr source holds a company.

Reads the views of schema hr whose names follow the naming rule

    hr.v_sap_<company digits>   -> source SAP_<digits>,       system SAP,     id column personnel_number
    hr.v_non_sap_<name>         -> source NON_SAP_<NAME>,     system NON_SAP, id column scg_employee_id

and builds a map  (system, company_code) -> candidate sources  from the company_code values that
are really in the data. Other objects in hr (demo views, sap_no_company, test views) do not match
the rule and are never picked. A user therefore names a company, never a table.

Read-only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

SCHEMA = "hr"
ID_COL = {"SAP": "personnel_number", "NON_SAP": "scg_employee_id"}

_SAP_RE = re.compile(r"^v_sap_(\d{1,10})$", re.IGNORECASE)
_NON_SAP_RE = re.compile(r"^v_non_sap_([A-Za-z][A-Za-z0-9_]{0,40})$")


@dataclass(frozen=True)
class Candidate:
    source_key: str
    system: str
    view: str       # schema.name, e.g. hr.v_sap_0740
    id_col: str


def classify(view_name: str, schema: str = SCHEMA) -> Optional[Candidate]:
    """Candidate for a view name that follows the naming rule, else None."""
    m = _SAP_RE.fullmatch(view_name or "")
    if m:
        return Candidate(f"SAP_{m.group(1)}", "SAP", f"{schema}.{view_name}", ID_COL["SAP"])
    m = _NON_SAP_RE.fullmatch(view_name or "")
    if m:
        return Candidate(f"NON_SAP_{m.group(1).upper()}", "NON_SAP", f"{schema}.{view_name}",
                         ID_COL["NON_SAP"])
    return None


def list_candidates(cur) -> List[Candidate]:
    """Views of schema hr that follow the naming rule."""
    cur.execute("SELECT v.name FROM sys.views v JOIN sys.schemas s ON s.schema_id = v.schema_id "
                "WHERE s.name = ? ORDER BY v.name", SCHEMA)
    out = []
    for (name,) in cur.fetchall():
        c = classify(name)
        if c is not None:
            out.append(c)
    return out


def company_map(cur, candidates: List[Candidate]
                ) -> Tuple[Dict[Tuple[str, str], List[Candidate]], List[str]]:
    """{(system, company_code): [candidates holding it]} plus warnings for views that failed to read."""
    cmap: Dict[Tuple[str, str], List[Candidate]] = {}
    warnings: List[str] = []
    for c in candidates:
        name = c.view.split(".", 1)[1]
        try:
            cur.execute(
                f"SELECT DISTINCT LTRIM(RTRIM(CAST([company_code] AS NVARCHAR(64)))) "
                f"FROM [{SCHEMA}].[{name}] WHERE [company_code] IS NOT NULL")
            for (code,) in cur.fetchall():
                if code:
                    cmap.setdefault((c.system, code), []).append(c)
        except Exception as exc:  # noqa: BLE001 - one unreadable view must not stop the sync
            warnings.append(f"อ่าน company_code จาก {c.view} ไม่ได้ ({type(exc).__name__}) ข้ามไป")
    return cmap, warnings


def resolve(cmap: Dict[Tuple[str, str], List[Candidate]], company: str, system: str
            ) -> Tuple[Optional[Candidate], str]:
    """(candidate, "") when exactly one source holds the company, else (None, reason)."""
    found = cmap.get((system, company), [])
    if not found:
        return None, (f"ไม่พบข้อมูลของบริษัท {company} ในตารางของระบบ {system} ใน hr "
                      "(พิมพ์รหัสผิด หรือเลือก System ผิด หรือข้อมูลยังไม่เข้า)")
    if len(found) > 1:
        names = ", ".join(sorted(c.source_key for c in found))
        return None, (f"บริษัท {company} พบในหลาย source ({names}) ระบุ Source ในแถวนี้เอง")
    return found[0], ""
