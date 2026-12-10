# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Metrics -> DAX measures: home-table inference, dependency ordering, cycle detection.

Three problems the semantic view leaves open:

1. **A DERIVED_METRIC has no TABLE property.** Verified live: its property set is a plain
   METRIC's minus `TABLE`. Power BI requires every measure to live on some table, so the home
   table is inferred from what the metric references.

2. **Derived metrics form a DAG.** One may reference another, so home-table inference has to
   run in dependency order -- and a cycle has to be caught, because DAX would accept the
   circular reference and Power BI would fail to load with a message naming neither measure.

3. **A refused metric must not become a measure.** Translation failure produces a diagnostic
   and the metric is dropped; the model never holds a measure without valid DAX. Every other
   metric in the view still translates, which is why this collects errors instead of raising
   on the first one.

4. **One kind of metric arrives already in DAX.** An OSSIE `Metric` may supply its expression in
   the `DAX` dialect (`adapters/ossie/reader.py`'s preference table), and `ExtractedMetric.is_dax`
   says so. Such a metric skips the translator *and* `lint_dax` entirely -- the whitelist exists to
   check this generator's own output against the 14 functions it emits, so applying it to
   hand-written DAX would reject virtually every correct formula -- and is emitted verbatim with
   `PBIGEN073` recording that nothing verified it. Home-table inference cannot be shared either:
   `_infer_home_table` reads SQL through sqlglot, so DAX gets `_infer_dax_home_table` instead, and
   that one refuses rather than guesses.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace

from sqlglot import exp

from pbipgen.diagnostics import Code, Diagnostic, Severity, TranslationError
from pbipgen.extraction import ExtractedMetric
from pbipgen.ir import Measure, Model, StorageMode, Table
from pbipgen.passes.pushdown import RowExpressionPushDown
from pbipgen.passes.references import QUALIFIED_REFERENCE
from pbipgen.translate.dax import (
    TranslationContext,
    approximate_aggregates,
    extract_references,
    lint_dax,
    mask_literals,
    null_comparisons,
    parse_snowflake,
    translate,
)
from pbipgen.translate.typemap import snowflake_to_pbi_type

_FORMAT_DIRECTIVE = re.compile(r"\[pbipgen:format=([^\]]+)\]", re.IGNORECASE)


def split_format_directive(comment: str) -> tuple[str, str]:
    """`(format, description)` from a COMMENT: the first `[pbipgen:format=...]`, and the
    comment with every directive removed, so the description a report author sees is clean."""
    found = _FORMAT_DIRECTIVE.search(comment)
    if found is None:
        return "", comment
    return found.group(1).strip(), " ".join(_FORMAT_DIRECTIVE.sub(" ", comment).split())


def _dependency_names(metric: ExtractedMetric, metric_names: set[str]) -> set[str]:
    """Which other metrics this metric references, casefolded.

    A pass-through DAX metric has no dependencies *for this purpose*: the ordering exists so that
    `_infer_home_table` sees a referenced metric's home already resolved, and DAX home inference
    (`_infer_dax_home_table`) does not consult `home_by_metric` at all. Feeding DAX to
    `extract_references` -- sqlglot with `read="snowflake"` -- would at best return nothing and at
    worst invent an edge from a fragment that happens to parse, and a spurious edge here means a
    spurious `PBIGEN010` cycle that drops correct measures.
    """
    if metric.is_dax:
        return set()
    out: set[str] = set()
    for qualifier, name in extract_references(metric.sql):
        if qualifier and metric.fields_qualified:
            continue
        folded = name.casefold()
        if folded in metric_names and folded != metric.name.casefold():
            out.add(folded)
    return out


def _private_inputs(metrics: Sequence[ExtractedMetric]) -> set[str]:
    """Casefolded names of the private metrics a public metric depends on, transitively."""
    by_name = {m.name.casefold(): m for m in metrics}
    names = set(by_name)
    needed: set[str] = set()
    pending = [name for name, m in by_name.items() if not m.is_private]
    seen = set(pending)
    while pending:
        for dep in _dependency_names(by_name[pending.pop()], names):
            if dep not in seen:
                seen.add(dep)
                pending.append(dep)
                if by_name[dep].is_private:
                    needed.add(dep)
    return needed


def _topological_order(
    metrics: Sequence[ExtractedMetric],
) -> tuple[list[ExtractedMetric], list[list[str]]]:
    """Order metrics so dependencies come first. Returns (ordered, cycles).

    Kahn's algorithm with deterministic tie-breaking: ready nodes are taken in the order the
    semantic view declared them, so output ordering does not depend on dict iteration and
    golden files stay stable across processes.
    """
    by_name = {m.name.casefold(): m for m in metrics}
    names = set(by_name)
    deps: dict[str, set[str]] = {
        name: _dependency_names(metric, names) for name, metric in by_name.items()
    }
    dependents: dict[str, set[str]] = defaultdict(set)
    for name, dependencies in deps.items():
        for dep in dependencies:
            dependents[dep].add(name)

    declared_order = [m.name.casefold() for m in metrics]
    remaining = dict(deps)
    ordered: list[ExtractedMetric] = []

    while True:
        ready = [n for n in declared_order if n in remaining and not remaining[n]]
        if not ready:
            break
        for name in ready:
            ordered.append(by_name[name])
            del remaining[name]
            for dependent in dependents.get(name, set()):
                if dependent in remaining:
                    remaining[dependent].discard(name)

    cycles: list[list[str]] = []
    if remaining:
        # Everything left is in, or downstream of, a cycle. Report the members rather than
        # attempting to enumerate each distinct cycle: the user has to look at all of them.
        cycles.append(sorted(by_name[n].name for n in remaining))
    return ordered, cycles


def _infer_home_table(
    metric: ExtractedMetric,
    home_by_metric: dict[str, str],
    table_names: set[str],
    default_table: str,
) -> tuple[str, Diagnostic | None]:
    """Work out which table a derived metric belongs on.

    Preference order: an explicit table qualifier on a reference, then the home table of the
    metrics it references, then the model's single table if there is only one.
    """
    qualifier_hits: list[str] = []
    referenced_homes: list[str] = []

    for qualifier, name in extract_references(metric.sql):
        if qualifier and qualifier.casefold() in table_names:
            qualifier_hits.append(qualifier.casefold())
        home = (
            None if qualifier and metric.fields_qualified else home_by_metric.get(name.casefold())
        )
        if home:
            referenced_homes.append(home.casefold())

    for candidates in (referenced_homes, qualifier_hits):
        distinct = sorted(set(candidates))
        if len(distinct) == 1:
            return distinct[0], None
        if len(distinct) > 1:
            # Put it on the first by declaration order but say so: a measure on the wrong table
            # still evaluates correctly in DAX, but it lands in the wrong folder in the field
            # list, which users read as the tool having misunderstood the model.
            return distinct[0], Diagnostic(
                code=Code.AMBIGUOUS_HOME_TABLE,
                severity=Severity.WARNING,
                subject=metric.name,
                message=(
                    f"derived metric references metrics on more than one table "
                    f"({', '.join(distinct)}); it was placed on {distinct[0]}"
                ),
                detail=" ".join(metric.sql.split()),
                remedy="move the measure in Power BI if it belongs elsewhere in the field list",
            )

    if default_table:
        return default_table, None
    return "", Diagnostic(
        code=Code.AMBIGUOUS_HOME_TABLE,
        severity=Severity.ERROR,
        subject=metric.name,
        message=(
            "could not determine which table this derived metric belongs on: it references no "
            "metric or column that resolves to a table in this view"
        ),
        detail=" ".join(metric.sql.split()),
    )


def _infer_dax_home_table(
    metric: ExtractedMetric, table_names: set[str], default_table: str
) -> tuple[str, Diagnostic | None]:
    """Which table a pass-through DAX metric belongs on: singleton, or refuse.

    Deliberately stricter than `_infer_home_table`, which warns and picks the first candidate. That
    is defensible for SQL, where the expression was parsed, resolved and re-emitted, so a wrong home
    is a cosmetic misplacement in the field list. Here nothing parsed the text: the table names come
    out of a regex over characters this generator never validated, so "more than one candidate"
    means the input is genuinely ambiguous and picking one would be a guess presented as a fact.
    ossie's `_column_index` makes the same singleton-or-fail call for the same reason.

    `[Bare]` references are ignored on purpose. A bare name is a measure anywhere in the model or a
    column of the home table -- so it presupposes the answer, and cannot help find it.
    """
    scanned = mask_literals(metric.sql, mask_table_names=False)
    found = sorted(
        {
            match.group(1).replace("''", "'").casefold()
            for match in QUALIFIED_REFERENCE.finditer(scanned)
        }
        & table_names
    )
    if len(found) == 1:
        return found[0], None
    if not found and default_table:
        # One table in the whole model, so there is no ambiguity left to resolve.
        return default_table, None

    reason = (
        f"names columns on more than one table ({', '.join(found)})"
        if found
        else "names no column that resolves to a table in this model"
    )
    return "", Diagnostic(
        code=Code.AMBIGUOUS_HOME_TABLE,
        severity=Severity.ERROR,
        subject=metric.name,
        message=(
            f"pass-through DAX metric {reason}, so the table it belongs on cannot be determined; "
            "it was dropped rather than placed on a guess"
        ),
        detail=" ".join(metric.sql.split()),
        remedy=(
            "qualify the measure's column references with a single table, e.g. 'Sales'[Amount]"
        ),
    )


def build_measures(
    model: Model, metrics: Sequence[ExtractedMetric], *, allow_approximate: bool = False
) -> Model:
    """Translate metrics to DAX measures and attach them to their home tables.

    `allow_approximate` emits an approximate aggregate as its exact DAX counterpart, with a
    `PBIGEN026` WARNING per measure, instead of refusing it with `PBIGEN025`.

    Private metrics are excluded from the model surface but remain resolvable, so a derived
    metric may reference one -- which is exactly why `ACCESS_MODIFIER=PRIVATE` members are
    extracted rather than dropped. A private metric that some public metric depends on, directly
    or through other private metrics, is emitted as a *hidden* measure: the dependent's DAX names
    it as `[NAME]`, and a measure that is not in the model would leave that reference dangling
    (`PBIGEN015`). One nothing depends on is not emitted at all.
    """
    table_names = {t.name.casefold() for t in model.tables}
    tables_for_context = {t.name: [c.name for c in t.columns] for t in model.tables}
    all_metric_names = [m.name for m in metrics]
    default_table = model.tables[0].name if len(model.tables) == 1 else ""

    blank_safe = frozenset(
        m.name.casefold() for m in metrics if not m.is_dax and _is_blank_safe(m.sql)
    )
    pusher = RowExpressionPushDown(frozenset(name.casefold() for name in all_metric_names))

    ordered, cycles = _topological_order(metrics)
    needed_private = _private_inputs(metrics)
    diagnostics: list[Diagnostic] = []

    for cycle in cycles:
        diagnostics.append(
            Diagnostic(
                code=Code.METRIC_CYCLE,
                severity=Severity.ERROR,
                subject=", ".join(cycle),
                message=(
                    "these metrics form a circular reference and were all dropped. DAX would "
                    "accept the circular formula and Power BI would then fail to load the "
                    "model with an error naming neither measure"
                ),
                remedy="break the cycle in the semantic view definition",
            )
        )

    home_by_metric: dict[str, str] = {}
    measures_by_table: dict[str, list[Measure]] = defaultdict(list)

    for metric in ordered:
        if metric.is_private and metric.name.casefold() not in needed_private:
            # Still needs a home recorded so a dependent derived metric can infer from it.
            home = metric.table or default_table
            if home:
                home_by_metric[metric.name.casefold()] = home
            continue

        if metric.table:
            # An explicit table wins even for a metric flagged `is_derived` -- e.g.
            # `passes/directquery_pushdown.py` fills this in for an OSSIE metric (every one of
            # which is extracted `is_derived=True`, having no `TABLE` property of its own) once
            # it has already resolved and consumed the table-qualified columns that inference
            # below would otherwise have used.
            home = metric.table
        elif metric.is_dax:
            # Before the `is_derived` branch, not inside it: every OSSIE metric is extracted
            # `is_derived=True`, so this would otherwise reach `_infer_home_table` and be inferred
            # from a sqlglot parse of text that is not SQL.
            home, problem = _infer_dax_home_table(metric, table_names, default_table)
            if problem is not None:
                diagnostics.append(problem)
            if not home:
                continue
        elif metric.is_derived:
            home, problem = _infer_home_table(metric, home_by_metric, table_names, default_table)
            if problem is not None:
                diagnostics.append(problem)
            if not home:
                continue
        else:
            diagnostics.append(
                Diagnostic(
                    code=Code.AMBIGUOUS_HOME_TABLE,
                    severity=Severity.ERROR,
                    subject=metric.name,
                    message="metric has no TABLE property and no table could be inferred",
                )
            )
            continue

        table = model.table(home)
        if table is None:
            diagnostics.append(
                Diagnostic(
                    code=Code.UNRESOLVED_REFERENCE,
                    severity=Severity.ERROR,
                    subject=metric.name,
                    message=(
                        f"metric is assigned to logical table {home!r}, which is not defined "
                        "in this view"
                    ),
                )
            )
            continue

        if metric.is_dax:
            # Verbatim, and neither translated nor linted -- see the module docstring's point 4.
            # `lint_dax` checks output against `EMITTED_DAX_FUNCTIONS`, the 14 names this
            # generator's own translator emits; a hand-written formula using anything else is
            # correct DAX that the whitelist would refuse, so linting here would turn a supported
            # input into a dropped measure. What replaces the check is saying so.
            dax = metric.sql
            banned = [
                problem
                for problem in lint_dax(dax)
                if not problem.startswith(("unknown DAX function", "CALCULATE without"))
            ]
            if banned:
                diagnostics.append(
                    Diagnostic(
                        code=Code.DAX_EXPRESSION_PASSED_THROUGH,
                        severity=Severity.ERROR,
                        subject=f"{table.name}.{metric.name}",
                        message=f"supplied DAX failed validation: {'; '.join(banned)}",
                        detail=" ".join(dax.split()),
                    )
                )
                continue
            diagnostics.append(
                Diagnostic(
                    code=Code.DAX_EXPRESSION_PASSED_THROUGH,
                    severity=Severity.WARNING,
                    subject=f"{table.name}.{metric.name}",
                    message=(
                        "expression was supplied in the DAX dialect and is emitted verbatim: no "
                        "translation ran, so the function whitelist that gates every translated "
                        "formula never applied to it"
                    ),
                    detail=" ".join(dax.split()),
                    remedy=(
                        "supply a SNOWFLAKE or ANSI_SQL expression instead to have the formula "
                        "translated and validated, or verify this measure in Power BI yourself"
                    ),
                )
            )
        else:
            # Exclude the metric's own name from the measures map used to translate it: a metric can
            # never meaningfully reference itself (derived-metric cycles are already forbidden by
            # `_topological_order`, and a non-derived metric's SQL runs against base columns, never
            # measures), but naming a metric after the column it aggregates (e.g. NUM_BIGINT =
            # SUM(NUM_BIGINT)) is a common convention -- without this exclusion, column resolution
            # never gets a chance to run: the metric's own name shadows the column in the measures
            # map and `resolve_measure` matches first, which then fails as a measure reference
            # inside an aggregate.
            own_name_cf = metric.name.casefold()
            metric_names_for_context = [m for m in all_metric_names if m.casefold() != own_name_cf]
            finer = finer_measures(model, table.name, home_by_metric)
            ctx = TranslationContext.build(
                tables_for_context,
                metric_names_for_context,
                home_table=table.name,
                is_derived=metric.is_derived,
                fields_qualified=metric.fields_qualified,
                allow_approximate=allow_approximate,
                related_tables=related_tables(model, table.name),
                finer_measures=finer,
                blank_safe_measures=blank_safe & finer,
            )

            try:
                dax = translate(metric.sql, ctx, subject=metric.name, name=metric.name)
            except TranslationError as error:
                # A row-level operand DAX cannot express may still be evaluated by Snowflake in
                # the table's native query (`passes/pushdown.py`); only if that fails too is the
                # translator's own refusal reported.
                pushed = pusher.retry(
                    metric,
                    table,
                    error,
                    _translate_with_columns(
                        metric,
                        tables_for_context,
                        metric_names_for_context,
                        home_table=table.name,
                        allow_approximate=allow_approximate,
                        related=related_tables(model, table.name),
                        finer=finer,
                        blank_safe=blank_safe & finer,
                    ),
                )
                if pushed is None:
                    # Collected, not raised: one untranslatable metric must not lose the other 89.
                    diagnostics.append(error.diagnostic)
                    continue
                dax = pushed
                known = tables_for_context[table.name]
                known.extend(
                    c.name for c in pusher.additions.get(table.name, ()) if c.name not in known
                )

            problems = lint_dax(dax)
            if problems:
                # A structurally invalid measure loads as a corrupt model with no error text, so
                # refuse it here where the cause is still known.
                diagnostics.append(
                    Diagnostic(
                        code=Code.UNSUPPORTED_EXPRESSION,
                        severity=Severity.ERROR,
                        subject=metric.name,
                        message=f"generated DAX failed validation: {'; '.join(problems)}",
                        detail=dax,
                    )
                )
                continue

            approximate = approximate_aggregates(metric.sql) if allow_approximate else []
            if approximate:
                diagnostics.append(
                    Diagnostic(
                        code=Code.APPROXIMATE_AGGREGATE_EMITTED_EXACT,
                        severity=Severity.WARNING,
                        subject=metric.name,
                        message=(
                            f"{', '.join(approximate)} emitted as the closest DAX form; values can "
                            "differ from Snowflake's (estimate, or the visual's other filters kept)"
                        ),
                        detail=dax,
                        remedy="use the exact function in the semantic view for matching values",
                    )
                )

            always_false = null_comparisons(metric.sql)
            if always_false:
                diagnostics.append(
                    Diagnostic(
                        code=Code.UNSUPPORTED_PREDICATE_PATTERN,
                        severity=Severity.WARNING,
                        subject=metric.name,
                        message=(
                            "a comparison with NULL is never true in SQL, so the filter keeps "
                            "no rows; it was emitted as a never-true test"
                        ),
                        detail="; ".join(always_false),
                        remedy="write IS NULL / IS NOT NULL if that was the intent",
                    )
                )

            if "ISINSCOPE(" in mask_literals(dax):
                diagnostics.append(
                    Diagnostic(
                        code=Code.WINDOW_REQUIRES_DIMS_IN_SCOPE,
                        severity=Severity.INFO,
                        subject=metric.name,
                        message=(
                            "window metric returns BLANK unless every PARTITION BY EXCLUDING "
                            "dimension is on the visual, where Snowflake rejects such a query"
                        ),
                        remedy="put the window's dimensions on the visual's rows or axis",
                    )
                )

        if metric.non_additive or metric.non_additive_aligned:
            # Before USING, so the snapshot is chosen over the same join the value is read over.
            narrowed, nab_diagnostics = _apply_non_additive(metric, dax, model, table)
            diagnostics.extend(nab_diagnostics)
            if narrowed is None:
                continue
            dax = narrowed

        if metric.using_relationships:
            wrapped, using_diagnostics = _apply_using(metric, dax, model)
            diagnostics.extend(using_diagnostics)
            if wrapped is None:
                continue
            dax = wrapped

        home_by_metric[metric.name.casefold()] = table.name
        directive, description = split_format_directive(metric.comment)
        measures_by_table[table.name].append(
            Measure(
                name=metric.name,
                dax=dax,
                home_table=table.name,
                format_string=metric.format_string or directive,
                display_folder=metric.display_folder,
                description=description,
                # Empty for a pass-through measure: `source_sql` records the SQL the DAX was
                # translated from, and for this one the source *is* the DAX already in `dax`.
                # Copying it across would assert a translation that never happened.
                source_sql="" if metric.is_dax else " ".join(metric.sql.split()),
                synonyms=metric.synonyms,
                is_pass_through=metric.is_dax,
                data_type=metric.data_type,
                access_modifier=metric.access_modifier,
            )
        )

    # A measure colliding with a column name would make the IR refuse to construct, and Power BI
    # resolves both in one namespace. Renaming beats dropping: the measure is still wanted, and
    # anything that names it still resolves once its references are rewritten below.
    model = pusher.apply(model)
    diagnostics.extend(pusher.diagnostics)
    renames = _collision_renames(model, measures_by_table)
    new_tables = []
    for table in model.tables:
        additions = measures_by_table.get(table.name)
        if not additions:
            new_tables.append(table)
            continue
        kept: list[Measure] = []
        for measure in additions:
            renamed = renames.get(measure.name.casefold())
            if renamed is not None and measure.home_table == table.name:
                diagnostics.append(
                    Diagnostic(
                        code=Code.NAME_COLLISION_RESOLVED,
                        severity=Severity.WARNING,
                        subject=f"{table.name}.{measure.name}",
                        message=(
                            "metric shares its name with a column on the same table, which "
                            f"Power BI resolves in one namespace; the measure was renamed to "
                            f"{renamed!r}"
                        ),
                        remedy=(
                            "rename either the metric or the dimension in the semantic view to "
                            "keep the original name"
                        ),
                    )
                )
                measure = replace(measure, name=renamed)
            if renames:
                measure = replace(measure, dax=_rename_measure_references(measure.dax, renames))
            kept.append(measure)
        new_tables.append(table.with_measures(list(table.measures) + kept))

    return model.with_tables(new_tables).add_diagnostics(diagnostics)


def _apply_using(
    metric: ExtractedMetric, dax: str, model: Model
) -> tuple[str | None, list[Diagnostic]]:
    """`dax` evaluated over the relationships a metric's `USING (...)` names (PBIGEN052).

    The semantic view joins such a metric over the named relationship instead of the default
    one; in DAX that is `USERELATIONSHIP` inside `CALCULATE`. A named relationship that is
    already active needs nothing. An inactive one is activated only when an active relationship
    joins the same two tables -- `USERELATIONSHIP` then swaps one for the other. One deactivated
    because of an ambiguous multi-hop path has no such counterpart, and activating it would
    make the path ambiguous again, so the measure is refused, as it is for a name that is not in
    the model. `None` means refused.
    """
    diagnostics: list[Diagnostic] = []
    by_name = {r.source_name.casefold(): r for r in model.relationships if r.source_name}
    copies = _role_copies(model)
    modifiers: list[str] = []
    for name in metric.using_relationships:
        rel = by_name.get(name.casefold())
        if rel is None:
            diagnostics.append(
                Diagnostic(
                    code=Code.USING_RELATIONSHIP,
                    severity=Severity.ERROR,
                    subject=metric.name,
                    message=(
                        f"metric {metric.name} joins USING relationship {name}, which is not in "
                        "the model (unknown, or dropped as a self-relationship), so the measure "
                        "was not emitted"
                    ),
                    remedy="name a relationship of the semantic view in USING, or remove it",
                )
            )
            return None, diagnostics
        if rel.to_table in copies:
            diagnostics.append(
                Diagnostic(
                    code=Code.USING_RELATIONSHIP,
                    severity=Severity.WARNING,
                    subject=metric.name,
                    message=(
                        f"metric {metric.name} joins USING relationship {name}, which now "
                        f"leads to role copy {rel.to_table!r}; the measure follows the model's "
                        f"default relationships, so filter it by {rel.to_table!r} to get the "
                        "semantic view's result"
                    ),
                    remedy=(
                        f"drop {copies[rel.to_table]} from role_playing.duplicate to emit the "
                        "measure with USERELATIONSHIP instead"
                    ),
                )
            )
            continue
        if rel.is_active:
            continue
        pair = {rel.from_table.casefold(), rel.to_table.casefold()}
        parallel = any(
            other.is_active and {other.from_table.casefold(), other.to_table.casefold()} == pair
            for other in model.relationships
            if other is not rel
        )
        if not parallel:
            diagnostics.append(
                Diagnostic(
                    code=Code.USING_RELATIONSHIP,
                    severity=Severity.ERROR,
                    subject=metric.name,
                    message=(
                        f"metric {metric.name} joins USING relationship {name}, which was "
                        "deactivated because it makes a filter path ambiguous; activating it "
                        "with USERELATIONSHIP would be ambiguous too, so the measure was not "
                        "emitted"
                    ),
                    remedy="remove the ambiguous path from the semantic view (see PBIGEN043)",
                )
            )
            return None, diagnostics
        modifiers.append(
            f"USERELATIONSHIP({_column_ref(rel.from_table, rel.from_column)}, "
            f"{_column_ref(rel.to_table, rel.to_column)})"
        )
        diagnostics.append(
            Diagnostic(
                code=Code.USING_RELATIONSHIP,
                severity=Severity.INFO,
                subject=metric.name,
                message=(
                    f"metric {metric.name} joins USING relationship {name}, which is inactive "
                    f"in the model; the measure activates it with USERELATIONSHIP"
                ),
            )
        )
    if not modifiers:
        return dax, diagnostics
    return f"CALCULATE({dax}, {', '.join(modifiers)})", diagnostics


# Dimension types DAX orders and compares exactly as Snowflake does. Text is excluded because
# DAX compares it case-insensitively, so `MAXX` and `==` would pick other rows than a
# case-sensitive Snowflake sort; BOOLEAN and binary have no meaningful MAXX.
_NON_ADDITIVE_ORDERABLE = frozenset({"int64", "decimal", "double", "dateTime"})


def _apply_non_additive(
    metric: ExtractedMetric, dax: str, model: Model, home: Table
) -> tuple[str | None, list[Diagnostic]]:
    """`dax` evaluated over only the rows that sort last by `NON ADDITIVE BY` (PBIGEN012).

    Snowflake sorts each group's rows by the non-additive dimensions and aggregates the last
    ones: the latest snapshot for ASC (the default), the earliest for DESC. With dimensions
    d1..dn that is, level by level, the extreme value of d_i among the rows already narrowed to
    d1..d(i-1), so each becomes a VAR computed under the filters of the ones before it, and the
    base measure is evaluated under all of them::

        VAR __NAB1 = MAXX(SUMMARIZE('Home', d1), d1)
        VAR __NAB2 = CALCULATE(MAXX(SUMMARIZE('Home', d2), d2), <d1 = __NAB1>)
        RETURN CALCULATE(<base>, <d1 = __NAB1>, <d2 = __NAB2>)

    where `<d = v>` is `KEEPFILTERS(FILTER(ALL(d), d == v))`. The extreme is taken over the home
    table's rows in the current filter context, so a dimension on the visual narrows to itself
    and one off it to the latest value -- the same groups Snowflake uses. NULL sorts last under
    ASC (and under an explicit NULLS LAST): then the extreme is BLANK whenever a row has a blank
    d_i, and `==` (not `=`, under which BLANK equals 0) selects exactly those rows.

    Refused with PBIGEN012: `ALIGNED BY`; a dimension that is not a column of the home table or of
    a table its active many-to-one relationships reach; one whose type DAX does not order as
    Snowflake does. `None` means refused.
    """
    subject = metric.name

    def refuse(message: str, remedy: str) -> tuple[None, list[Diagnostic]]:
        return None, [
            Diagnostic(
                code=Code.UNSUPPORTED_NON_ADDITIVE_BY,
                severity=Severity.ERROR,
                subject=subject,
                message=f"metric {metric.name}: {message}, so the measure was not emitted",
                remedy=remedy,
            )
        ]

    if metric.non_additive_aligned:
        return refuse(
            "NON ADDITIVE ALIGNED BY has no translation",
            "use NON ADDITIVE BY without ALIGNED, or compute the snapshot in a dimension",
        )

    reachable = _many_to_one_reachable(model, home.name)
    tables = {t.name.casefold(): t for t in model.tables}
    refs: list[str] = []
    extremes: list[str] = []
    for dim in metric.non_additive:
        candidates = (
            ([tables[dim.table.casefold()]] if dim.table.casefold() in tables else [])
            if dim.table
            else [home] + [tables[name] for name in reachable]
        )
        owner, column = None, None
        for candidate in candidates:
            column = candidate.column(dim.dimension) or next(
                (c for c in candidate.columns if c.name.casefold() == dim.dimension.casefold()),
                None,
            )
            if column is not None:
                owner = candidate
                break
        qualified = f"{dim.table}.{dim.dimension}" if dim.table else dim.dimension
        if owner is None or column is None:
            return refuse(
                f"non-additive dimension {qualified} is not a column of the model",
                "name a dimension of the metric's table or of a table it joins to",
            )
        if owner is not home and owner.name.casefold() not in reachable:
            return refuse(
                f"non-additive dimension {qualified} is on table {owner.name!r}, which the "
                f"metric's table {home.name!r} does not reach through active many-to-one "
                "relationships",
                "put the dimension on the metric's table or on a dimension table it joins to",
            )
        if snowflake_to_pbi_type(column.data_type) not in _NON_ADDITIVE_ORDERABLE:
            return refuse(
                f"non-additive dimension {qualified} has type {column.data_type or 'unknown'}; "
                "DAX orders and compares only numbers, dates and times as Snowflake does "
                "(text compares case-insensitively)",
                "order the snapshot by a numeric, date or timestamp dimension",
            )
        ref = _column_ref(owner.name, column.name)
        values = f"SUMMARIZE({_table_ref(home.name)}, {ref})"
        extreme = f"{'MINX' if dim.descending else 'MAXX'}({values}, {ref})"
        if dim.nulls_last:
            extreme = f"IF(ISEMPTY(FILTER({values}, ISBLANK({ref}))), {extreme}, BLANK())"
        refs.append(ref)
        extremes.append(extreme)

    filters = [
        f"KEEPFILTERS(FILTER(ALL({ref}), {ref} == __NAB{i}))" for i, ref in enumerate(refs, 1)
    ]
    lines = []
    for i, extreme in enumerate(extremes, 1):
        narrowed = extreme if i == 1 else f"CALCULATE({extreme}, {', '.join(filters[: i - 1])})"
        lines.append(f"VAR __NAB{i} = {narrowed}")
    lines.append(f"RETURN CALCULATE({dax}, {', '.join(filters)})")
    info = Diagnostic(
        code=Code.UNSUPPORTED_NON_ADDITIVE_BY,
        severity=Severity.INFO,
        subject=subject,
        message=(
            f"metric {metric.name} is NON ADDITIVE BY "
            f"{', '.join(d.dimension for d in metric.non_additive)}; the measure evaluates only "
            "the rows that sort last by them, as Snowflake does, and is Import-only until the "
            "DirectQuery folding probe passes"
        ),
    )
    return "\n".join(lines), [info]


def _many_to_one_reachable(model: Model, home: str) -> list[str]:
    """Tables `home`'s active many-to-one relationships reach, nearest first, casefolded."""
    seen = {home.casefold()}
    order: list[str] = []
    frontier = [home.casefold()]
    while frontier:
        nxt: list[str] = []
        for rel in model.relationships:
            if (
                rel.is_active
                and rel.to_cardinality == "one"
                and rel.from_table.casefold() in frontier
                and rel.to_table.casefold() not in seen
            ):
                seen.add(rel.to_table.casefold())
                order.append(rel.to_table.casefold())
                nxt.append(rel.to_table.casefold())
        frontier = nxt
    return order


def _table_ref(table: str) -> str:
    return "'" + table.replace("'", "''") + "'"


def _role_copies(model: Model) -> dict[str, str]:
    """Role copies made by `role_playing.duplicate`, mapped to the dimension each copies."""
    by_name = {t.name: t for t in model.tables}
    copies: dict[str, str] = {}
    for table in model.tables:
        base, sep, _ = table.name.rpartition(" (")
        original = by_name.get(base) if sep and table.name.endswith(")") else None
        if original is not None and [c.name for c in original.columns] == [
            c.name for c in table.columns
        ]:
            copies[table.name] = original.name
    return copies


def _column_ref(table: str, column: str) -> str:
    escaped = table.replace("'", "''")
    return f"'{escaped}'[{column}]"


def _translate_with_columns(
    metric: ExtractedMetric,
    tables: dict[str, list[str]],
    metric_names: Sequence[str],
    *,
    home_table: str,
    allow_approximate: bool,
    related: frozenset[str],
    finer: frozenset[str] = frozenset(),
    blank_safe: frozenset[str] = frozenset(),
) -> Callable[[str, Sequence[str]], str]:
    """A translator of rewritten `metric` SQL that also knows the columns about to be pushed."""

    def run(sql: str, extra_columns: Sequence[str]) -> str:
        known = tables[home_table]
        with_extra = {**tables, home_table: known + [c for c in extra_columns if c not in known]}
        ctx = TranslationContext.build(
            with_extra,
            metric_names,
            home_table=home_table,
            is_derived=metric.is_derived,
            fields_qualified=metric.fields_qualified,
            allow_approximate=allow_approximate,
            related_tables=related,
            finer_measures=finer,
            blank_safe_measures=blank_safe,
        )
        return translate(sql, ctx, subject=metric.name, name=metric.name)

    return run


def related_tables(model: Model, home_table: str) -> frozenset[str]:
    """The tables DAX `RELATED` can read from a row of `home_table`.

    Those on the one side of an active many-to-one relationship from it, followed transitively.
    A limited relationship (Import on one end, DirectQuery on the other) is skipped: `RELATED`
    does not cross one. Names are returned as the model spells them.
    """
    storage = {t.name.casefold(): t.storage_mode for t in model.tables}
    limited = {StorageMode.IMPORT, StorageMode.DIRECT_QUERY}
    reached: dict[str, str] = {}
    frontier = [home_table.casefold()]
    while frontier:
        current = frontier.pop()
        for rel in model.relationships:
            if not rel.is_active or rel.to_cardinality != "one":
                continue
            if rel.from_table.casefold() != current:
                continue
            target = rel.to_table.casefold()
            if target == home_table.casefold() or target in reached:
                continue
            ends = {storage.get(current), storage.get(target)}
            if ends == limited:
                continue
            reached[target] = rel.to_table
            frontier.append(target)
    return frozenset(reached.values())


def finer_measures(
    model: Model, home_table: str, home_by_metric: Mapping[str, str]
) -> frozenset[str]:
    """Casefolded names of the metrics at a finer grain than `home_table`.

    A metric is finer when its own home table reaches `home_table` through active many-to-one
    relationships: each row of `home_table` then has a set of the metric's rows, and Snowflake
    evaluates the metric per row of `home_table` when a metric there aggregates it (nested
    aggregation). Metrics homed on `home_table` itself, or coarser, are not.
    """
    home = home_table.casefold()
    reach: dict[str, bool] = {}
    finer = set()
    for metric, metric_home in home_by_metric.items():
        key = metric_home.casefold()
        if key == home:
            continue
        if key not in reach:
            reach[key] = home in {t.casefold() for t in related_tables(model, metric_home)}
        if reach[key]:
            finer.add(metric)
    return frozenset(finer)


def _is_blank_safe(sql: str) -> bool:
    """Whether `sql` is one SUM/AVG/MIN/MAX: NULL over no rows, as its DAX is BLANK."""
    try:
        tree = parse_snowflake(sql)
    except Exception:
        return False
    tree = tree.unnest() if isinstance(tree, exp.Paren) else tree
    if not isinstance(tree, (exp.Sum, exp.Avg, exp.Min, exp.Max)):
        return False
    return not any(True for _ in tree.this.find_all(exp.AggFunc, exp.Window, exp.Coalesce))


def _collision_renames(model: Model, measures_by_table: dict[str, list[Measure]]) -> dict[str, str]:
    """`{folded measure name: new name}` for every measure named like a column of its table.

    The new name is `<name> measure` (parentheses are forbidden in a DAX name), numbered on the
    rare chance that is taken too. Measure names are model-wide in DAX, so uniqueness is checked
    against every measure and against the home table's columns.
    """
    taken = {
        measure.name.casefold()
        for table in model.tables
        for measure in [*table.measures, *measures_by_table.get(table.name, ())]
    }
    renames: dict[str, str] = {}
    for table in model.tables:
        columns = {column.name.casefold() for column in table.columns}
        for measure in measures_by_table.get(table.name, ()):
            if measure.name.casefold() not in columns:
                continue
            candidate, n = f"{measure.name} measure", 2
            while candidate.casefold() in taken or candidate.casefold() in columns:
                candidate, n = f"{measure.name} measure {n}", n + 1
            taken.add(candidate.casefold())
            renames[measure.name.casefold()] = candidate
    return renames


# A DAX string literal, a qualified `'T'[C]` (which the translator only emits for columns), or a
# bare `[M]` -- the measure-reference form `translate/dax.py` emits for a derived metric. Only the
# last group is rewritten; the first two are matched so the scan steps over them.
_REFERENCE_TOKEN = re.compile(r'"(?:[^"]|"")*"|\'(?:[^\']|\'\')*\'\[[^\]]*\]|\[([^\]]+)\]')


def _rename_measure_references(dax: str, renames: dict[str, str]) -> str:
    def substitute(match: re.Match[str]) -> str:
        name = match.group(1)
        if name is None or name.casefold() not in renames:
            return match.group(0)
        return f"[{renames[name.casefold()]}]"

    return _REFERENCE_TOKEN.sub(substitute, dax)


__all__ = ["build_measures"]
