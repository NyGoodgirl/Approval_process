"""Map a company's source system to its final table and snapshot name.

SAP and NON_SAP companies load into separate final tables. The table names are a
fixed whitelist here, never read from config, because they are spliced into SQL.
The system for a company comes from routing_rule.source_system, falling back to
source_registry.source_system.
"""

from __future__ import annotations

from typing import Dict, Optional

DEFAULT_SYSTEM = "NON_SAP"

# "table" is the final table of the old 7-column (CANONICAL) layout. Since the cut-over the names
# dbo.non_sap_target / dbo.sap_target belong to the WIDE tables (see wide_layout.TABLES), and the
# old tables were renamed to *_old7. No active source uses CANONICAL any more; the path is kept
# so its regression tests keep running.
SYSTEMS: Dict[str, Dict[str, str]] = {
    "NON_SAP": {"table": "[dbo].[non_sap_target_old7]", "snapshot_prefix": "NON_SAP"},
    "SAP": {"table": "[dbo].[sap_target_old7]", "snapshot_prefix": "SAP"},
}


def normalize(system: Optional[str]) -> str:
    """Return a supported system name (default NON_SAP); raise on anything else."""
    s = (system or DEFAULT_SYSTEM).strip().upper()
    if s not in SYSTEMS:
        raise ValueError(f"unsupported source_system: {system!r}")
    return s


def target_table(system: Optional[str]) -> str:
    return SYSTEMS[normalize(system)]["table"]


def snapshot_name(cycle: str, system: Optional[str] = None) -> str:
    """Monthly snapshot table name, e.g. NON_SAP_202611 or SAP_202611."""
    return f"{SYSTEMS[normalize(system)]['snapshot_prefix']}_{cycle.replace('-', '')}"
