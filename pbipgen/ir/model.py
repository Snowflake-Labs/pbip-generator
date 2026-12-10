# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""A complete semantic model, plus everything the caller should be told about it.

Ported from an earlier prototype, with `roles` added and diagnostics moved to
`pbipgen.diagnostics` (shared across the whole pipeline, not just the IR).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from pbipgen.diagnostics import Diagnostic, Severity
from pbipgen.ir.column import DAX_FORBIDDEN_NAME_CHARS, Column
from pbipgen.ir.measure import Measure
from pbipgen.ir.relationship import Relationship
from pbipgen.ir.role import Role
from pbipgen.ir.table import Table


@dataclass(frozen=True)
class Model:
    """A complete semantic model, plus everything the caller should be told about it."""

    name: str
    tables: tuple[Table, ...] = ()
    relationships: tuple[Relationship, ...] = ()
    roles: tuple[Role, ...] = ()
    diagnostics: tuple[Diagnostic, ...] = ()
    description: str = ""
    source_fqn: str = ""
    culture: str = "en-US"
    extensions: tuple[tuple[str, str], ...] = ()

    def table(self, name: str) -> Table | None:
        key = name.casefold()
        for t in self.tables:
            if t.name.casefold() == key:
                return t
        return None

    @property
    def errors(self) -> tuple[Diagnostic, ...]:
        return tuple(d for d in self.diagnostics if d.severity is Severity.ERROR)

    @property
    def measures(self) -> tuple[Measure, ...]:
        return tuple(m for t in self.tables for m in t.measures)

    def add_diagnostics(self, extra: Sequence[Diagnostic]) -> Model:
        return replace(self, diagnostics=tuple(list(self.diagnostics) + list(extra)))

    def with_tables(self, tables: Sequence[Table]) -> Model:
        return replace(self, tables=tuple(tables))

    def with_added_columns(self, additions: Mapping[str, Sequence[Column]]) -> Model:
        """Extend each table's columns with `additions[table.name]`, table by table.

        The shared merge step behind `passes/projection.py`, `passes/directquery_pushdown.py`,
        and `passes/relationships/composite_keys.py` -- each pass collects new columns per table
        into an `additions: dict[str, list[Column]]` for its own reason, but all three then need
        this same fan-out back onto the model (`DUP-3`).
        """
        return self.with_tables(
            [
                t.with_columns(list(t.columns) + list(additions[t.name]))
                if additions.get(t.name)
                else t
                for t in self.tables
            ]
        )

    def with_relationships(self, relationships: Sequence[Relationship]) -> Model:
        return replace(self, relationships=tuple(relationships))

    def validate(self) -> list[str]:
        """Structural checks that must hold before serialization.

        Returns a list of problems rather than raising, so a caller can report all of them at
        once. An empty list is the precondition for emitting an artifact.
        """
        problems: list[str] = []
        names = [t.name for t in self.tables]
        dupes = {n for n in names if sum(1 for m in names if m.casefold() == n.casefold()) > 1}
        for n in sorted(dupes):
            problems.append(f"duplicate table name (case-insensitive): {n!r}")

        if DAX_FORBIDDEN_NAME_CHARS.search(self.name):
            problems.append(f"model name {self.name!r} contains a character Power BI forbids")

        for t in self.tables:
            if DAX_FORBIDDEN_NAME_CHARS.search(t.name):
                problems.append(
                    f"table name {t.name!r} contains a character Power BI forbids in a table name"
                )
            for c in t.columns:
                if DAX_FORBIDDEN_NAME_CHARS.search(c.name):
                    problems.append(
                        f"table {t.name!r} column {c.name!r} contains a character Power BI "
                        "forbids in a column name"
                    )
                if c.sort_by_column and t.column(c.sort_by_column) is None:
                    problems.append(
                        f"table {t.name!r} column {c.name!r} has sort_by_column "
                        f"{c.sort_by_column!r}, which is not a column on the table"
                    )
            for m in t.measures:
                if DAX_FORBIDDEN_NAME_CHARS.search(m.name):
                    problems.append(
                        f"table {t.name!r} measure {m.name!r} contains a character Power BI "
                        "forbids in a measure name"
                    )
                if m.home_table.casefold() != t.name.casefold():
                    problems.append(
                        f"measure {m.name!r} is attached to table {t.name!r} but declares "
                        f"home_table {m.home_table!r}"
                    )

        for r in self.relationships:
            src, dst = self.table(r.from_table), self.table(r.to_table)
            if src is None:
                problems.append(
                    f"relationship {r.name!r} references unknown table {r.from_table!r}"
                )
            elif src.column(r.from_column) is None:
                problems.append(
                    f"relationship {r.name!r} references unknown column "
                    f"{r.from_table}[{r.from_column}]"
                )
            if dst is None:
                problems.append(f"relationship {r.name!r} references unknown table {r.to_table!r}")
            elif dst.column(r.to_column) is None:
                problems.append(
                    f"relationship {r.name!r} references unknown column {r.to_table}[{r.to_column}]"
                )

        # Power BI permits at most one active relationship per unordered table pair.
        active_pairs: dict[tuple[str, str], int] = {}
        for r in self.relationships:
            if not r.is_active:
                continue
            lo, hi = sorted((r.from_table.casefold(), r.to_table.casefold()))
            active_pairs[(lo, hi)] = active_pairs.get((lo, hi), 0) + 1
        for pair, count in sorted(active_pairs.items()):
            if count > 1:
                problems.append(
                    f"{count} active relationships between {pair[0]!r} and {pair[1]!r}; "
                    "Power BI allows exactly one"
                )

        for role in self.roles:
            for tf in role.table_filters:
                if self.table(tf.table) is None:
                    problems.append(f"role {role.name!r} filters unknown table {tf.table!r}")
        return problems


__all__ = ["Model"]
