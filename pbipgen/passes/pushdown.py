# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Evaluate a row-level expression DAX cannot express in the table's native SQL instead.

## Why this exists

A metric such as `SUM(MY_UDF(orders.a, orders.b))`, `COUNT_IF(orders.code RLIKE '^A[0-9]+')` or
`SUM(IFF(orders.price * orders.qty > 100, 1, 0))` is refused by the translator: DAX cannot call
a warehouse function, has no regular expressions, and the predicate grammar does not take
arithmetic operands. But every one of those is a *per-row* computation over one table's columns,
and every table this generator emits already reads its rows through a `SELECT` it writes
(`serialize/mquery.py`). Projecting the expression there, as a hidden column, makes Snowflake
evaluate exactly the SQL the semantic view would have evaluated, and leaves DAX an ordinary
aggregate over a column. That is why this is exact, not an approximation: aggregation is never
moved, only the row-level operand of it.

## How it is driven

By the translator's own refusal, not by a second classifier that could disagree with it.
`build_measures` calls `RowExpressionPushDown.retry` with the `TranslationError` it caught. The
error's `detail` is the rendered SQL of the node that failed, so the node is found again by
rendering every node of the metric's tree, the *target* to push is chosen from it (below), the
target is replaced with a reference to the new column, and the metric is retranslated. A metric
with several such nodes repeats this, a bounded number of times. Anything that does not fit --
a node under no aggregate, one reading another metric or another table, one whose type cannot
be known -- leaves the original refusal standing, unchanged.

## Choosing the target and its type

* **A condition.** When the failing node is (or sits inside) a comparison that is the condition
  of an `IFF`/`CASE WHEN`/`COUNT_IF`, the comparison is pushed as a `BOOLEAN` column and the
  condition becomes `col = TRUE`. That is exact under SQL's three-valued logic: a NULL condition
  selects nothing, and DAX's `BLANK() = TRUE()` is false. Under `AND`/`OR` that still holds --
  NULL and FALSE are interchangeable in a filter -- but not under `NOT`, where `NOT NULL` is NULL
  in SQL and `NOT FALSE()` is true in DAX, so a `NOT` on the way up is pushed together with the
  comparison.
* **A value.** Otherwise the node itself is pushed. Its type comes from how it is used on the
  way to its aggregate: arithmetic or `SUM`/`AVG`/a statistical aggregate makes it numeric;
  `MIN`/`MAX` take the metric's own declared type; `COUNT` counts a string function's result as
  text. Any other path refuses, because a wrongly typed column can load and then give wrong
  values (see `passes/projection.py`).

The pushed SQL is written in the native query's namespace: a reference to a computed column is
replaced by that column's own expression, and every column is qualified by the quoted logical
table name, which is the `FROM` alias (`serialize/mquery.py::table_alias`).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp

from pbipgen.diagnostics import Code, Diagnostic, Severity, TranslationError
from pbipgen.extraction import ExtractedMetric
from pbipgen.ir import Column, ColumnRole, Model, SummarizeBy, Table
from pbipgen.passes.directquery_pushdown import column_name_for
from pbipgen.passes.projection import ASSUMED_NUMERIC_SQL_TYPE
from pbipgen.translate.dax import parse_snowflake, render_snowflake

# The refusals a pushed-down column can answer. Everything else (a subquery, an unresolved
# name, a window) is not a row-level operand the native query could compute.
PUSHABLE_CODES = frozenset(
    {Code.UNSUPPORTED_FUNCTION, Code.UNSUPPORTED_EXPRESSION, Code.UNSUPPORTED_PREDICATE_PATTERN}
)

# One push per distinct failing node; a metric needing more than this is not worth the churn.
_MAX_PUSHES = 8

_BOOLEAN_SQL_TYPE = "BOOLEAN"
_STRING_SQL_TYPE = "VARCHAR"

_ARITHMETIC = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Neg, exp.Mod)
_NUMERIC_AGGREGATES = (
    exp.Sum,
    exp.Avg,
    exp.Median,
    exp.Stddev,
    exp.StddevPop,
    exp.StddevSamp,
    exp.Variance,
    exp.VariancePop,
)
_STRING_FUNCTIONS = (
    exp.Upper,
    exp.Lower,
    exp.Concat,
    exp.DPipe,
    exp.Substring,
    exp.Trim,
    exp.RegexpReplace,
    exp.RegexpExtract,
    exp.Initcap,
)
_BOOLEAN_NODES = (exp.Predicate, exp.Connector, exp.Not)
_NOT_ROW_LEVEL = (exp.AggFunc, exp.Window, exp.Subquery, exp.Select, exp.Star)


@dataclass(frozen=True)
class _Push:
    target: exp.Expr
    sql_type: str
    is_condition: bool


@dataclass
class RowExpressionPushDown:
    """Per-`build_measures` state: the columns pushed so far, by table, and their diagnostics.

    Columns are only recorded once the retranslation they were made for succeeds, so a metric
    that is refused in the end leaves nothing behind.
    """

    metric_names: frozenset[str]
    additions: dict[str, list[Column]] = field(default_factory=dict)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    _by_expression: dict[str, dict[str, str]] = field(default_factory=dict)

    def retry(
        self,
        metric: ExtractedMetric,
        table: Table,
        error: TranslationError,
        translate: Callable[[str, Sequence[str]], str],
    ) -> str | None:
        """The metric's DAX with its untranslatable row expressions pushed down, or `None`.

        `translate(sql, extra_columns)` translates `sql` against the home table with
        `extra_columns` added to it; it raises `TranslationError` like `translate/dax.py`.
        """
        cache = self._cache(table)
        pending: dict[str, Column] = {}
        sql = metric.sql
        for _ in range(_MAX_PUSHES):
            if error.diagnostic.code not in PUSHABLE_CODES or not error.diagnostic.detail:
                return None
            rewritten = self._rewrite(sql, error.diagnostic.detail, metric, table, cache, pending)
            if rewritten is None:
                return None
            sql = rewritten
            try:
                dax = translate(sql, list(pending))
            except TranslationError as next_error:
                error = next_error
                continue
            self._commit(metric, table, cache, pending)
            return dax
        return None

    def apply(self, model: Model) -> Model:
        """`model` with every committed column added to its table."""
        if not self.additions:
            return model
        return model.with_added_columns(self.additions)

    def _cache(self, table: Table) -> dict[str, str]:
        cache = self._by_expression.get(table.name)
        if cache is None:
            cache = {c.expression: c.name for c in table.columns if c.is_computed}
            self._by_expression[table.name] = cache
        return cache

    def _commit(
        self,
        metric: ExtractedMetric,
        table: Table,
        cache: dict[str, str],
        pending: Mapping[str, Column],
    ) -> None:
        existing = set(cache.values())
        for column in pending.values():
            if column.name not in existing:
                # A column an earlier metric already pushed is reported again, not re-added.
                cache[column.expression] = column.name
                self.additions.setdefault(table.name, []).append(column)
            self.diagnostics.append(
                Diagnostic(
                    code=Code.ROW_EXPRESSION_PUSHED_DOWN,
                    severity=Severity.INFO,
                    subject=f"{table.name}.{metric.name}",
                    message=(
                        f"metric {metric.name} uses a row-level expression DAX cannot express; "
                        f"Snowflake evaluates it in table {table.name!r}'s native query as "
                        f"hidden column {column.name}, and the measure aggregates that column"
                    ),
                    detail=f"{column.expression} AS {column.name}",
                )
            )

    def _rewrite(
        self,
        sql: str,
        failing: str,
        metric: ExtractedMetric,
        table: Table,
        cache: Mapping[str, str],
        pending: dict[str, Column],
    ) -> str | None:
        try:
            tree = parse_snowflake(sql)
        except Exception:
            return None
        matches = [node for node in tree.walk() if render_snowflake(node) == failing]
        if not matches:
            return None
        pushes: list[_Push] = []
        for node in matches:
            planned = self._plan(node, metric)
            if planned is None:
                return None
            pushes.append(planned)
        known = self._known_columns(table, pending)
        for push in pushes:
            if push.target is tree:
                return None
            if push.target.root() is not tree:
                # Already replaced as part of an earlier match's (larger) target.
                continue
            native = self._native_sql(push.target, table, known)
            if native is None:
                return None
            name = cache.get(native) or column_name_for(native)
            pending.setdefault(name, _pushed_column(name, native, push.sql_type))
            reference = exp.column(name, table=table.name, quoted=True)
            push.target.replace(
                exp.EQ(this=reference, expression=exp.true()) if push.is_condition else reference
            )
        return render_snowflake(tree)

    def _plan(self, node: exp.Expr, metric: ExtractedMetric) -> _Push | None:
        condition = _condition_target(node)
        if condition is not None:
            return _Push(condition, _BOOLEAN_SQL_TYPE, is_condition=True)
        sql_type = _value_type(node, metric.data_type)
        if sql_type is None:
            return None
        return _Push(node, sql_type, is_condition=False)

    def _known_columns(self, table: Table, pending: Mapping[str, Column]) -> dict[str, Column]:
        known = {c.name.casefold(): c for c in table.columns}
        for column in self.additions.get(table.name, ()):
            known[column.name.casefold()] = column
        for column in pending.values():
            known[column.name.casefold()] = column
        return known

    def _native_sql(
        self, target: exp.Expr, table: Table, known: Mapping[str, Column]
    ) -> str | None:
        """`target` as SQL the table's native query can evaluate, or `None` if it cannot."""
        if isinstance(target, _NOT_ROW_LEVEL) or any(
            True for _ in target.find_all(*_NOT_ROW_LEVEL)
        ):
            return None
        copy = target.copy()
        home = table.name.casefold()
        substitutions: list[tuple[exp.Column, exp.Expr]] = []
        for column in copy.find_all(exp.Column):
            if column.table and column.table.casefold() != home:
                return None
            if not column.table and column.name.casefold() in self.metric_names:
                return None
            resolved = known.get(column.name.casefold())
            if resolved is None:
                return None
            if resolved.is_computed:
                try:
                    expression = sqlglot.parse_one(resolved.expression, read="snowflake")
                except Exception:
                    return None
                substitutions.append((column, exp.Paren(this=expression)))
            else:
                # The native query selects a bare column by its quoted IR name; match it exactly
                # rather than leave an unquoted name for Snowflake to upper-case.
                column.set("this", exp.to_identifier(resolved.name, quoted=True))
        for column, expression in substitutions:
            if column is copy:
                copy = expression
            else:
                column.replace(expression)
        for column in list(copy.find_all(exp.Column)):
            column.set("table", exp.to_identifier(table.name, quoted=True))
        return render_snowflake(copy)


def _pushed_column(name: str, expression: str, sql_type: str) -> Column:
    return Column(
        name=name,
        data_type=sql_type,
        expression=expression,
        role=ColumnRole.FACT if sql_type == ASSUMED_NUMERIC_SQL_TYPE else ColumnRole.DIMENSION,
        summarize_by=SummarizeBy.NONE,
        is_hidden=True,
        comment=(
            "computed by pbipgen: a metric's row-level expression that DAX cannot express, "
            "evaluated by Snowflake in the native query (PBIGEN050)"
        ),
    )


def _under_aggregate(node: exp.Expr) -> bool:
    parent = node.parent
    while parent is not None:
        if isinstance(parent, exp.Window):
            return False
        if isinstance(parent, exp.AggFunc):
            return True
        parent = parent.parent
    return False


def _condition_target(node: exp.Expr) -> exp.Expr | None:
    """The comparison (or `NOT` over it) to push as a boolean, if `node` is in a condition."""
    current = node
    while not isinstance(current, _BOOLEAN_NODES):
        parent = current.parent
        if parent is None or isinstance(parent, (exp.AggFunc, exp.Window, exp.Case)):
            break
        if isinstance(parent, exp.If):
            if current.arg_key == "this":
                # A non-comparison used as a condition, e.g. `IFF(MY_BOOL_UDF(x), ...)`.
                return current if _under_aggregate(parent) else None
            break
        current = parent
    else:
        top: exp.Expr = current
        outermost_not: exp.Expr | None = current if isinstance(current, exp.Not) else None
        while isinstance(top.parent, (exp.Not, exp.Paren, exp.Connector)):
            top = top.parent
            if isinstance(top, exp.Not):
                outermost_not = top
        parent = top.parent
        if isinstance(parent, exp.If) and top.arg_key == "this" and _under_aggregate(parent):
            return outermost_not or current
        if isinstance(parent, exp.CountIf) and top.arg_key == "this":
            return outermost_not or current
        return None
    if isinstance(current.parent, exp.CountIf) and current.arg_key == "this":
        return current
    return None


def _value_type(node: exp.Expr, declared_type: str) -> str | None:
    """The SQL type a pushed value column takes, from its path to the aggregate, or `None`."""
    numeric = False
    current = node
    parent = current.parent
    while parent is not None:
        if isinstance(parent, exp.Window):
            return None
        if isinstance(parent, exp.AggFunc):
            break
        if isinstance(parent, _ARITHMETIC):
            numeric = True
        elif isinstance(parent, exp.If):
            if current.arg_key not in ("true", "false"):
                return None
        elif not isinstance(parent, (exp.Paren, exp.Case, exp.Coalesce, exp.Distinct)):
            return None
        current = parent
        parent = current.parent
    if parent is None:
        return None
    if isinstance(parent, _NUMERIC_AGGREGATES):
        return ASSUMED_NUMERIC_SQL_TYPE
    if isinstance(parent, (exp.Min, exp.Max)):
        return ASSUMED_NUMERIC_SQL_TYPE if numeric else declared_type or None
    if isinstance(parent, exp.Count):
        if numeric:
            return ASSUMED_NUMERIC_SQL_TYPE
        if isinstance(node, _STRING_FUNCTIONS):
            return _STRING_SQL_TYPE
    return None


__all__ = ["PUSHABLE_CODES", "RowExpressionPushDown"]
