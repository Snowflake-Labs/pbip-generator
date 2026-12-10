# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""A single-column Power BI relationship.

Ported unchanged from an earlier prototype. Power BI has no composite relationships, so a
multi-column foreign key from the semantic view is reduced to one relationship over a
synthesised surrogate key column on both sides (see `passes/relationships.py`). By the time a
`Relationship` exists, that reduction has already happened -- hence the single
`from_column`/`to_column`.

ASOF and range joins have no representation here: both adapters recognise them by the shape
of the key list (`describe.non_equi_join_type`) and refuse them by name
(`Code.UNSUPPORTED_ASOF_JOIN` / `Code.UNSUPPORTED_RANGE_JOIN`) at extraction time, before an
IR `Relationship` is ever constructed. The Snowflake adapter also records the join as a
`NonEquiJoin` so that the opt-in `--materialise-asof` pass can rebuild it as an equality.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Relationship:
    """A single-column Power BI relationship.

    `is_active` is false for every path but one where multiple paths join the same pair of
    tables; Power BI refuses to load a model with an ambiguous active path.
    """

    from_table: str
    from_column: str
    to_table: str
    to_column: str
    is_active: bool = True
    cross_filtering_behavior: str = "oneDirection"
    to_cardinality: str = "one"
    source_columns: tuple[str, ...] = ()
    ref_columns: tuple[str, ...] = ()
    # The relationship's name in the source (a semantic view's RELATIONSHIP object), which a
    # metric's `USING (...)` clause refers to; empty when the source does not name it.
    source_name: str = ""

    @property
    def id(self) -> str:
        """Stable identity, used for active/inactive bookkeeping across passes."""
        return f"{self.from_table}__{self.from_column}__{self.to_table}__{self.to_column}"

    @property
    def name(self) -> str:
        return f"{self.from_table}_{self.from_column}_{self.to_table}"

    @property
    def is_composite(self) -> bool:
        return len(self.source_columns) > 1


@dataclass(frozen=True)
class NonEquiJoin:
    """An ASOF or range relationship, kept so it can be materialised as an equality.

    `from_columns`/`to_columns` are the equality column pairs; `point_column` is the fact-side
    value that is matched. ASOF uses `asof_column`; a range join uses `start_column` and
    `end_column` (end exclusive).
    """

    kind: str
    subject: str
    from_table: str
    to_table: str
    from_columns: tuple[str, ...]
    to_columns: tuple[str, ...]
    point_column: str
    asof_column: str = ""
    start_column: str = ""
    end_column: str = ""
