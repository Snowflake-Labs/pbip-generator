# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""The adapter -> pass boundary. Every adapter produces one of these; no pass knows which.

Generic across every source format (Snowflake `DESCRIBE SEMANTIC VIEW`, Apache OSSIE YAML, and
whatever comes next): this module has no knowledge of any particular adapter, and no adapter
should be imported for the sole purpose of reusing these two dataclasses.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from pbipgen.ir import AccessModifier, Model, Synonym
from pbipgen.ir.relationship import NonEquiJoin


@dataclass(frozen=True)
class NonAdditiveDimension:
    """One dimension of a metric's `NON ADDITIVE BY (...)` clause.

    `nulls_last` is the *effective* NULL placement: when the clause gives none it is Snowflake's
    ORDER BY default, NULLS LAST for ascending and NULLS FIRST for descending, resolved by the
    adapter so no pass has to know that rule. `table` is empty when the source did not qualify
    the dimension.
    """

    table: str
    dimension: str
    descending: bool = False
    nulls_last: bool = True


class ExtractedMetric:
    """A metric or derived metric, still in SQL form.

    Kept separate from `Measure` because translation has not happened yet: a metric whose SQL
    the translator refuses becomes a diagnostic, not a measure, and the IR must never hold a
    measure without valid DAX.
    """

    __slots__ = (
        "access_modifier",
        "comment",
        "data_type",
        "display_folder",
        "fields_qualified",
        "format_string",
        "is_dax",
        "is_derived",
        "name",
        "non_additive",
        "non_additive_aligned",
        "sql",
        "synonyms",
        "table",
        "using_relationships",
    )

    def __init__(
        self,
        name: str,
        sql: str,
        data_type: str,
        comment: str,
        table: str,
        is_derived: bool,
        access_modifier: AccessModifier,
        synonyms: tuple[Synonym, ...] = (),
        is_dax: bool = False,
        using_relationships: tuple[str, ...] = (),
        non_additive: tuple[NonAdditiveDimension, ...] = (),
        non_additive_aligned: bool = False,
        format_string: str = "",
        display_folder: str = "",
        fields_qualified: bool = False,
    ) -> None:
        self.name = name
        self.sql = sql
        self.data_type = data_type
        self.comment = comment
        self.table = table
        self.is_derived = is_derived
        self.access_modifier = access_modifier
        self.synonyms = synonyms
        # `sql` already holds DAX, not SQL, when this is set. The field keeps its name because
        # every other producer and consumer treats it as the metric's source expression, and a
        # second field would have to be threaded through code that does not care which it is;
        # `passes/measures.py` is the one place the distinction matters, and it reads this flag.
        self.is_dax = is_dax
        # The source relationship names of a metric's `USING (...)` clause: the join path it
        # is evaluated over where several join its table to a dimension (`passes/measures.py`).
        self.using_relationships = using_relationships
        # `NON ADDITIVE BY (...)`: the metric aggregates only the rows that sort last by these
        # dimensions within each group (`passes/measures.py::_apply_non_additive`). `ALIGNED BY`
        # is recorded so it can be refused by name rather than translated as the plain form.
        self.non_additive = non_additive
        self.non_additive_aligned = non_additive_aligned
        # Presentation set by the source (an OSSIE `POWER_BI` nonportable extension). An explicit
        # format string wins over a `[pbipgen:format=...]` directive in the comment.
        self.format_string = format_string
        self.display_folder = display_folder
        # OSSIE 0.3: a qualified reference `dataset.name` always names a *field* of that dataset,
        # never a metric -- a metric is reached only through `AGG(dataset.metric)`, which the
        # reader has already rewritten to a bare metric name. Without this, the measure-first
        # resolution of derived metrics would bind `a.revenue` to a measure named `revenue` on
        # some other table.
        self.fields_qualified = fields_qualified

    @property
    def is_private(self) -> bool:
        return self.access_modifier is AccessModifier.PRIVATE

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"ExtractedMetric({self.name}, derived={self.is_derived}, dax={self.is_dax})"


class Extraction:
    """The raw graph, before translation and before relationship refinement."""

    def __init__(self, model: Model, metrics: Sequence[ExtractedMetric]) -> None:
        self.model = model
        self.metrics = list(metrics)
        self.non_equi_joins: list[NonEquiJoin] = []
