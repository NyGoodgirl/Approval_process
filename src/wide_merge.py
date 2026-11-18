"""Merge steps for the WIDE layout (target columns mirror an hr table).

Same behaviour as the CANONICAL steps in unified_load.py (close changed rows, insert new
versions, mark missing keys DELETED), but the column list comes from the snapshot table
instead of being fixed. Every statement is scoped by source_key + company_code.

typed_cols is [(column, lower-case sql type)] from wide_layout.snapshot_data_columns_typed.
Column names come from sys.columns and are bracket-quoted; the system name is a whitelist
value from target_systems, so both are safe to splice into SQL.

Hash: CONCAT of N columns would be cut at 4000 characters when every input is
nvarchar(4000), so each chunk starts from an NVARCHAR(MAX) value, and CONCAT is split
into chunks because it accepts at most 254 arguments.
"""

from __future__ import annotations

from typing import List, Tuple

import target_systems as ts

_COLL = "COLLATE Latin1_General_100_CS_AS"
_CHUNK = 100  # columns per CONCAT: 100 values + 100 separators stays under 254 arguments


def _piece(alias: str, col: str, ty: str) -> str:
    ref = f"{alias}.[{col}]"
    if ty in ("nvarchar", "nchar", "varchar", "char"):
        v = ref
    elif ty == "date":
        v = f"CONVERT(NCHAR(10), {ref}, 23)"
    elif ty in ("datetime2", "datetime", "smalldatetime"):
        v = f"CONVERT(NVARCHAR(40), {ref}, 126)"
    else:
        v = f"CONVERT(NVARCHAR(100), {ref})"
    return f"COALESCE({v}, N'<NULL>')"


def hash_expr(alias: str, typed_cols: List[Tuple[str, str]]) -> str:
    """SHA2_256 over every data column, in column order, separated by NCHAR(31)."""
    pieces = [_piece(alias, c, t) for c, t in typed_cols]
    chunks = []
    for i in range(0, len(pieces), _CHUNK):
        body = ", NCHAR(31), ".join(pieces[i:i + _CHUNK])
        chunks.append(f"CONCAT(CONVERT(NVARCHAR(MAX), N''), {body}, NCHAR(31))")
    return f"HASHBYTES('SHA2_256', {' + '.join(chunks)})"


def _cols(typed_cols) -> List[str]:
    return [c for c, _ in typed_cols]


def close_changed(cur, source_key, company, src_rel, valid_from, target, typed_cols) -> int:
    """Close active rows whose hash changed or that were marked DELETED."""
    s_h = hash_expr("s", typed_cols)
    cur.execute(
        f"UPDATE t SET is_active = 0, valid_to = ? "
        f"FROM {target} t "
        f"INNER JOIN {src_rel} s "
        f"  ON s.company_code {_COLL} = t.company_code "
        f" AND s.business_key {_COLL} = t.business_key "
        f"WHERE t.source_key = ? AND t.company_code = ? AND t.is_active = 1 "
        f"  AND (t.row_state = 'DELETED' OR t.row_hash <> {s_h})",
        valid_from, source_key, company)
    return cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0


def insert_new(cur, source_key, company, cycle, request_id, batch_key, src_rel, valid_from,
               target, system, typed_cols) -> int:
    """Insert an ACTIVE row for any key with no active row left."""
    system = ts.normalize(system)
    cols = _cols(typed_cols)
    col_list = ", ".join(f"[{c}]" for c in cols)
    sel_list = ", ".join(f"s.[{c}]" for c in cols)
    s_h = hash_expr("s", typed_cols)
    cur.execute(
        f"INSERT INTO {target} "
        f"(source_key, company_code, business_key, {col_list}, "
        " row_hash, valid_from, valid_to, is_active, row_state, source_system, "
        " cycle_id, request_id, load_batch_key, loaded_at, source_as_of) "
        f"SELECT ?, s.company_code {_COLL}, s.business_key {_COLL}, {sel_list}, "
        f" {s_h}, ?, NULL, 1, 'ACTIVE', '{system}', "
        f" ?, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()), s.source_as_of "
        f"FROM {src_rel} s "
        f"WHERE s.company_code {_COLL} = ? "
        f"  AND NOT EXISTS (SELECT 1 FROM {target} t "
        f"      WHERE t.source_key = ? AND t.company_code = s.company_code {_COLL} "
        f"        AND t.business_key = s.business_key {_COLL} AND t.is_active = 1)",
        source_key, valid_from, cycle, request_id, batch_key, company, source_key)
    return cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0


def _close_and_mark(cur, source_key, company, cycle, request_id, batch_key, valid_from,
                    target, system, typed_cols, where_extra: str, extra_params: tuple) -> int:
    """Close the chosen active rows and insert a DELETED marker copy for each.

    Done through a temp table of row_sk so we do not have to declare every column type.
    The marker is inserted after the close, so the one-active-row unique index holds.
    """
    system = ts.normalize(system)
    cols = _cols(typed_cols)
    col_list = ", ".join(f"[{c}]" for c in cols)
    sel_list = ", ".join(f"t.[{c}]" for c in cols)
    # The temp table is created by statements WITHOUT parameters: pyodbc runs a parameterised
    # statement in its own scope, which would drop a temp table created inside it at once.
    cur.execute("IF OBJECT_ID('tempdb..#wide_del') IS NOT NULL DROP TABLE #wide_del")
    cur.execute("CREATE TABLE #wide_del (row_sk BIGINT NOT NULL PRIMARY KEY)")
    cur.execute(
        f"INSERT INTO #wide_del (row_sk) SELECT t.row_sk FROM {target} t "
        f"WHERE t.source_key = ? AND t.company_code = ? AND t.is_active = 1 "
        f"  AND t.row_state = 'ACTIVE' {where_extra}",
        source_key, company, *extra_params)
    cur.execute(
        f"UPDATE t SET is_active = 0, valid_to = ? FROM {target} t "
        f"JOIN #wide_del d ON d.row_sk = t.row_sk", valid_from)
    n = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
    cur.execute(
        f"INSERT INTO {target} "
        f"(source_key, company_code, business_key, {col_list}, "
        " row_hash, valid_from, valid_to, is_active, row_state, source_system, "
        " cycle_id, request_id, load_batch_key, loaded_at, source_as_of, deleted_at) "
        f"SELECT t.source_key, t.company_code, t.business_key, {sel_list}, "
        f" t.row_hash, ?, NULL, 1, 'DELETED', '{system}', "
        " ?, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()), t.source_as_of, "
        " DATEADD(HOUR, 7, SYSUTCDATETIME()) "
        f"FROM {target} t JOIN #wide_del d ON d.row_sk = t.row_sk",
        valid_from, cycle, request_id, batch_key)
    cur.execute("DROP TABLE #wide_del")
    return n


def delete_detect(cur, source_key, company, cycle, request_id, batch_key, src_rel, valid_from,
                  target, system, typed_cols) -> int:
    """Close rows missing from the snapshot and insert a DELETED marker for each."""
    where_extra = (
        f"AND NOT EXISTS (SELECT 1 FROM {src_rel} s "
        f"WHERE s.company_code {_COLL} = t.company_code "
        f"  AND s.business_key {_COLL} = t.business_key)")
    return _close_and_mark(cur, source_key, company, cycle, request_id, batch_key, valid_from,
                           target, system, typed_cols, where_extra, ())


def close_all(cur, source_key, company, cycle, request_id, batch_key, valid_from,
              target, system, typed_cols) -> int:
    """Close a whole company: mark every active row DELETED."""
    return _close_and_mark(cur, source_key, company, cycle, request_id, batch_key, valid_from,
                           target, system, typed_cols, "", ())
