# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""OSSIE `Expression` objects -> one Snowflake-SQL (or DAX) string the translator can read.

Three jobs, in the order the reader runs them:

1. **Pick a dialect** (`resolve_expression`). The order is a ranking of how much verification the
   resulting formula will have had by the time it is emitted, and differs by version:

   | Rank | 0.2.0.dev0 | 0.3.0.dev0 |
   |---|---|---|
   | 1 | `SNOWFLAKE` | `SNOWFLAKE` |
   | 2 | `ANSI_SQL` | top-level `sql` (OSSIE_SQL_2026) |
   | 3 | `DATABRICKS` | an `OSSIE_SQL_2026` `dialects` entry |
   | 4 | `BIGQUERY` | `DATABRICKS`, then `BIGQUERY` |
   | 5 | `DAX` (metrics only) | `DAX` (metrics only) |

   `SNOWFLAKE` comes first because `translate/dax.py` parses with sqlglot `read="snowflake"`: it
   is the one dialect the translator is built for. The portable form comes next: OSSIE_SQL_2026
   is ANSI SQL:2003 Core plus `FILTER`, which the Snowflake grammar reads, and its numeric
   semantics are the ones DAX already has -- `/` is true division (DAX `/` and `DIVIDE`), and
   `ROUND` breaks ties away from zero (DAX `ROUND`). The spec makes top-level `sql` authoritative
   over an `OSSIE_SQL_2026` entry in `dialects`, so it ranks above it. `ANSI_SQL` is 0.2's name
   for the portable slot and is refused in a 0.3 document, where the spec replaced it.
   `DATABRICKS`/`BIGQUERY` are transpiled to Snowflake SQL by sqlglot first. `DAX` needs no
   translation, which also means the whitelist gating every translated formula never applies to
   it, so it is last and marked unverified downstream (`PBIGEN073`). A field cannot use DAX at all:
   a field's expression is evaluated by the warehouse, where DAX does not run.

2. **Refuse what OSSIE_SQL_2026 excludes** (`_check_portable`). `SELECT`, subqueries, CTEs, set
   operations and the reserved `METRIC(...)` are outside the expression language, so a portable
   expression that uses one is refused under `PBIGEN066` with the construct named, rather than
   handed to a translator that would fail on it with a less useful message. Window functions are
   *in* the language and are left to the translator.

3. **Resolve names** (`rewrite_dataset_metric`, `rewrite_model_metric`, `check_field_expression`).
   0.3 gives a metric expression's identifiers a meaning that depends on where the metric is
   declared (spec "Name Resolution"), and the IR has none of that structure, so every reference is
   resolved here and rewritten to the canonical name the translator will find:

   - a dataset-scoped metric's unqualified names are that dataset's fields; `source.column` is a
     source column, reused through the field that exposes it or materialised as a hidden column
     (`PBIGEN078`); `AGG(source.measure)` has no Power BI equivalent (`PBIGEN077`);
   - a model-scoped metric's names are `dataset.field`, and `AGG(dataset.metric)` becomes a bare
     reference to that metric's measure, which `passes/measures.py` resolves measure-first to
     `[Measure]` (and orders, and cycle-checks, like any other derived metric);
   - `AGG` anywhere else, with a `FILTER`, or around something that is not a dataset-scoped
     metric, is `PBIGEN076`.

   Unquoted identifiers match case-insensitively. A quoted identifier matches its name exactly or
   in the spec's normalized (upper-case) form; one that matches only after some other case change
   is refused as unresolved instead of being matched anyway.
"""

from __future__ import annotations

import itertools
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from pbipgen.adapters.ossie.versions import V02
from pbipgen.diagnostics import Code, Diagnostic, Severity

PORTABLE_DIALECT = "OSSIE_SQL_2026"
_TOP_LEVEL_SQL = "<sql>"

_V02_SQL_DIALECTS = ("SNOWFLAKE", "ANSI_SQL", "DATABRICKS", "BIGQUERY")
_V03_SQL_DIALECTS = ("SNOWFLAKE", _TOP_LEVEL_SQL, PORTABLE_DIALECT, "DATABRICKS", "BIGQUERY")

# Dialects read by transpiling to Snowflake SQL first, keyed to their sqlglot dialect name.
TRANSPILED_DIALECTS = {
    "DATABRICKS": "databricks",
    "BIGQUERY": "bigquery",
}

# Aggregates whose argument is numeric: a source column materialised from inside one is typed as a
# decimal rather than a string, so the aggregate still has a number to work on.
_NUMERIC_AGGREGATES: tuple[type[exp.Expr], ...] = (
    exp.Sum,
    exp.Avg,
    exp.Stddev,
    exp.StddevPop,
    exp.StddevSamp,
    exp.Variance,
    exp.VariancePop,
)


def accepted_dialects(version: str, *, allow_dax: bool) -> tuple[str, ...]:
    """The dialects `resolve_expression` reads for `version`, in preference order."""
    base = _V02_SQL_DIALECTS if version == V02 else _V03_SQL_DIALECTS
    return (*base, "DAX") if allow_dax else base


def _display(name: str) -> str:
    return "sql" if name == _TOP_LEVEL_SQL else name


def resolve_expression(
    expression: Any,
    *,
    subject: str,
    diagnostics: list[Diagnostic],
    version: str,
    allow_dax: bool = False,
) -> tuple[str, str]:
    """Pick one expression out of an `Expression`, or report why none exists.

    Returns `(expression, dialect)`, both `""` when nothing resolved. Top-level `sql` is reported
    as `OSSIE_SQL_2026`, the language it is written in. The dialect is returned rather than
    re-derived by the caller because what a caller may do with the text depends on it: a `DAX`
    expression bypasses the translator and therefore the whitelist, and `passes/measures.py` can
    only know that if it is told (`ExtractedMetric.is_dax`).

    Both empty outcomes are reported. An absent expression, or one with neither `sql` nor a
    non-empty `dialects` list, is `MISSING_EXPRESSION`; one that has expressions this translator
    cannot read is `UNSUPPORTED_EXPRESSION_DIALECT`. An object that is not emitted must always say
    so.
    """
    accepted = accepted_dialects(version, allow_dax=allow_dax)
    raw = expression if isinstance(expression, Mapping) else {}
    candidates: dict[str, str] = {}
    for entry in raw.get("dialects") or []:
        if isinstance(entry, Mapping):
            name = str(entry.get("dialect", "")).upper()
            # First entry per dialect wins, matching the order the author wrote them in.
            candidates.setdefault(name, str(entry.get("expression", "")))
    if version != V02 and isinstance(raw.get("sql"), str):
        candidates[_TOP_LEVEL_SQL] = str(raw["sql"])

    for name in accepted:
        text = candidates.get(name, "")
        if not text.strip():
            continue
        if name in TRANSPILED_DIALECTS:
            return transpile(text, name, subject=subject, diagnostics=diagnostics)
        if name in (_TOP_LEVEL_SQL, PORTABLE_DIALECT):
            if not _check_portable(text, subject=subject, diagnostics=diagnostics):
                return "", ""
            return text, PORTABLE_DIALECT
        return text, name

    readable = [_display(d) for d in accepted]
    available = sorted(_display(d) for d, text in candidates.items() if text.strip())
    if not available:
        diagnostics.append(
            Diagnostic(
                code=Code.MISSING_EXPRESSION,
                severity=Severity.ERROR,
                subject=subject,
                message=(
                    "has no expression to translate"
                    if not raw
                    else "has an expression with no sql and an empty dialects list"
                ),
                remedy=(
                    f"give {subject} an expression in one of {readable}, or remove the object "
                    "from the OSSIE model"
                ),
            )
        )
    elif version != V02 and available == ["ANSI_SQL"]:
        diagnostics.append(
            Diagnostic(
                code=Code.UNSUPPORTED_EXPRESSION_DIALECT,
                severity=Severity.ERROR,
                subject=subject,
                message=(
                    "only has an ANSI_SQL expression; OSSIE 0.3 replaced the ANSI_SQL dialect "
                    "with the portable OSSIE_SQL_2026 language, so ANSI_SQL is read only in 0.2 "
                    "documents"
                ),
                remedy=(
                    "move the expression to the Expression's top-level `sql:` (or a dialect "
                    "entry named OSSIE_SQL_2026)"
                ),
            )
        )
    else:
        diagnostics.append(
            Diagnostic(
                code=Code.UNSUPPORTED_EXPRESSION_DIALECT,
                severity=Severity.ERROR,
                subject=subject,
                message=f"only has expression(s) in {available}; only {readable} are read here",
                remedy=f"add one of {readable} to {subject}'s expression",
            )
        )
    return "", ""


def transpile(
    text: str, dialect: str, *, subject: str, diagnostics: list[Diagnostic]
) -> tuple[str, str]:
    """`text` in `dialect`, rewritten as Snowflake SQL; `("", "")` plus PBIGEN066 if unparseable.

    The rewrite is sqlglot's, and only the parse is trusted to it: whatever it produces still has to
    pass the translator's closed whitelist, so a construct sqlglot rewrites into something the
    translator does not know is refused there under its own code.

    One rewrite is ours: `TRY_DIVIDE(a, b)` (NULL on a zero divisor) becomes
    `a / NULLIF(b, 0)`, the same value in Snowflake and the guard the translator collapses into
    `DIVIDE`. Left to sqlglot it becomes an `IFF(b <> 0, a / b, NULL)` the translator refuses.
    """
    try:
        tree = sqlglot.parse_one(text, read=TRANSPILED_DIALECTS[dialect])
        sql = tree.transform(_try_divide_as_nullif).sql(dialect="snowflake")
    except SqlglotError as exc:
        diagnostics.append(
            Diagnostic(
                code=Code.UNSUPPORTED_EXPRESSION_DIALECT,
                severity=Severity.ERROR,
                subject=subject,
                message=f"{dialect} expression {text!r} could not be parsed: {_first_line(exc)}",
                remedy=f"fix the {dialect} expression, or add a SNOWFLAKE dialect to {subject}",
            )
        )
        return "", ""
    return sql, dialect


def _try_divide_as_nullif(node: exp.Expr) -> exp.Expr:
    if isinstance(node, exp.SafeDivide):
        guard = exp.Nullif(this=node.expression.copy(), expression=exp.Literal.number(0))
        return exp.Div(this=node.this.copy(), expression=guard)
    return node


def _first_line(exc: Exception) -> str:
    return str(exc).splitlines()[0] if str(exc) else type(exc).__name__


def _parse(text: str, *, subject: str, diagnostics: list[Diagnostic]) -> exp.Expr | None:
    try:
        return sqlglot.parse_one(text, read="snowflake")
    except SqlglotError as exc:
        diagnostics.append(
            Diagnostic(
                code=Code.UNSUPPORTED_EXPRESSION_DIALECT,
                severity=Severity.ERROR,
                subject=subject,
                message=f"expression {text!r} could not be parsed: {_first_line(exc)}",
                remedy=f"fix {subject}'s expression; OSSIE_SQL_2026 is ANSI SQL:2003 Core",
            )
        )
        return None


def _excluded_construct(tree: exp.Expr) -> str:
    """The name of the first construct OSSIE_SQL_2026 excludes, or `""`."""
    for node in tree.walk():
        if isinstance(node, exp.With):
            return "a common table expression (WITH)"
        if isinstance(node, (exp.Union, exp.Intersect, exp.Except)):
            return f"a set operation ({type(node).__name__.upper()})"
        if isinstance(node, exp.Subquery):
            return "a subquery"
        if isinstance(node, exp.Select):
            return "a SELECT"
        if isinstance(node, exp.Anonymous) and str(node.this).upper() == "METRIC":
            return "METRIC(...), which the spec reserves for metric definition"
    return ""


def _check_portable(text: str, *, subject: str, diagnostics: list[Diagnostic]) -> bool:
    tree = _parse(text, subject=subject, diagnostics=diagnostics)
    if tree is None:
        return False
    construct = _excluded_construct(tree)
    if not construct:
        return True
    diagnostics.append(
        Diagnostic(
            code=Code.UNSUPPORTED_EXPRESSION_DIALECT,
            severity=Severity.ERROR,
            subject=subject,
            message=(
                f"expression {text!r} uses {construct}, which is outside the OSSIE_SQL_2026 "
                "expression language"
            ),
            remedy=(
                "express it with field references and metrics; queries belong in a dataset's "
                "`source`, not in an expression"
            ),
        )
    )
    return False


# --- Name resolution -------------------------------------------------------------------------


@dataclass
class DatasetScope:
    """What a 0.3 dataset exposes to metric expressions, keyed by case-folded name."""

    name: str
    # casefold(field name) -> field name
    fields: dict[str, str] = field(default_factory=dict)
    # casefold(source column) -> the field whose expression is exactly that column
    fields_by_source: dict[str, str] = field(default_factory=dict)
    # casefold(declared metric name) -> the measure name it is emitted as
    metrics: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class MaterialisedColumn:
    """A `source.column` that no field exposes, added to its table as a hidden column."""

    name: str
    source_column: str
    data_type: str


def _lookup(ident: exp.Identifier, names: Mapping[str, str]) -> tuple[str | None, bool]:
    """`(canonical name, matched only by case-folding a quoted identifier)`."""
    text = str(ident.this)
    canonical = names.get(text.casefold())
    if canonical is None or not ident.quoted:
        return canonical, False
    if text in (canonical, canonical.upper()):
        return canonical, False
    return None, True


def _quoted_mismatch(text: str, subject: str) -> Diagnostic:
    return Diagnostic(
        code=Code.UNRESOLVED_REFERENCE,
        severity=Severity.ERROR,
        subject=subject,
        message=(
            f'quoted identifier "{text}" matches a declared name only case-insensitively; a '
            "quoted identifier matches exactly, so the reference does not resolve"
        ),
        remedy="drop the quotes, or quote the name exactly as it is declared",
    )


# sqlglot 30.2x+ parses `AGG(x)` as its own `Agg` node (one argument, in `this`); older releases
# leave it an anonymous function call.
_AGG_NODE: type[exp.Expr] | None = getattr(exp, "Agg", None)


def _is_agg(node: exp.Expr) -> bool:
    if _AGG_NODE is not None and isinstance(node, _AGG_NODE):
        return True
    return isinstance(node, exp.Anonymous) and str(node.this).upper() == "AGG"


def _agg_args(node: exp.Expr) -> list[exp.Expr]:
    """The arguments of an `AGG(...)` call, whichever node sqlglot parsed it as."""
    if isinstance(node, exp.Anonymous):
        return list(node.expressions)
    return [node.this] if isinstance(node.this, exp.Expr) else []


def _column_text(node: exp.Column) -> str:
    return node.sql(dialect="snowflake")


def check_field_expression(text: str, *, subject: str, diagnostics: list[Diagnostic]) -> bool:
    """False (plus PBIGEN076) when a field expression uses `AGG`, which only metrics may call."""
    try:
        tree = sqlglot.parse_one(text, read="snowflake")
    except SqlglotError:
        # Unparseable text is the translator's to refuse, with its own message.
        return True
    if not any(_is_agg(n) for n in tree.walk()):
        return True
    diagnostics.append(
        Diagnostic(
            code=Code.INVALID_AGG_REFERENCE,
            severity=Severity.ERROR,
            subject=subject,
            message=(
                "field expression calls AGG(...); AGG is only valid in a metric, so the field "
                "was not emitted"
            ),
            remedy="move the aggregation into a dataset-scoped metric",
        )
    )
    return False


def _invalid_agg(subject: str, message: str, remedy: str) -> Diagnostic:
    return Diagnostic(
        code=Code.INVALID_AGG_REFERENCE,
        severity=Severity.ERROR,
        subject=subject,
        message=message,
        remedy=remedy,
    )


def _materialised_type(node: exp.Column) -> str:
    parent = node.parent
    while parent is not None and not isinstance(parent, exp.AggFunc):
        parent = parent.parent
    return "NUMBER(38,8)" if isinstance(parent, _NUMERIC_AGGREGATES) else "VARCHAR"


def rewrite_dataset_metric(
    text: str,
    *,
    dataset: DatasetScope,
    taken_names: set[str],
    subject: str,
    diagnostics: list[Diagnostic],
) -> tuple[str, list[MaterialisedColumn]] | None:
    """A dataset-scoped metric's SQL with every reference rewritten to a field of `dataset`.

    `taken_names` is the case-folded set of column names already on the table, including columns
    materialised by earlier metrics; new materialised columns are added to it. Returns `None`
    (with an ERROR already reported) when the metric must not be emitted.
    """
    tree = _parse(text, subject=subject, diagnostics=diagnostics)
    if tree is None:
        return None
    errors: list[Diagnostic] = []
    materialised: list[MaterialisedColumn] = []
    source_is_field = "source" in dataset.fields

    for node in list(tree.walk()):
        if _is_agg(node):
            args = _agg_args(node)
            target = args[0] if args else None
            if (
                isinstance(target, exp.Column)
                and not source_is_field
                and str(target.table).casefold() == "source"
            ):
                errors.append(
                    Diagnostic(
                        code=Code.SOURCE_MEASURE_UNSUPPORTED,
                        severity=Severity.ERROR,
                        subject=subject,
                        message=(
                            f"evaluates the source measure {_column_text(target)} with AGG; the "
                            "generated Power BI source is a table or view query, which has no "
                            "measure relation to evaluate it against, so the metric was not "
                            "emitted"
                        ),
                        remedy=(
                            "restate the measure as an aggregate over source columns, or point "
                            "the dataset at the measure's underlying table"
                        ),
                    )
                )
            else:
                errors.append(
                    _invalid_agg(
                        subject,
                        f"calls {node.sql(dialect='snowflake')} in a dataset-scoped metric; only "
                        "AGG(source.measure) is valid here, so the metric was not emitted",
                        "reference this dataset's fields directly, or move the metric to the "
                        "model root to evaluate another dataset's metric with AGG",
                    )
                )

    if errors:
        diagnostics.extend(errors)
        return None

    replacements: dict[int, exp.Expr] = {}
    for column in tree.find_all(exp.Column):
        if not isinstance(column.this, exp.Identifier):
            continue
        qualifier = column.args.get("table")
        if column.args.get("db") is not None:
            errors.append(_unresolved(subject, column, "a three-part name is not a field"))
            continue
        is_source = (
            qualifier is not None
            and not source_is_field
            and str(qualifier.this).casefold() == "source"
        )
        is_own = (
            qualifier is not None
            and not is_source
            and _lookup(qualifier, {dataset.name.casefold(): dataset.name})[0] is not None
        )
        if qualifier is None or is_own:
            # Unqualified, or qualified with this dataset's own name: a field of this dataset.
            name, mismatch = _lookup(column.this, dataset.fields)
            if mismatch:
                errors.append(_quoted_mismatch(str(column.this.this), subject))
            elif name is None:
                metric, _ = _lookup(column.this, dataset.metrics)
                errors.append(
                    _invalid_agg(
                        subject,
                        f"references the metric {column.this.this} directly; metrics cannot "
                        "reference other metrics except model-scoped AGG(dataset.metric)",
                        "move the metric to the model root and reference it as "
                        f"AGG({dataset.name}.{column.this.this})",
                    )
                    if metric is not None
                    else _unresolved(
                        subject,
                        column,
                        f"is not a field of {dataset.name}; an unqualified name in a "
                        "dataset-scoped metric must be a declared field (write "
                        f"source.{column.this.this} for a source column)",
                    )
                )
            else:
                replacements[id(column)] = exp.column(exp.to_identifier(name))
            continue
        if not is_source:
            errors.append(
                _unresolved(
                    subject,
                    column,
                    f"is not a field of {dataset.name} or one of its source columns; a "
                    "dataset-scoped metric can only reference its own dataset",
                )
            )
            continue
        # Unquoted identifiers are upper-case in the warehouse (spec "Identifiers"); the
        # materialised column must name the source column the way Snowflake stores it.
        source_column = str(column.this.this)
        if not column.this.quoted:
            source_column = source_column.upper()
        reused = dataset.fields_by_source.get(source_column.casefold())
        if reused is not None:
            replacements[id(column)] = exp.column(exp.to_identifier(reused))
            continue
        existing = next(
            (m for m in materialised if m.source_column.casefold() == source_column.casefold()),
            None,
        )
        if existing is None:
            name = source_column
            suffix = 1
            while name.casefold() in taken_names:
                name = f"{source_column}_SOURCE{suffix if suffix > 1 else ''}"
                suffix += 1
            taken_names.add(name.casefold())
            existing = MaterialisedColumn(name, source_column, _materialised_type(column))
            materialised.append(existing)
        replacements[id(column)] = exp.column(exp.to_identifier(existing.name))

    if errors:
        diagnostics.extend(errors)
        return None
    for added in materialised:
        diagnostics.append(
            Diagnostic(
                code=Code.SOURCE_COLUMN_MATERIALISED,
                severity=Severity.INFO,
                subject=subject,
                message=(
                    f"references source.{added.source_column}, which no field of "
                    f"{dataset.name} exposes; it was added to the table as the hidden column "
                    f"{added.name!r} ({added.data_type})"
                ),
                remedy=(
                    f"declare a field for {added.source_column} on {dataset.name} to control "
                    "its name and type"
                ),
            )
        )
    return _apply(text, tree, replacements), materialised


def rewrite_model_metric(
    text: str,
    *,
    datasets: Mapping[str, DatasetScope],
    subject: str,
    diagnostics: list[Diagnostic],
) -> str | None:
    """A model-scoped metric's SQL with `dataset.field` canonicalised and `AGG(ds.metric)` replaced.

    `datasets` is keyed by case-folded dataset name. Returns `None` (with an ERROR already
    reported) when the metric must not be emitted.
    """
    tree = _parse(text, subject=subject, diagnostics=diagnostics)
    if tree is None:
        return None
    dataset_names = {key: scope.name for key, scope in datasets.items()}
    errors: list[Diagnostic] = []
    warnings: list[Diagnostic] = []
    replacements: dict[int, exp.Expr] = {}
    inside_agg: set[int] = set()

    for node in list(tree.walk()):
        if not _is_agg(node):
            continue
        for inner in node.find_all(exp.Column):
            inside_agg.add(id(inner))
        written = node.sql(dialect="snowflake")
        if isinstance(node.parent, exp.Filter) and node.arg_key == "this":
            errors.append(
                _invalid_agg(
                    subject,
                    f"applies a FILTER clause to {written}; AGG(dataset.metric) takes no FILTER",
                    "put the filter in the dataset-scoped metric's own expression",
                )
            )
            continue
        args = _agg_args(node)
        target = args[0] if len(args) == 1 else None
        if (
            not isinstance(target, exp.Column)
            or target.args.get("table") is None
            or target.args.get("db") is not None
        ):
            errors.append(
                _invalid_agg(
                    subject,
                    f"calls {written}; AGG takes exactly one argument written dataset.metric",
                    "write AGG(<dataset>.<metric>) naming a dataset-scoped metric",
                )
            )
            continue
        ds_key, mismatch = _lookup(target.args["table"], dataset_names)
        if mismatch:
            errors.append(_quoted_mismatch(str(target.table), subject))
            continue
        scope = datasets.get(ds_key.casefold()) if ds_key else None
        metric, mismatch = _lookup(target.this, scope.metrics) if scope else (None, False)
        if mismatch:
            errors.append(_quoted_mismatch(str(target.this.this), subject))
            continue
        if scope is None or metric is None:
            what = (
                "a field, not a dataset-scoped metric"
                if scope is not None and _lookup(target.this, scope.fields)[0] is not None
                else "not a dataset-scoped metric of a dataset in this model"
            )
            errors.append(
                _invalid_agg(
                    subject,
                    f"calls {written}, but {_column_text(target)} is {what}",
                    "AGG evaluates a metric declared in a dataset's `metrics`; aggregate a "
                    "field with SUM/COUNT/... instead",
                )
            )
            continue
        replacements[id(node)] = exp.column(exp.to_identifier(metric))

    for column in tree.find_all(exp.Column):
        if id(column) in inside_agg or not isinstance(column.this, exp.Identifier):
            continue
        qualifier = column.args.get("table")
        if qualifier is None:
            warnings.append(
                Diagnostic(
                    code=Code.UNRESOLVED_REFERENCE,
                    severity=Severity.WARNING,
                    subject=subject,
                    message=(
                        f"references {column.this.this} unqualified; a model-scoped metric must "
                        "qualify fields as dataset.field, so this was resolved by searching "
                        "every table"
                    ),
                    remedy=f"write <dataset>.{column.this.this}",
                )
            )
            continue
        if column.args.get("db") is not None:
            errors.append(_unresolved(subject, column, "a three-part name is not a field"))
            continue
        ds_name, mismatch = _lookup(qualifier, dataset_names)
        if mismatch:
            errors.append(_quoted_mismatch(str(qualifier.this), subject))
            continue
        scope = datasets.get(ds_name.casefold()) if ds_name else None
        if scope is None:
            errors.append(_unresolved(subject, column, "names a dataset not in this model"))
            continue
        name, mismatch = _lookup(column.this, scope.fields)
        if mismatch:
            errors.append(_quoted_mismatch(str(column.this.this), subject))
        elif name is not None:
            replacements[id(column)] = exp.column(
                exp.to_identifier(name), table=exp.to_identifier(scope.name)
            )
        elif _lookup(column.this, scope.metrics)[0] is not None:
            errors.append(
                _invalid_agg(
                    subject,
                    f"references the metric {_column_text(column)} without AGG",
                    f"write AGG({_column_text(column)})",
                )
            )
        else:
            errors.append(
                _unresolved(
                    subject,
                    column,
                    f"is not a field of {scope.name}; a model-scoped metric references fields, "
                    "not source columns",
                )
            )

    if errors:
        diagnostics.extend(errors)
        return None
    diagnostics.extend(warnings)
    return _apply(text, tree, replacements)


def _unresolved(subject: str, column: exp.Column, why: str) -> Diagnostic:
    return Diagnostic(
        code=Code.UNRESOLVED_REFERENCE,
        severity=Severity.ERROR,
        subject=subject,
        message=f"{_column_text(column)} {why}; the metric was not emitted",
        remedy="reference a field declared in the OSSIE model",
    )


def _span(node: exp.Expr, text: str) -> tuple[int, int] | None:
    """`node`'s `[start, end)` offsets in `text`, from the tokenizer positions sqlglot keeps.

    A column spans its identifiers; an `AGG(...)` call spans its name through the `)` after its
    last identifier. `None` when the positions are missing, so the caller can fall back.
    """
    identifiers = [i for i in node.find_all(exp.Identifier) if "start" in i.meta]
    if not identifiers:
        return None
    first = min(int(i.meta["start"]) for i in identifiers)
    last = max(int(i.meta["end"]) for i in identifiers) + 1
    if isinstance(node, exp.Column):
        return first, last
    if "start" not in node.meta:
        return None
    close = last
    while close < len(text) and text[close].isspace():
        close += 1
    if close >= len(text) or text[close] != ")":
        return None
    return int(node.meta["start"]), close + 1


def _apply(text: str, tree: exp.Expr, replacements: Mapping[int, exp.Expr]) -> str:
    """`text` with each replaced node's span swapped for its replacement.

    The author's text is edited in place rather than regenerated from `tree`, because sqlglot's
    Snowflake generator rewrites shorthands it parsed -- `DIV0(a, b)` comes back as an `IFF` the
    translator refuses, and `DATE_TRUNC(month, x)` as `DATE_TRUNC('MONTH', x)` -- so a
    regenerated expression would neither translate the same nor keep the goldens stable. Only
    when a position is missing is the tree regenerated instead.
    """
    if not replacements:
        return text
    edits: dict[tuple[int, int], str] = {}
    for node in tree.walk():
        replacement = replacements.get(id(node))
        if replacement is None:
            continue
        span = _span(node, text)
        if span is None:
            break
        # A parse that duplicates a subtree (DIV0 expands to two references to each argument)
        # yields the same span twice; one edit covers both.
        edits[span] = replacement.sql(dialect="snowflake")
    else:
        spans = sorted(edits)
        if all(a[1] <= b[0] for a, b in itertools.pairwise(spans)):
            out = text
            for lo, hi in reversed(spans):
                out = out[:lo] + edits[(lo, hi)] + out[hi:]
            return out

    def swap(node: exp.Expr) -> exp.Expr:
        replacement = replacements.get(id(node))
        return replacement.copy() if replacement is not None else node

    return tree.transform(swap, copy=False).sql(dialect="snowflake")


__all__ = [
    "PORTABLE_DIALECT",
    "TRANSPILED_DIALECTS",
    "DatasetScope",
    "MaterialisedColumn",
    "accepted_dialects",
    "check_field_expression",
    "resolve_expression",
    "rewrite_dataset_metric",
    "rewrite_model_metric",
    "transpile",
]
