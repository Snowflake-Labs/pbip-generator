# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Every reference in emitted DAX resolves to an object the model actually contains.

Nothing verified this before. The bug class it catches is specific and structural: a measure is
translated against a column list that a *later* pass removes from. `PBIGEN045` drops a duplicate
column, `PBIGEN048` and `PBIGEN061` drop columns the storage mode cannot carry, and
`enforce_directquery_dax_legality` drops whole measures -- each of them running after
`build_measures` has already resolved and emitted `'T'[C]` into a formula. The result deploys and
then fails at query time with Power BI's own unhelpful silence, which is the exact failure mode
the diagnostics model exists to replace.

## Why this is a pass and not part of `lint_dax`

Two reasons, both about *when*:

* at `lint_dax`'s call site (`passes/measures.py:259`) the column list is not final -- that is
  the whole point above, and a linter that ran there would resolve against a list that is still
  going to shrink;
* `Model.validate()` is the other place that checks cross-object consistency, but it returns
  `list[str]` for a caller to print. A dangling reference means the object cannot be emitted, and
  "cannot be emitted" is spelled `Severity.ERROR` here, not a string in a list.

So this runs **last** in `passes/build.py`, after every pass that can add or remove a column or a
measure, and it drops rather than reports.

## What resolves against what

DAX scoping, not a simplification of it:

* `'Table'[Name]` -- `Name` may be a column *or* a measure of that table. The translator only ever
  emits the column form (`translate/dax.py::_column_ref`), but a measure is legal DAX there and
  refusing it would be this pass inventing a rule;
* `[Name]` unqualified -- a measure anywhere in the model (measures are model-scoped in DAX, which
  is why `translate/dax.py:498` emits a bare `[measure]` for a derived metric), or a column of the
  table the expression belongs to.

Name comparison is case-insensitive, matching both DAX and the IR's own folding.

String literals are masked first, so a literal `"[Total]"` is not a reference. Table names are
deliberately **not** masked -- `mask_literals(..., mask_table_names=False)` -- because the table
name is exactly what this pass is resolving.

Expect this to be a no-op against the current corpus, for the same reason `passes/storage.py`'s
docstring gives for its own gates: the value is that it fires the day a pass starts removing
something a formula still names.
"""

from __future__ import annotations

import re
from dataclasses import replace

from pbipgen.diagnostics import Code, Diagnostic, Severity
from pbipgen.ir import Column, Measure, Model, Table
from pbipgen.translate.dax import mask_literals

# Ported from ossie's `_dax_lint.py:94-95` (commit `faa0281`). `''` is DAX's escape for a quote
# inside a quoted table name, so the table group has to admit it; the `(?<!\])` on the bare form is
# what stops `'T'[C]` being re-read as a bare `[C]` after its table has been consumed.
QUALIFIED_REFERENCE = re.compile(r"'((?:[^']|'')*)'\[([^\]]+)\]")
BARE_REFERENCE = re.compile(r"(?<!\])\[([^\]]+)\]")


def _index(model: Model) -> tuple[dict[str, set[str]], set[str]]:
    """`{folded table name: folded column and measure names}` plus every folded measure name.

    The second element is model-wide on purpose: a bare `[M]` resolves to a measure on *any*
    table, so a per-table index alone would reject correct DAX.
    """
    per_table: dict[str, set[str]] = {}
    measures: set[str] = set()
    for table in model.tables:
        names = {column.name.casefold() for column in table.columns}
        names |= {measure.name.casefold() for measure in table.measures}
        per_table[table.name.casefold()] = names
        measures |= {measure.name.casefold() for measure in table.measures}
    return per_table, measures


def _unresolved(dax: str, *, home_table: str, model: Model) -> list[str]:
    """Human-readable descriptions of every reference in `dax` that resolves to nothing."""
    per_table, measures = _index(model)
    scanned = mask_literals(dax, mask_table_names=False)
    problems: list[str] = []

    remaining = scanned
    for match in QUALIFIED_REFERENCE.finditer(scanned):
        table, column = match.group(1).replace("''", "'"), match.group(2)
        names = per_table.get(table.casefold())
        if names is None:
            problems.append(f"unknown table {table!r}")
        elif column.casefold() not in names:
            problems.append(f"unknown column or measure '{table}'[{column}]")
        # Blank the whole match, length-preserving for the same reason `mask_literals` is, so the
        # bare-reference scan below cannot see this reference's `[column]` half a second time.
        remaining = remaining.replace(match.group(0), " " * len(match.group(0)), 1)

    home = per_table.get(home_table.casefold(), set())
    for match in BARE_REFERENCE.finditer(remaining):
        name = match.group(1)
        if name.casefold() not in home and name.casefold() not in measures:
            problems.append(
                f"unqualified [{name}] is neither a measure in the model nor a column of "
                f"{home_table!r}"
            )
    return problems


def _diagnostic(subject: str, kind: str, dax: str, problems: list[str]) -> Diagnostic:
    return Diagnostic(
        code=Code.DANGLING_DAX_REFERENCE,
        severity=Severity.ERROR,
        subject=subject,
        message=(
            f"{kind} references {len(problems)} object(s) the model does not contain: "
            f"{'; '.join(problems)}"
        ),
        detail=dax,
        remedy=(
            "the named object was removed by a later pass -- look for a PBIGEN045, PBIGEN048 or "
            "PBIGEN061 diagnostic on the same table, since the reference was valid when the "
            "translator emitted it"
        ),
    )


def verify_emitted_references(model: Model) -> Model:
    """Drop every measure and calculated column whose DAX names something that is not there.

    Repeated until nothing more is dropped: removing `[B]` because it names a missing `[A]` leaves
    `[C]`, which names `[B]`, dangling in turn.
    """
    while True:
        verified = _verify_once(model)
        if verified.diagnostics == model.diagnostics:
            return verified
        model = verified


def _verify_once(model: Model) -> Model:
    diagnostics: list[Diagnostic] = []
    tables: list[Table] = []

    for table in model.tables:
        measures: list[Measure] = []
        for measure in table.measures:
            problems = _unresolved(measure.dax, home_table=measure.home_table, model=model)
            if problems:
                diagnostics.append(
                    _diagnostic(f"{table.name}.{measure.name}", "measure", measure.dax, problems)
                )
                continue
            measures.append(measure)

        columns: list[Column] = []
        for column in table.columns:
            if not column.is_calculated:
                columns.append(column)
                continue
            problems = _unresolved(column.dax_expression, home_table=table.name, model=model)
            if problems:
                diagnostics.append(
                    _diagnostic(
                        f"{table.name}.{column.name}",
                        "calculated column",
                        column.dax_expression,
                        problems,
                    )
                )
                continue
            columns.append(column)

        tables.append(replace(table, columns=tuple(columns), measures=tuple(measures)))

    return model.with_tables(tables).add_diagnostics(diagnostics)


__all__ = ["BARE_REFERENCE", "QUALIFIED_REFERENCE", "verify_emitted_references"]
