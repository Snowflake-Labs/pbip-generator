# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Project base-table columns that a metric references but the semantic view never declared.

## Why this exists

Verified against a real production semantic view: **every one of its 8 metrics references
base table columns that are not declared as a DIMENSION or FACT.** For example
`DIV0NULL(SUM(V.CONTRIBUTION_1), SUM(V.LINE_SALES_SELL))` where neither `CONTRIBUTION_1` nor
`LINE_SALES_SELL` is a member of the view. This is not an edge case -- in that view it is the
only case.

That makes sense from Snowflake's side: a metric's expression is evaluated against the *base
table*, so it can reference any column there. It only became a problem here because a Power BI
measure must reference a column of a Power BI table, and the Power BI table is built from the
declared members.

Refusing these metrics would be technically defensible and practically useless: the generator
would emit zero measures for a view whose entire point is its metrics. Instead the referenced
column is projected into the table as a hidden column. That is safe in the one way that
matters -- the column provably exists, because Snowflake validated the metric expression when
the view was created -- and it does not involve guessing any *semantics*.

## What is guessed, and what a wrong guess costs

The column's data type. `DESCRIBE SEMANTIC VIEW` does not report the base table's columns, so
the type is inferred from how the metric uses it: numeric if it appears inside `SUM`/`AVG` or
arithmetic, string otherwise. A wrong guess can fail a refresh naming the column, but it can also
load fine and give a wrong or blank value (live-verified: `MAX` over a guessed string is
lexicographic, `SUM` over one is blank, a boolean compared as a string never matches). Declare the
column in the view to pin its type; `PBIGEN049` names every guessed column.

A live-session variant that reads the base table's real types belongs in the adapter layer; it
is not implemented here because the offline pipeline must work without a connection.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence

import sqlglot
from sqlglot import exp

from pbipgen.diagnostics import Code, Diagnostic, Severity
from pbipgen.extraction import ExtractedMetric
from pbipgen.ir import Column, ColumnRole, Model, SummarizeBy

# Node types whose operands must be numeric. A reference under one of these is a number.
_NUMERIC_CONTEXTS = (exp.Sum, exp.Avg, exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Neg)

# Node types that mean a reference is being compared or combined, not used as a numeric
# operand -- `exp.Predicate` covers every comparison (EQ, NEQ, GT, GTE, LT, LTE, Like, ILike,
# In, Between, Is, ...); `exp.Connector` covers And/Or. `exp.Condition` (the common ancestor of
# nearly everything, including Case/Sum/Column themselves) is too broad to use here.
_BOOLEAN_CONTEXTS = (exp.Predicate, exp.Connector, exp.Not)

# Type assumed for a reference used numerically. NUMBER with a non-zero scale maps to `decimal`,
# which holds integers correctly too -- the safe direction, since `int64` would truncate.
# `passes/directquery_pushdown.py` imports this rather than pinning its own copy, so the two
# assumptions cannot silently diverge (`DUP-3`).
ASSUMED_NUMERIC_SQL_TYPE = "NUMBER(38,8)"
_ASSUMED_STRING_TYPE = "VARCHAR"


def _compared_literals_are_numeric(node: exp.Column, predicate: exp.Expression) -> bool | None:
    """Whether `node` is compared against numeric literal(s) in `predicate`.

    True for `flag = 1`, False for `type_cd = 'INFLUENCE'`, None when the counterpart is not a
    literal at all (another column, a function call) and so says nothing about `node`'s type.

    This is what distinguishes the two cases a bare "inside a comparison" test conflates. The
    comparison itself does not make a column non-numeric -- the *literal it is compared to* is
    the evidence. `IS_FOOD_GM_SHRINKAGE_FLAG = 1` is a numeric column; assuming otherwise emits
    `dataType: string` against a `= 1` filter, which Analysis Services rejects at query time with
    "DAX comparison operations do not support comparing values of type Text with values of type
    Integer" -- a model that generates and deploys cleanly and then fails on every query of that
    measure.
    """
    others: list[exp.Expression] = []
    if isinstance(predicate, exp.In):
        if node not in list(predicate.this.find_all(exp.Column)):
            return None
        others = list(predicate.expressions)
    elif isinstance(predicate, exp.Between):
        if node not in list(predicate.this.find_all(exp.Column)):
            return None
        others = [e for e in (predicate.args.get("low"), predicate.args.get("high")) if e]
    else:
        left, right = predicate.this, predicate.args.get("expression")
        if left is None or right is None:
            return None
        in_left = node in list(left.find_all(exp.Column))
        others = [right] if in_left else [left]

    literals = [o for o in others if isinstance(o, exp.Literal)]
    if not literals or len(literals) != len(others):
        return None
    if all(lit.is_number for lit in literals):
        return True
    if all(lit.is_string for lit in literals):
        return False
    return None


def _is_numeric_use(node: exp.Column) -> bool:
    parent = node.parent
    while parent is not None:
        if isinstance(parent, _BOOLEAN_CONTEXTS):
            # A column being compared or combined in a boolean expression (e.g. the WHEN
            # condition of a CASE) is not itself the numeric operand -- even when that CASE's
            # THEN/ELSE result is later summed by an enclosing SUM. Stop before crossing the
            # comparison, or a text column like `... = 'INFLUENCE'` gets misread as numeric
            # just because it sits inside `SUM(CASE WHEN ... THEN <amount> END)`. Confirmed
            # live on SV_ONLINE_PICK's FAILED_ITEM_COUNT_INFLUENCE /
            # FAILED_ITEM_COUNT_NON_INFLUENCE.
            #
            # ...but *which* literal it is compared to settles the type when there is one, so a
            # 0/1 flag (`... = 1`) is not swept up with the text case. Only a genuinely
            # indeterminate comparison falls back to non-numeric. `exp.Predicate` is a mixin, not
            # an `Expression` subclass, hence the second isinstance to narrow for the call.
            if isinstance(parent, exp.Predicate) and isinstance(parent, exp.Expression):
                verdict = _compared_literals_are_numeric(node, parent)
                if verdict is not None:
                    return verdict
            return False
        if isinstance(parent, _NUMERIC_CONTEXTS):
            return True
        if isinstance(parent, (exp.Min, exp.Max, exp.Count)):
            # MIN/MAX/COUNT are type-agnostic, so they say nothing either way; keep looking
            # outward in case the aggregate itself sits in arithmetic.
            parent = parent.parent
            continue
        parent = parent.parent
    return False


def _references(sql: str) -> list[tuple[str, str, bool, str]]:
    """`(qualifier, name, used_numerically, sql_reference)` for each column reference.

    `sql_reference` is the reference respelled for the projected column's expression: qualified,
    and with each part quoted exactly when the metric's SQL quoted it. A quoted identifier is
    case-sensitive and may be a reserved word (`"ORDER"."SELECT"`), so dropping its quotes would
    emit SQL that names a different column, or does not parse.
    """
    if not sql or not sql.strip():
        return []
    try:
        tree = sqlglot.parse_one(sql, read="snowflake")
    except Exception:
        return []
    if not isinstance(tree, exp.Expression):
        return []
    return [
        (node.table or "", node.name, _is_numeric_use(node), _respell(node))
        for node in tree.find_all(exp.Column)
    ]


def _respell(node: exp.Column) -> str:
    """`node` respelled, each part quoted iff the source quoted it; `""` if the name is unquoted."""
    if not (isinstance(node.this, exp.Identifier) and node.this.quoted):
        return ""
    parts = []
    for part in (node.args.get("table"), node.this):
        if isinstance(part, exp.Identifier):
            text = part.name
            parts.append('"' + text.replace('"', '""') + '"' if part.quoted else text)
    return ".".join(parts)


def project_undeclared_references(model: Model, metrics: Sequence[ExtractedMetric]) -> Model:
    """Add a hidden column for every metric reference that resolves to no declared member.

    Only references qualified by, or defaulting to, a *known logical table* are projected. A
    reference to an unknown table stays unresolved and the translator refuses it, which is
    correct: there is no base table to project from.
    """
    metric_names = {m.name.casefold() for m in metrics}
    additions: dict[str, list[Column]] = defaultdict(list)
    diagnostics: list[Diagnostic] = []
    reported: set[tuple[str, str]] = set()

    for metric in metrics:
        # A derived metric references other metrics, not base columns, so projecting for it
        # would invent a column from a measure name.
        if metric.is_derived:
            continue

        table = model.table(metric.table) if metric.table else None
        if table is None:
            continue

        for qualifier, name, numeric, spelled in _references(metric.sql):
            target = model.table(qualifier) if qualifier else table
            if target is None:
                # Unknown qualifier: leave it for the translator to refuse.
                continue
            # A reference matching a *different* metric's name is meant to resolve as a measure,
            # not a column -- leave it alone. A reference matching the metric's *own* name (e.g.
            # metric NUM_BIGINT = SUM(NUM_BIGINT)) is not a self-reference; it is the common
            # convention of naming a metric after the column it aggregates, and that column still
            # needs to exist for the translator to resolve it.
            if name.casefold() in metric_names and name.casefold() != metric.name.casefold():
                continue
            if target.column(name) is not None:
                continue
            if any(c.name.casefold() == name.casefold() for c in additions[target.name]):
                continue

            additions[target.name].append(
                Column(
                    # Assumed upper-case, matching the convention every *declared* member's
                    # `object_name` already follows (confirmed by every `DESCRIBE SEMANTIC
                    # VIEW` fixture in this repo) -- not the literal case sqlglot parsed the
                    # metric's SQL text in, which is frequently lower-case and would otherwise
                    # make this column's own alias inconsistent with every other column's.
                    # A quoted reference already names the column exactly, so it keeps its case.
                    name=name if spelled else name.upper(),
                    data_type=ASSUMED_NUMERIC_SQL_TYPE if numeric else _ASSUMED_STRING_TYPE,
                    # Always qualified, even when the metric's own SQL referenced the column
                    # bare -- `projection_for` emits a *computed* column's expression unquoted
                    # (see `serialize.mquery`), which is what makes this case-insensitive
                    # against the real base table. A bare passthrough column is instead quoted
                    # verbatim; quoting an assumed upper-case name verbatim looks for a
                    # literally upper-case column, which is the same guess the type inference
                    # above already makes, and is safe for exactly the same reason -- a wrong
                    # guess can fail a refresh or give a wrong value (see the module docstring).
                    # Confirmed live against FULL_ORDER_CHAIN's
                    # `COUNT(lineitem_fact.l_orderkey)`.
                    expression=(
                        (spelled if qualifier else f"{target.name}.{spelled}")
                        if spelled
                        else f"{qualifier or target.name}.{name}"
                    ),
                    role=ColumnRole.FACT if numeric else ColumnRole.DIMENSION,
                    # Hidden and inert. Inert matters: this column exists only to be the
                    # argument of a measure, and a visible summable copy of it would let a
                    # report author double-count by dragging the column in beside the measure.
                    summarize_by=SummarizeBy.NONE,
                    is_hidden=True,
                    comment=(
                        "projected from the base table by pbipgen: referenced by a metric but "
                        "not declared as a dimension or fact in the semantic view"
                    ),
                )
            )

            if (target.name, name) not in reported:
                reported.add((target.name, name))
                diagnostics.append(
                    Diagnostic(
                        code=Code.UNDECLARED_COLUMN_PROJECTED,
                        severity=Severity.WARNING,
                        subject=f"{target.name}.{name}",
                        message=(
                            f"metric {metric.name} references this base table column, which "
                            "the semantic view does not declare as a dimension or fact; it is "
                            "projected as a hidden column with an assumed type of "
                            f"{ASSUMED_NUMERIC_SQL_TYPE if numeric else _ASSUMED_STRING_TYPE}"
                        ),
                        detail=" ".join(metric.sql.split()),
                        remedy=(
                            "declare the column in the semantic view to pin its type; a wrong "
                            "assumed type can fail a refresh or give a wrong or blank value"
                        ),
                    )
                )

    if not additions:
        return model

    return model.with_added_columns(additions).add_diagnostics(diagnostics)


__all__ = ["project_undeclared_references"]
