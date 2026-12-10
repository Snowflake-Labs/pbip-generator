# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Plan and compare the probe queries that prove a proposed metric matches its DAX.

Pure: this module builds query text and compares result sets. `runtime` runs the queries
(`executeQueries` on Power BI, `SEMANTIC_VIEW()` on a scratch copy of the patched view).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum

Row = tuple[object, ...]


class Verdict(str, Enum):
    MATCH = "MATCH"
    MISMATCH = "MISMATCH"
    INCONCLUSIVE = "INCONCLUSIVE"


@dataclass(frozen=True)
class Probe:
    dimensions: tuple[str, ...]  # column names on the measure's home table


@dataclass(frozen=True)
class Result:
    verdict: Verdict
    reason: str = ""
    differences: tuple[tuple[Row, Row | None, Row | None], ...] = ()


def plan_probes(columns: Sequence[str], max_dimensions: int = 2) -> list[Probe]:
    """The grand total, then one grouping by up to `max_dimensions` of the table's columns."""
    probes = [Probe(())]
    if columns:
        probes.append(Probe(tuple(columns[:max_dimensions])))
    return probes


def _dax_name(name: str) -> str:
    return "'" + name.replace("'", "''") + "'"


def _dax_col(table: str, col: str) -> str:
    return f"{_dax_name(table)}[{col.replace(']', ']]')}]"


def dax_query(table: str, measure: str, probe: Probe, row_cap: int = 200) -> str:
    m = f"[{measure.replace(']', ']]')}]"
    if not probe.dimensions:
        return f'EVALUATE ROW("v", {m})'
    cols = ", ".join(_dax_col(table, d) for d in probe.dimensions)
    body = f'SUMMARIZECOLUMNS({cols}, "v", {m})'
    return f"EVALUATE TOPN({row_cap}, {body}, {_dax_col(table, probe.dimensions[0])})"


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def sql_query(view: str, table: str, metric: str, probe: Probe, row_cap: int = 200) -> str:
    parts = [f"METRICS {_ident(table)}.{_ident(metric)}"]
    if probe.dimensions:
        dims = ", ".join(f"{_ident(table)}.{_ident(d)}" for d in probe.dimensions)
        parts.append(f"DIMENSIONS {dims}")
    # `view` is an already-quoted identifier from `runtime`; every other name is quoted here.
    return f"SELECT * FROM SEMANTIC_VIEW({view} {' '.join(parts)}) LIMIT {int(row_cap)}"  # noqa: S608


def _close(a: object, b: object, rel_tol: float) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool) or isinstance(a, str) or isinstance(b, str):
        return str(a) == str(b)
    try:
        fa, fb = float(a), float(b)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return str(a) == str(b)
    return math.isclose(fa, fb, rel_tol=rel_tol, abs_tol=1e-12)


def _sortkey(row: Row) -> tuple[str, ...]:
    return tuple("" if v is None else str(v) for v in row[:-1])


def compare(
    dax_rows: Sequence[Row],
    sql_rows: Sequence[Row],
    rel_tol: float = 1e-6,
) -> Result:
    """Rows are `(*dimension values, measure value)`; order is irrelevant, BLANK equals NULL."""
    if not dax_rows and not sql_rows:
        return Result(Verdict.INCONCLUSIVE, "both sides returned no rows")
    left = {_sortkey(r): r for r in dax_rows}
    right = {_sortkey(r): r for r in sql_rows}
    diffs: list[tuple[Row, Row | None, Row | None]] = []
    for k in sorted(set(left) | set(right)):
        a, b = left.get(k), right.get(k)
        if a is None or b is None or not _close(a[-1], b[-1], rel_tol):
            diffs.append(((*k,), a, b))
    if diffs:
        return Result(Verdict.MISMATCH, f"{len(diffs)} differing row(s)", tuple(diffs))
    return Result(Verdict.MATCH)


def overall(results: Mapping[str, Result]) -> Result:
    """One verdict for a proposal: any MISMATCH wins, then any INCONCLUSIVE, else MATCH."""
    for want in (Verdict.MISMATCH, Verdict.INCONCLUSIVE):
        for r in results.values():
            if r.verdict is want:
                return r
    return Result(Verdict.MATCH)


def inconclusive(reason: str) -> Result:
    return Result(Verdict.INCONCLUSIVE, reason)
