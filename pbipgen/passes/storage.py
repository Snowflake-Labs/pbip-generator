# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Storage-mode assignment and the DirectQuery-legality gate.

Unlike the other passes, this one is grounded in Microsoft's own DirectQuery guidance rather
than a bug found against a live semantic view -- there was no live failure to learn from
because the translator's whitelist (`translate/dax.py`) was designed against these constraints
from the start. That makes this pass a *regression guard*: it exists so that if
`EMITTED_DAX_FUNCTIONS` ever grows without someone re-checking DirectQuery compatibility, a
test catches the drift instead of a customer's refresh.

Two real constraints, both sourced from
https://learn.microsoft.com/en-us/power-bi/guidance/directquery-model-guidance (fetched
2026-08-19):

1. **Every function this generator emits is on Microsoft's list of DirectQuery-safe measure
   aggregates**, or is `DIVIDE`/`CALCULATE`/`KEEPFILTERS` used exactly as the guidance
   describes ("simple aggregates ... SUM, COUNT, MIN, MAX, AVERAGE"; CALCULATE is flagged only
   as a *performance* risk, never an illegality). `DIRECTQUERY_SAFE_DAX_FUNCTIONS` is
   maintained separately from `translate.dax.EMITTED_DAX_FUNCTIONS` specifically so that a
   change to one without the other is a diffable, reviewable event rather than a silent
   assumption. Functions the translator emits but that have not been proven to fold to SQL
   (the statistical aggregates, the row-level `IF`/`SWITCH` that a non-filter `CASE` becomes,
   `LEFT` for a `LIKE 'abc%'` prefix, and the table functions a window metric is built from)
   are listed in `IMPORT_ONLY_DAX_FUNCTIONS` instead:
   they are legal in Import mode and refused on a DirectQuery/Dual table until a live probe
   moves them. The predicate scalars (`ISBLANK`, `NOT`, `TRUE`, `FALSE`, `DATE`, `EXACT`) are on
   the safe list because they only ever appear inside a `KEEPFILTERS` filter argument, which
   DirectQuery turns into a `WHERE` clause; the folding probe (`tools/probe_dq_folding.py`) is
   what confirms that, and moves them if it does not. Together the two lists partition
   `EMITTED_DAX_FUNCTIONS` exactly.

2. **Relationships on a calculated/computed column should be flagged**, per the guidance:
   "it should be avoided as the calculation expression will be embedded into the source
   queries. Not only is it inefficient, it commonly prevents the use of indexes." This
   generator's own composite-key surrogate columns
   (`passes/relationships.py:synthesise_composite_keys`) are exactly this shape, so every
   DirectQuery/Dual table whose relationship join column is computed gets a named,
   non-blocking advisory -- it is real and performance-relevant, but Power BI does load the
   model, so it is a WARNING, not a dropped object.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Literal

from pbipgen.diagnostics import Code, Diagnostic, Severity
from pbipgen.ir import Column, Model, StorageMode, Table
from pbipgen.translate.column_dax import resolve_bare_reference
from pbipgen.translate.dax import DAX_FUNCTION_CALL, mask_literals

# Cross-checked against translate.dax.EMITTED_DAX_FUNCTIONS -- see module docstring and
# test_storage.py::TestDirectQuerySafety for the two-way assertion that keeps them in sync.
DIRECTQUERY_SAFE_DAX_FUNCTIONS = frozenset(
    {
        "SUM",
        "AVERAGE",
        "MIN",
        "MAX",
        "COUNTA",
        "COUNTROWS",
        "DISTINCTCOUNTNOBLANK",
        "DIVIDE",
        "CALCULATE",
        "KEEPFILTERS",
        "SUMX",
        "AVERAGEX",
        "MINX",
        "MAXX",
        # Filter-argument scalars; safe pending the DirectQuery folding probe (module docstring).
        "ISBLANK",
        "NOT",
        "TRUE",
        "FALSE",
        "DATE",
        "EXACT",
        "TIME",
        # A CALCULATE modifier over a model relationship; safe pending the same probe.
        "USERELATIONSHIP",
    }
)

# Emitted by the translator, but not on Microsoft's simple-aggregate list and not yet verified
# to fold in DirectQuery. `IF` and `COUNTX` appear as the sample-statistic guard and in row-level
# CASE (`SUMX(T, IF(...))`), `SWITCH` in multi-branch CASE, and `LEFT` in a LIKE-prefix filter.
IMPORT_ONLY_DAX_FUNCTIONS = frozenset(
    {
        "MEDIAN",
        "MEDIANX",
        "STDEV.S",
        "STDEVX.S",
        "STDEV.P",
        "STDEVX.P",
        "VAR.S",
        "VARX.S",
        "VAR.P",
        "VARX.P",
        "IF",
        "COUNTX",
        "SWITCH",
        "LEFT",
        # Window metrics (`translate.dax._window`).
        "ISINSCOPE",
        "ALLSELECTED",
        "CALCULATETABLE",
        "SUMMARIZE",
        "TOPN",
        "EDATE",
        "RANK",
        "ROWNUMBER",
        "INDEX",
        "WINDOW",
        "ORDERBY",
        # Percentiles (`translate.dax._within_group`, `_percentile_disc`).
        "PERCENTILE.INC",
        "PERCENTILEX.INC",
        "VALUES",
        "EARLIER",
        # Row-level scalar functions, COALESCE, multi-column distinct counts, and the LIKE/ILIKE
        # infix and suffix filters (`translate.dax._SCALAR_FUNCTIONS`, `_coalesce`, `_like`).
        "ABS",
        "SIGN",
        "SQRT",
        "EXP",
        "LN",
        "POWER",
        "UPPER",
        "LOWER",
        "LEN",
        "RIGHT",
        "ROUND",
        "TRUNC",
        "YEAR",
        "MONTH",
        "DAY",
        "QUARTER",
        "DATEDIFF",
        "COALESCE",
        "FILTER",
        "CONTAINSSTRING",
        "CONTAINSSTRINGEXACT",
        # A related table's column in a row context (`translate.dax._resolved_column`).
        "RELATED",
        # A metric's NON ADDITIVE BY (`passes.measures._apply_non_additive`).
        "ALL",
        "ISEMPTY",
    }
)

# Cross-checked against translate.column_dax.EMITTED_COLUMN_DAX_FUNCTIONS -- kept as a separate
# constant there, not imported, for the same diffable-not-silent reason as the measure list
# above. Checked against every storage mode, not just DirectQuery/Dual: the "keep it simpler"
# decision behind `passes/navigation.py` applies one calculated-column policy regardless of
# storage mode, so the legality guard has to match that, not branch on it.
DIRECTQUERY_SAFE_CALCULATED_COLUMN_FUNCTIONS = frozenset({"YEAR", "MONTH", "COMBINEVALUES"})


COMPOSITE: Literal["composite"] = "composite"
StorageChoice = StorageMode | Literal["composite"]
STORAGE_CHOICES = (*(m.value for m in StorageMode), COMPOSITE)


def parse_storage_choice(value: str) -> StorageChoice:
    """`--mode` / the procedures' mode argument: a `StorageMode` value or `composite`."""
    return COMPOSITE if value == COMPOSITE else StorageMode(value)


def dimension_tables(model: Model) -> set[str]:
    """Tables on the one side of some relationship, active or not: the star's dimensions."""
    return {r.to_table for r in model.relationships if r.to_cardinality == "one"}


def _composite(model: Model) -> Model:
    """Microsoft's star pattern: dimensions Dual, everything else (the facts) DirectQuery.

    A Dual dimension answers from its cache when sliced alone and folds into the fact's
    DirectQuery SQL when joined to it, so every relationship stays a regular one. Which tables
    are dimensions comes from the relationship graph alone -- the one side of a relationship --
    never from a name. A table with no relationships is a fact.
    """
    dims = dimension_tables(model)
    tables = [
        replace(t, storage_mode=StorageMode.DUAL if t.name in dims else StorageMode.DIRECT_QUERY)
        for t in model.tables
    ]
    model = model.with_tables(tables)
    facts = [t.name for t in tables if t.storage_mode is StorageMode.DIRECT_QUERY]
    return model.add_diagnostics(
        [
            Diagnostic(
                code=Code.COMPOSITE_STORAGE_ASSIGNED,
                severity=Severity.INFO,
                subject=model.name,
                message=(
                    f"composite storage: {len(facts)} DirectQuery, {len(tables) - len(facts)} Dual"
                ),
                detail="DirectQuery: "
                + (", ".join(facts) or "-")
                + "; Dual: "
                + (", ".join(t.name for t in tables if t.name in dims) or "-"),
                remedy="override a table with the overlay's storage.tables",
            )
        ]
    )


def assign_storage_mode(model: Model, mode: StorageChoice) -> Model:
    """Set every table's storage mode to the model-wide requested mode.

    `composite` is the exception: it is per table, from the relationship graph (`_composite`).

    There is currently no per-table downgrade logic: every table this generator builds is
    backed either by a base table FQN or by a single SQL definition, and `serialize/mquery.py`
    emits both shapes as a parameterless `Value.NativeQuery(..., null, [EnableFolding=true])`.
    That combination -- empty/null `parameters` *and* `EnableFolding=true` -- is exactly the
    Mashup engine's fold-enablement rule, so every table this generator can build is foldable by
    construction, provided the connector itself declares fold support (Snowflake's Fabric
    connector does; the generated model's own successful DirectQuery load and query is the
    confirmation, since folding support is an opt-in per-connector capability, not a default).
    Nothing here needs Import as a fallback. `Code.STORAGE_MODE_DOWNGRADED` is retired: a shape
    that cannot run under the requested mode is refused (`PBIGEN080`, `PBIGEN083`), never
    downgraded behind the user's back.
    """
    if mode == COMPOSITE:
        return _composite(model)
    assert isinstance(mode, StorageMode)  # noqa: S101 -- narrows the Literal away
    new_tables = [
        t if t.storage_mode is mode else replace(t, storage_mode=mode) for t in model.tables
    ]
    return model.with_tables(new_tables)


def check_limited_relationships(model: Model, *, allowed: bool = False, source: str = "") -> Model:
    """PBIGEN085 for each relationship joining an Import table to a DirectQuery one.

    The two sit in different source groups, so Power BI makes the relationship *limited*: no
    referential-integrity assumption, inner-join semantics, no `RELATED`, and a cross-group
    join at query time. Only per-table overrides can produce the pair -- every model-wide mode,
    `composite` included, cannot -- so it is refused as an overlay error unless the overlay
    sets `storage.allow_limited_relationships`, which turns it into a WARNING. Dual joins
    either side as a regular relationship and is never reported.
    """
    modes = {t.name: t.storage_mode for t in model.tables}
    pair = {StorageMode.IMPORT, StorageMode.DIRECT_QUERY}
    diagnostics = [
        Diagnostic(
            code=Code.LIMITED_RELATIONSHIP,
            severity=Severity.WARNING if allowed else Severity.ERROR,
            subject=f"{r.from_table}.{r.from_column} -> {r.to_table}.{r.to_column}",
            message=f"{r.from_table} is {modes[r.from_table].value} and {r.to_table} is "
            f"{modes[r.to_table].value}, so this is a limited relationship",
            detail=f"set by {source or 'the overlay'}'s storage.tables",
            remedy="make one side Dual, or give both the same mode; or set "
            "storage.allow_limited_relationships: true to accept it",
        )
        for r in model.relationships
        if {modes.get(r.from_table), modes.get(r.to_table)} == pair
    ]
    return model.add_diagnostics(diagnostics)


def enforce_directquery_dax_legality(model: Model) -> Model:
    """Every measure on a DirectQuery/Dual table must use only DirectQuery-safe DAX functions.

    This never fires against this generator's own translator output today -- that is the
    point. It fires the day someone extends `translate/dax.py`'s whitelist with a function
    that has not been checked against DirectQuery guidance, which is exactly the moment a
    silent regression would otherwise ship.

    A pass-through DAX measure (`Measure.is_pass_through`, `PBIGEN073`) is the one measure this
    check cannot make: its functions were never restricted to a whitelist in the first place, so
    subtracting the DirectQuery-safe list from them would flag every ordinary DAX function as
    illegal and drop a measure the operator wrote deliberately. It is reported instead, with
    `PBIGEN084`, and reported rather than exempted: shipping an unverifiable expression into a
    DirectQuery model with no record is the outcome the diagnostics model exists to prevent.
    """
    diagnostics: list[Diagnostic] = []
    tables: list[Table] = []

    for table in model.tables:
        if table.storage_mode is StorageMode.IMPORT:
            tables.append(table)
            continue
        kept = []
        for measure in table.measures:
            if measure.is_pass_through:
                scanned_pt = mask_literals(measure.dax).replace("IF(ISBLANK(", "ISBLANK(")
                tokens = {m for m in DAX_FUNCTION_CALL.findall(scanned_pt) if m != "BLANK"}
                all_safe = tokens <= DIRECTQUERY_SAFE_DAX_FUNCTIONS
                diagnostics.append(
                    Diagnostic(
                        code=Code.DIRECTQUERY_PASS_THROUGH_UNVERIFIED,
                        severity=Severity.INFO if all_safe else Severity.WARNING,
                        subject=f"{table.name}.{measure.name}",
                        message=(
                            "measure was passed through in the DAX dialect; every function in "
                            "it is on the DirectQuery-safe list, but the formula as a whole "
                            "is unverified"
                            if all_safe
                            else f"measure was passed through in the DAX dialect, so whether "
                            f"every function in it is DirectQuery-legal is unverified"
                            f" ({', '.join(sorted(tokens - DIRECTQUERY_SAFE_DAX_FUNCTIONS))}"
                            f" is not on the safe list); table {table.name!r} is in "
                            f"{table.storage_mode.value} mode"
                        ),
                        detail=measure.dax,
                        remedy=(
                            "check the formula against current DirectQuery guidance, or switch "
                            "this table to Import mode where the restriction does not apply"
                        ),
                    )
                )
                kept.append(measure)
                continue
            # Masked, not raw: a `CASE` literal like "COUNT(*)" is data, and treating it
            # as a function call made this gate drop a correct measure. See
            # `translate.dax.mask_literals`.
            scanned = mask_literals(measure.dax)
            # `IF(ISBLANK(<aggregate>), BLANK(), DIVIDE(..))` is the DIV0 guard: it tests a
            # scalar aggregate, not a row, so it is not the row-level IF unverified in DirectQuery.
            scanned = scanned.replace("IF(ISBLANK(", "ISBLANK(")
            used = {m for m in DAX_FUNCTION_CALL.findall(scanned) if m != "BLANK"}
            illegal = used - DIRECTQUERY_SAFE_DAX_FUNCTIONS
            if illegal:
                diagnostics.append(
                    Diagnostic(
                        code=Code.DIRECTQUERY_ILLEGAL_MEASURE,
                        severity=Severity.ERROR,
                        subject=f"{table.name}.{measure.name}",
                        message=(
                            f"measure uses {', '.join(sorted(illegal))}, which is not on the "
                            f"DirectQuery-safe function list, but table {table.name!r} is in "
                            f"{table.storage_mode.value} mode"
                        ),
                        detail=measure.dax,
                        remedy=(
                            "switch this table to Import mode (statistical aggregates and window "
                            "metrics are Import-only), or confirm the function against current "
                            "DirectQuery guidance and add it to DIRECTQUERY_SAFE_DAX_FUNCTIONS"
                        ),
                    )
                )
                # ERROR means not emitted: a measure DirectQuery cannot run is dropped, and any
                # measure that names it goes with it in `verify_emitted_references`.
                continue
            kept.append(measure)
        tables.append(replace(table, measures=tuple(kept)))
    return model.with_tables(tables).add_diagnostics(diagnostics)


def enforce_calculated_column_dax_legality(model: Model) -> Model:
    """Every calculated column's DAX must use only the closed whitelist this generator emits.

    Applied to every table regardless of storage mode -- unlike
    `enforce_directquery_dax_legality`, which only matters for DirectQuery/Dual, a calculated
    column's function surface is the same closed whitelist
    (`translate/column_dax.py::EMITTED_COLUMN_DAX_FUNCTIONS`) in Import too, so there is no
    storage-mode branch to skip on. This never fires against this generator's own output
    today; it fires the day that whitelist grows without a matching DirectQuery check.

    `ERROR` means not emitted, so an offending column is removed, along with every relationship
    that joins on it -- a relationship to a column that is not there would fail to load. Anything
    else that still names the column is caught by `verify_emitted_references` (`PBIGEN015`),
    which runs later.
    """
    diagnostics: list[Diagnostic] = []
    tables: list[Table] = []
    dropped: set[tuple[str, str]] = set()

    for table in model.tables:
        kept: list[Column] = []
        for column in table.columns:
            if not column.is_calculated:
                kept.append(column)
                continue
            used = set(DAX_FUNCTION_CALL.findall(mask_literals(column.dax_expression)))
            illegal = used - DIRECTQUERY_SAFE_CALCULATED_COLUMN_FUNCTIONS
            if not illegal:
                kept.append(column)
            else:
                dropped.add((table.name.casefold(), column.name.casefold()))
                diagnostics.append(
                    Diagnostic(
                        code=Code.DIRECTQUERY_ILLEGAL_CALCULATED_COLUMN,
                        severity=Severity.ERROR,
                        subject=f"{table.name}.{column.name}",
                        message=(
                            f"calculated column uses {', '.join(sorted(illegal))}, which is not "
                            "on the calculated-column whitelist this generator is allowed to emit"
                        ),
                        detail=column.dax_expression,
                        remedy=(
                            "confirm the function against current DirectQuery calculated-column "
                            "guidance and add it to DIRECTQUERY_SAFE_CALCULATED_COLUMN_FUNCTIONS "
                            "and translate.column_dax.EMITTED_COLUMN_DAX_FUNCTIONS together"
                        ),
                    )
                )
        tables.append(table.with_columns(kept) if len(kept) != len(table.columns) else table)

    if not dropped:
        return model.add_diagnostics(diagnostics)
    relationships = [
        relationship
        for relationship in model.relationships
        if (relationship.from_table.casefold(), relationship.from_column.casefold()) not in dropped
        and (relationship.to_table.casefold(), relationship.to_column.casefold()) not in dropped
    ]
    return model.with_tables(tables).with_relationships(relationships).add_diagnostics(diagnostics)


def _embeds_a_computation(table: Table, column: Column | None) -> bool:
    """Whether joining on `column` embeds a computation into every generated source query.

    A DAX calculated column always does -- that is the surrogate-key shape this pass exists to
    report. A SQL-side column does only if its expression is an actual computation: a *bare
    rename* (`DIMENSION pick.LOCATION_CD AS PICK_LOCATION_CD_DIM`) is `is_computed` because its
    expression differs from its name, but it serialises to `"LOCATION_CD" AS
    "PICK_LOCATION_CD_DIM"` -- a plain projection the warehouse can still index. Reporting a
    DirectQuery penalty for a rename would be a false positive, and semantic views rename keys
    routinely because member names must be unique view-wide.
    """
    if column is None:
        return False
    if column.is_calculated:
        return True
    if not column.is_computed:
        return False
    return resolve_bare_reference(column.expression, column.name, home_table=table.name) is None


def flag_calculated_relationship_columns(model: Model) -> Model:
    """Advise (never block) when a DirectQuery/Dual relationship joins on a computed column.

    Per Microsoft's DirectQuery guidance: a relationship on a calculated column embeds that
    calculation into every generated source query and commonly prevents index use. This
    generator's composite-key surrogates are exactly this shape, so this fires for them by
    design -- `synthesise_composite_keys` already tells the user *why* the column exists; this
    pass tells them the DirectQuery performance cost of it existing.

    A bare rename is deliberately *not* flagged; see `_embeds_a_computation`.
    """
    diagnostics: list[Diagnostic] = []
    for rel in model.relationships:
        if not rel.is_active:
            continue
        from_table = model.table(rel.from_table)
        to_table = model.table(rel.to_table)
        if from_table is None or to_table is None:
            continue
        both_import = (
            from_table.storage_mode is StorageMode.IMPORT
            and to_table.storage_mode is StorageMode.IMPORT
        )
        if both_import:
            continue

        from_col = from_table.column(rel.from_column)
        to_col = to_table.column(rel.to_column)
        computed_side = None
        if _embeds_a_computation(from_table, from_col):
            computed_side = (from_table.name, rel.from_column)
        elif _embeds_a_computation(to_table, to_col):
            computed_side = (to_table.name, rel.to_column)
        if computed_side is None:
            continue

        diagnostics.append(
            Diagnostic(
                code=Code.DIRECTQUERY_CALCULATED_RELATIONSHIP_COLUMN,
                severity=Severity.WARNING,
                subject=f"{rel.from_table} -> {rel.to_table}",
                message=(
                    f"this relationship joins on {computed_side[0]}.{computed_side[1]}, a "
                    "computed column; under DirectQuery the join expression is embedded into "
                    "every generated source query and commonly prevents index use"
                ),
                remedy=(
                    "materialise the joined value as a real column in the base table if this "
                    "relationship is on a performance-sensitive path"
                ),
            )
        )
    return model.add_diagnostics(diagnostics)


def apply_storage_pass(model: Model, mode: StorageChoice = StorageMode.DIRECT_QUERY) -> Model:
    """Run the storage-mode pass in the one correct order: assign, then gate."""
    model = assign_storage_mode(model, mode)
    model = enforce_directquery_dax_legality(model)
    model = enforce_calculated_column_dax_legality(model)
    return flag_calculated_relationship_columns(model)


__all__ = [
    "COMPOSITE",
    "DIRECTQUERY_SAFE_CALCULATED_COLUMN_FUNCTIONS",
    "DIRECTQUERY_SAFE_DAX_FUNCTIONS",
    "IMPORT_ONLY_DAX_FUNCTIONS",
    "STORAGE_CHOICES",
    "StorageChoice",
    "apply_storage_pass",
    "assign_storage_mode",
    "check_limited_relationships",
    "dimension_tables",
    "enforce_calculated_column_dax_legality",
    "enforce_directquery_dax_legality",
    "flag_calculated_relationship_columns",
    "parse_storage_choice",
]
