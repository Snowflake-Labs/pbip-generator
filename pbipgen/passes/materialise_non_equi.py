# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Opt-in: rebuild an ASOF or range relationship as an ordinary equality (`PBIGEN053`).

Power BI relates two tables on equality only. Snowflake's ASOF and range joins are many-to-one
(an ASOF match is the latest `eff <= value`; a DISTINCT RANGE constraint allows at most one
`start <= value < end`), so the matched reference row can be found per fact row in the fact
table's native query. This pass adds that row's `eff`/`start` value as a hidden computed column
and relates the fact to the reference on `(equality columns, matched value)`; the composite-key
synthesis then reduces it to one surrogate-key relationship. Verified live: ASOF takes the
greatest `eff <= value` on equal keys, a range is `start <= value < end`, and both give NULL
(no related row) when nothing matches.

`build()` runs it only for `--mode import`: the correlated subquery would not fold under
DirectQuery.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from pbipgen.diagnostics import Code, Diagnostic, Severity
from pbipgen.ir import Column, ColumnRole, Model, SummarizeBy, Table
from pbipgen.ir.relationship import NonEquiJoin, Relationship
from pbipgen.serialize.mquery import quote_sql_identifier, table_alias
from pbipgen.translate.column_dax import resolve_bare_reference

_REF_ALIAS = "_PBI_REF"


def _plain(table: Table, column: str) -> str | None:
    """The base-table column behind a logical column, or None if it is computed.

    A key column the view never declared as a dimension is taken to be the base column itself.
    """
    found = table.column(column)
    if found is None:
        return column
    return resolve_bare_reference(found.expression, found.name, home_table=table.name)


def _ref_source(ref: Table) -> str:
    if ref.base_name:
        return ref.base_fqn
    if ref.definition_sql:
        return f"(\n{ref.definition_sql}\n)"
    return ""


def _matched_expression(join: NonEquiJoin, fact: Table, ref: Table) -> tuple[str, str] | str:
    """`(sql, matched ref column)` or a reason the join cannot be materialised."""
    source = _ref_source(ref)
    if not source:
        return f"{ref.name} has no base table or definition to select from"
    fact_alias = table_alias(fact)

    def fact_col(name: str) -> str | None:
        base = _plain(fact, name)
        return None if base is None else f"{fact_alias}.{quote_sql_identifier(base)}"

    def ref_col(name: str) -> str | None:
        base = _plain(ref, name)
        return None if base is None else f"{_REF_ALIAS}.{quote_sql_identifier(base)}"

    conditions: list[str] = []
    for fcol, rcol in zip(join.from_columns, join.to_columns, strict=True):
        f, r = fact_col(fcol), ref_col(rcol)
        if f is None or r is None:
            return f"{fcol}/{rcol} is not a plain column of its table"
        conditions.append(f"{r} = {f}")
    point = fact_col(join.point_column)
    if point is None:
        return f"{join.point_column} is not a plain column of {fact.name}"
    if join.kind == "ASOF":
        eff = ref_col(join.asof_column)
        if eff is None:
            return f"{join.asof_column} is not a plain column of {ref.name}"
        conditions.append(f"{eff} <= {point}")
        sql = f"(SELECT MAX({eff}) FROM {source} AS {_REF_ALIAS} WHERE {' AND '.join(conditions)})"  # noqa: S608
        return sql, join.asof_column
    start, end = ref_col(join.start_column), ref_col(join.end_column)
    if start is None or end is None:
        return f"{join.start_column}/{join.end_column} is not a plain column of {ref.name}"
    conditions += [f"{point} >= {start}", f"{point} < {end}"]
    sql = f"(SELECT MAX({start}) FROM {source} AS {_REF_ALIAS} WHERE {' AND '.join(conditions)})"  # noqa: S608
    return sql, join.start_column


def materialise_non_equi_joins(model: Model, joins: Sequence[NonEquiJoin]) -> Model:
    """Add the matched-key column and equality relationship for each recorded join."""
    additions: dict[str, list[Column]] = {}
    relationships = list(model.relationships)
    refused_subjects: set[str] = set()
    notes: list[Diagnostic] = []
    for join in joins:
        fact, ref = model.table(join.from_table), model.table(join.to_table)
        if fact is None or ref is None:
            continue
        result = _matched_expression(join, fact, ref)
        if isinstance(result, str):
            reason = result
            notes.append(
                Diagnostic(
                    code=Code.NON_EQUI_JOIN_MATERIALISED,
                    severity=Severity.WARNING,
                    subject=join.subject,
                    message=f"the {join.kind} relationship was not materialised: {reason}",
                )
            )
            continue
        sql, ref_value = result
        name = f"_PBI_MATCH_{join.subject.rsplit('.', 1)[-1]}"
        ref_column = ref.column(ref_value)
        data_type = ref_column.data_type if ref_column is not None else "VARCHAR"
        additions.setdefault(fact.name, []).append(
            Column(
                name=name,
                data_type=data_type,
                expression=sql,
                role=ColumnRole.DIMENSION,
                summarize_by=SummarizeBy.NONE,
                is_hidden=True,
                comment=f"pbipgen: the matched {join.kind} value, computed in the native query",
            )
        )
        from_cols = (*join.from_columns, name)
        to_cols = (*join.to_columns, ref_value)
        relationships.append(
            Relationship(
                from_table=fact.name,
                from_column=from_cols[0] if len(from_cols) == 1 else "",
                to_table=ref.name,
                to_column=to_cols[0] if len(to_cols) == 1 else "",
                source_columns=from_cols,
                ref_columns=to_cols,
                source_name=join.subject.rsplit(".", 1)[-1],
            )
        )
        refused_subjects.add(join.subject)
        notes.append(
            Diagnostic(
                code=Code.NON_EQUI_JOIN_MATERIALISED,
                severity=Severity.INFO,
                subject=join.subject,
                message=(
                    f"the {join.kind} relationship ({fact.name} -> {ref.name}) was rebuilt as an "
                    f"equality on the hidden column {fact.name}[{name}], matched in the native "
                    "query"
                ),
            )
        )
    kept = [
        d
        for d in model.diagnostics
        if not (
            d.code in (Code.UNSUPPORTED_ASOF_JOIN, Code.UNSUPPORTED_RANGE_JOIN)
            and d.subject in refused_subjects
        )
    ]
    out = model.with_added_columns(additions)
    out = replace(out, relationships=tuple(relationships), diagnostics=tuple(kept))
    return out.add_diagnostics(notes)


__all__ = ["materialise_non_equi_joins"]
