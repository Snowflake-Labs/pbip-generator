# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""A projected column of a Power BI table.

Ported from an earlier prototype, with the additions the plan calls for: `access_modifier`,
`display_folder`, `sort_by_column`, and `synonyms`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pbipgen.ir.enums import AccessModifier, ColumnRole, SummarizeBy
from pbipgen.ir.synonym import Synonym

# Power BI rejects these characters in a column or measure name outright.
DAX_FORBIDDEN_NAME_CHARS = re.compile(r"[.,;'`:/\\*|?\"&%$!+=()\[\]{}<>\x00-\x1f]")


@dataclass(frozen=True)
class Column:
    """A projected column of a Power BI table.

    `expression` is the *SQL* that produces the value, in the base table's namespace. When it
    equals `name` the column is a bare passthrough; otherwise it is a computed projection
    (`DATE_TRUNC('MONTH', ORDER_DT)`, a `CASE`, or a synthesised composite key) and the
    difference is what the Power Query partition has to render. Storing SQL rather than a
    pre-rendered projection keeps the IR format-neutral and keeps the SQL testable directly in
    Snowflake.
    """

    name: str
    data_type: str
    expression: str = ""
    comment: str = ""
    role: ColumnRole = ColumnRole.DIMENSION
    summarize_by: SummarizeBy | None = None
    is_hidden: bool = False
    is_ratio: bool = False
    access_modifier: AccessModifier = AccessModifier.PUBLIC
    display_folder: str = ""
    sort_by_column: str = ""
    format_string: str = ""
    synonyms: tuple[Synonym, ...] = ()
    # Non-empty only when the navigation pass (`passes/navigation.py`) or the composite-key
    # synthesiser (`passes/relationships.py`) has translated `expression` into a whitelisted DAX
    # equivalent. When set, the table's partition navigates directly to the base object instead
    # of running a native query, and this column becomes a TMDL `type: calculated` column backed
    # by this DAX rather than a sourced column backed by the M partition.
    dax_expression: str = ""

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("Column.name must not be empty")
        # The invariant. Power BI's default aggregation for a numeric column is sum, so a
        # pre-computed per-row ratio is re-aggregated wrongly the instant a visual changes
        # grain -- in Import *and* DirectQuery. Ratios belong in a measure whose DAX is
        # recomputed at the visual's grain; where one is surfaced as a column anyway it must
        # be inert. Enforced here so no future pass can quietly reintroduce the bug.
        if self.is_ratio and self.summarize_by is not SummarizeBy.NONE:
            raise ValueError(
                f"Column {self.name!r} is a ratio and must have summarize_by=NONE; "
                "a summable ratio column re-aggregates incorrectly when a visual changes "
                "grain. Model it as a Measure instead."
            )

    @property
    def sql_expression(self) -> str:
        """The SQL that produces this column, defaulting to a bare reference to its name."""
        return self.expression or self.name

    @property
    def is_computed(self) -> bool:
        return bool(self.expression) and self.expression != self.name

    @property
    def is_calculated(self) -> bool:
        """Whether this column is backed by DAX (`type: calculated`) rather than the partition."""
        return bool(self.dax_expression)

    @property
    def is_private(self) -> bool:
        return self.access_modifier is AccessModifier.PRIVATE
