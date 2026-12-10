# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Ambiguous-path detection and resolution.

Ported from an earlier prototype (itself ported from an earlier
`pbi_helpers/pbit_builder.py`), unchanged.

Power BI requires that where multiple paths exist between two tables, all but one is inactive --
a model with an ambiguous active path refuses to load.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace

from pbipgen.diagnostics import Code, Diagnostic, Severity
from pbipgen.ir import Model, Relationship

MAX_PATH_DEPTH = 10
MAX_PATHS_PER_PAIR = 100


def detect_ambiguous_paths(
    relationships: Sequence[Relationship],
) -> tuple[list[Relationship], list[Relationship]]:
    """Split relationships into (active, inactive).

    Power BI requires that where multiple paths exist between two tables, all but one is
    inactive -- a model with an ambiguous active path refuses to load.

    The traversal is bounded (`MAX_PATH_DEPTH`, `MAX_PATHS_PER_PAIR`) because path enumeration
    is exponential in a densely connected model, and the 912-row corpus view is exactly the
    shape that would hang an unbounded search. See `_detect_ambiguous_paths` for the diagnostic
    that fires when a bound actually truncates enumeration.
    """
    active, inactive, _truncated = _detect_ambiguous_paths(relationships)
    return active, inactive


def _detect_ambiguous_paths(
    relationships: Sequence[Relationship],
) -> tuple[list[Relationship], list[Relationship], list[tuple[str, str]]]:
    """`detect_ambiguous_paths`, plus the (table, center) pairs whose enumeration was truncated."""
    if not relationships:
        return [], [], []

    graph: dict[str, list[tuple[str, Relationship]]] = defaultdict(list)
    all_tables: set[str] = set()

    for rel in relationships:
        graph[rel.from_table].append((rel.to_table, rel))
        all_tables.add(rel.from_table)
        all_tables.add(rel.to_table)

    def find_all_paths(
        start: str,
        end: str,
        visited: set[str] | None = None,
        depth: int = 0,
        hit: list[bool] | None = None,
    ) -> list[list[Relationship]]:
        if visited is None:
            visited = set()
        if depth > MAX_PATH_DEPTH:
            if hit is not None:
                hit.append(True)
            return []
        if start == end:
            return [[]]
        if start in visited:
            return []
        visited = visited | {start}
        paths: list[list[Relationship]] = []
        for next_table, rel in graph[start]:
            for path in find_all_paths(next_table, end, visited, depth + 1, hit):
                paths.append([rel, *path])
                if len(paths) >= MAX_PATHS_PER_PAIR:
                    if hit is not None:
                        hit.append(True)
                    return paths
        return paths

    target_counts: dict[str, int] = defaultdict(int)
    for rel in relationships:
        target_counts[rel.to_table] += 1

    diamond_centers = {t for t, count in target_counts.items() if count > 1}
    to_deactivate: set[str] = set()
    truncated: list[tuple[str, str]] = []

    for center in sorted(diamond_centers):
        for table in sorted(all_tables):
            if table == center:
                continue
            hit: list[bool] = []
            paths = find_all_paths(table, center, hit=hit)
            if hit:
                truncated.append((table, center))
            if len(paths) <= 1:
                continue
            # Prefer the shortest path; ties broken by relationship id so the choice is
            # deterministic rather than dependent on traversal order.
            paths_sorted = sorted(paths, key=lambda p: (len(p), [r.id for r in p]))
            shortest_ids = {r.id for r in paths_sorted[0]}
            for path in paths_sorted[1:]:
                for rel in path:
                    if rel.id not in shortest_ids:
                        to_deactivate.add(rel.id)

    # Multiple relationships between the SAME pair of tables (e.g. two FK columns on one fact
    # table both pointing at one dimension, such as SHIP_REGION and BILL_REGION -> REGION):
    # keep the first, deactivate the rest. Scoped to (from_table, to_table) rather than just
    # to_table, so independent fact tables sharing a dimension (a normal star schema / role-
    # playing dimension, e.g. two separate fact tables each with their own single relationship
    # into the same dimension) are NOT affected -- Power BI only restricts a second relationship
    # between the identical pair of tables, not multiple fact tables pointing at one dimension.
    for center in sorted(diamond_centers):
        direct = sorted((r for r in relationships if r.to_table == center), key=lambda r: r.id)
        by_pair: dict[tuple[str, str], list[Relationship]] = defaultdict(list)
        for rel in direct:
            by_pair[(rel.from_table, rel.to_table)].append(rel)
        for pair_rels in by_pair.values():
            for secondary in pair_rels[1:]:
                to_deactivate.add(secondary.id)

    active: list[Relationship] = []
    inactive: list[Relationship] = []
    for rel in relationships:
        if rel.id in to_deactivate:
            inactive.append(replace(rel, is_active=False))
        else:
            active.append(replace(rel, is_active=True))
    return active, inactive, truncated


def resolve_ambiguous_paths(model: Model) -> Model:
    """Apply `detect_ambiguous_paths`, reporting each deactivation."""
    active, inactive, truncated = _detect_ambiguous_paths(model.relationships)
    diagnostics = [
        Diagnostic(
            code=Code.AMBIGUOUS_PATH_DEACTIVATED,
            severity=Severity.WARNING,
            subject=f"{rel.from_table} -> {rel.to_table}",
            message=(
                "relationship was marked inactive because another path already connects these "
                "tables; Power BI permits only one active path between any two tables"
            ),
            remedy=(
                "to use this path in a visual, wrap the measure in "
                f"USERELATIONSHIP('{rel.from_table}'[{rel.from_column}], "
                f"'{rel.to_table}'[{rel.to_column}])"
            ),
        )
        for rel in inactive
    ]
    diagnostics.extend(
        Diagnostic(
            code=Code.PATH_ENUMERATION_TRUNCATED,
            severity=Severity.WARNING,
            subject=f"{table} -> {center}",
            message=(
                f"path enumeration between {table!r} and {center!r} hit MAX_PATH_DEPTH="
                f"{MAX_PATH_DEPTH} or MAX_PATHS_PER_PAIR={MAX_PATHS_PER_PAIR}; the shortest "
                "path kept active may not be the true shortest path, only the shortest among "
                "those enumerated"
            ),
            remedy=(
                "if this pair's relationship graph is intentionally this dense, verify the "
                "active path by hand and add an explicit USERELATIONSHIP where needed"
            ),
        )
        for table, center in truncated
    )
    # Preserve the original ordering rather than active-then-inactive: relationship order is
    # visible in the emitted artifact, and reordering it would churn golden files.
    by_id = {r.id: r for r in active + inactive}
    ordered = [by_id[r.id] for r in model.relationships if r.id in by_id]
    return model.with_relationships(ordered).add_diagnostics(diagnostics)
