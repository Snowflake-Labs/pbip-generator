# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""One Power BI table, backed by a base object or by a SQL definition.

Ported from an earlier prototype, with `storage_mode`, `hierarchies`, and `synonyms` added.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

from pbipgen.ir.column import Column
from pbipgen.ir.enums import StorageMode
from pbipgen.ir.hierarchy import Hierarchy
from pbipgen.ir.measure import Measure
from pbipgen.ir.synonym import Synonym


@dataclass(frozen=True)
class Table:
    """One Power BI table, backed by a base object or by a SQL definition.

    Exactly one of `base_table` / `definition_sql` carries the source. A semantic view's
    logical table usually names a base table FQN; occasionally it is defined by a SQL query
    instead, in which case there is no FQN to select from and the definition becomes the inner
    query of the partition.
    """

    name: str
    columns: tuple[Column, ...] = ()
    measures: tuple[Measure, ...] = ()
    hierarchies: tuple[Hierarchy, ...] = ()
    base_database: str = ""
    base_schema: str = ""
    base_name: str = ""
    definition_sql: str = ""
    primary_key: tuple[str, ...] = ()
    comment: str = ""
    storage_mode: StorageMode = StorageMode.DIRECT_QUERY
    synonyms: tuple[Synonym, ...] = ()
    # Whether this table's partition runs a `Value.NativeQuery` SELECT (True, the default and
    # today's only behaviour) or navigates directly to the base object with `Snowflake.Databases`
    # (False). Only `passes/navigation.py` ever sets this to False, and only once every column
    # has been proven either a bare passthrough or backed by a whitelisted `dax_expression` --
    # see that module for why this can never be decided per-column.
    uses_native_query: bool = True
    # A date table (`dataCategory: Time`, `isKey` on the key): set only by `passes/metadata.py`,
    # and only when `primary_key` is a single DATE column.
    is_date_table: bool = False
    # Alternate keys (OSSIE `unique_keys`): each names columns that are unique together. Read
    # only by `passes/relationships/cardinality.py`, where a relationship whose target columns
    # match one of these has a verified one side just as a primary-key match does.
    unique_keys: tuple[tuple[str, ...], ...] = ()

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("Table.name must not be empty")
        if not self.base_name and not self.definition_sql:
            raise ValueError(
                f"Table {self.name!r} has neither a base table nor a definition_sql; "
                "there is nothing to select from"
            )
        # Power BI resolves column and measure names in one namespace per table, and does so
        # case-insensitively. A collision loads as a corrupt model with no useful error, so
        # catch it here where the offending names are still in hand.
        seen: dict[str, str] = {}
        for label, names in (
            ("column", [c.name for c in self.columns]),
            ("measure", [m.name for m in self.measures]),
        ):
            for n in names:
                key = n.casefold()
                if key in seen:
                    raise ValueError(
                        f"Table {self.name!r} has a case-insensitive name collision: "
                        f"{label} {n!r} conflicts with {seen[key]!r}"
                    )
                seen[key] = n
        for h in self.hierarchies:
            if h.home_table.casefold() != self.name.casefold():
                raise ValueError(
                    f"Table {self.name!r} carries hierarchy {h.name!r} whose home_table is "
                    f"{h.home_table!r}"
                )
            column_names = {c.name.casefold() for c in self.columns}
            missing = [lvl for lvl in h.levels if lvl.casefold() not in column_names]
            if missing:
                raise ValueError(
                    f"Hierarchy {h.name!r} on table {self.name!r} references columns not on "
                    f"the table: {missing!r}"
                )

    @property
    def base_fqn(self) -> str:
        """Fully-qualified base object name, or empty when the table is definition-backed."""
        if not self.base_name:
            return ""
        parts = [p for p in (self.base_database, self.base_schema, self.base_name) if p]
        return ".".join(f'"{p}"' for p in parts)

    def column(self, name: str) -> Column | None:
        key = name.casefold()
        for c in self.columns:
            if c.name.casefold() == key:
                return c
        return None

    def measure(self, name: str) -> Measure | None:
        key = name.casefold()
        for m in self.measures:
            if m.name.casefold() == key:
                return m
        return None

    def with_columns(self, columns: Sequence[Column]) -> Table:
        return replace(self, columns=tuple(columns))

    def with_measures(self, measures: Sequence[Measure]) -> Table:
        return replace(self, measures=tuple(measures))
