# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""IR -> TMDL text.

TMDL is plain UTF-8 text, one object type per concern (`quote_name`, `property_line`,
`boolean_property`, `expression_block`, `description_block`, `annotation`), then emitters that
assemble those primitives into the five files a PBIP semantic model needs. The primitives are
built and tested first, because a wrong quoting or indentation rule here corrupts every file
that uses it -- a lesson repeated from `serialize/mquery.py`'s SQL-quoting bugs, just at the
TMDL-grammar layer instead.

## Indentation

Every line in every file uses **tabs**, never spaces, for leading whitespace. An object's own
properties sit one tab deeper than its declaration line; a multi-line expression inside one of
those properties sits one tab deeper still. `expression_block` is the one primitive that knows
about this nesting, because it is the one primitive whose content the two encoding-mangling
edge cases (trailing whitespace, blank-line-with-whitespace) can actually break.

## Encoding

Every emitted string here is pure `\\n`; `serialize/pbip.py` is where line-ending conversion
happens, per-file, driven by `tests/data/canonical/PINS.md` -- TMDL files are one of the groups that
stay bare `\\n` even after that conversion (see `pbip.py`'s per-file table), so no primitive in
this module has to reason about `\\r\\n` at all.

## Pins

`COMPATIBILITY_LEVEL = 1702` and `database.tmdl`'s `id`/`compatibilityMode` fields come from
`te init --serialization pbip` (Tabular Editor 3 CLI), captured and pinned in
`tests/data/canonical/te_init_pbip_1702/` -- not from documentation, which does not state a current
compatibility level. The earlier prototype pinned `1567`; that is now stale and this
project's format-pinning gate exists specifically so a future Fabric/TOM bump gets caught by
`tests/unit/test_canonical_pins.py` rather than silently drifting.

Both pins are now independently confirmed against Power BI Desktop's own binaries, not only
against `te`'s capture: `1702` is a real, currently-valid, non-preview compatibility level in
the analysis-services client library Desktop ships (one increment above that library's own
hardcoded default, and well inside its supported range), and `powerBI_V3` is the highest of an
exposed 3-value `powerBI_V1`/`V2`/`V3` data-source-version enum in Desktop's own TMDL editor
component -- so both were an independently-arrived-at current default, not a value that merely
happened to work.
"""

from __future__ import annotations

import re

from pbipgen.connection import ConnectionTarget
from pbipgen.genctx import GenerationContext
from pbipgen.ir import Column, Hierarchy, Measure, Model, Relationship, SummarizeBy, Table
from pbipgen.serialize.mquery import navigation_expression_text, partition_expression_text
from pbipgen.translate.typemap import get_format_string, snowflake_to_pbi_type

# --- pins, verified live against `te init --serialization pbip` -----------

COMPATIBILITY_LEVEL = 1702
DATABASE_ID = "SemanticModel"
COMPATIBILITY_MODE = "powerBI"
DATA_SOURCE_VERSION = "powerBI_V3"

# ---------------------------------------------------------------------------
# Grammar primitives
# ---------------------------------------------------------------------------

# A bare TMDL name may not contain a dot, an equals sign, a colon, a quote or whitespace -- any
# of those collide with the grammar's own delimiters.
_NAME_NEEDS_QUOTING = re.compile(r"[.=:'\s]")


def quote_name(name: str) -> str:
    """Single-quote a TMDL object name if it needs it; double an embedded quote."""
    if _NAME_NEEDS_QUOTING.search(name):
        escaped = name.replace("'", "''")
        return f"'{escaped}'"
    return name


def property_line(key: str, value: str) -> str:
    """`key: value`, unindented. Double-quote a value with leading/trailing whitespace."""
    if value != value.strip():
        escaped = value.replace('"', '""')
        return f'{key}: "{escaped}"'
    return f"{key}: {value}"


def boolean_property(name: str) -> str:
    """The bare-keyword shorthand TMDL uses for a true boolean, unindented.

    Callers only emit this when the value is true; TMDL has no `name: false` form for these
    properties -- omission *is* false.
    """
    return name


def expression_block(text: str, depth: int) -> str:
    """`= <text>`, unindented at the front, for appending after a declaration or property key.

    A single-line expression stays inline: `= SUM(...)`. A multi-line expression is indented
    one tab deeper than the property that introduces it (`depth`), each line prefixed. If any
    line has trailing whitespace, or is blank-but-not-empty, plain indentation would let TMDL
    trim or misread the intended content, so the whole block falls back to a triple-backtick
    fence, which TMDL treats as a scalar with no reinterpretation.
    """
    lines = text.split("\n")
    indent = "\t" * depth
    if len(lines) == 1:
        return f"= {text}"

    mangled = any(line != line.rstrip() for line in lines)
    if mangled:
        fenced = "\n".join(f"{indent}{line}" for line in lines)
        return f"=\n{indent}```\n{fenced}\n{indent}```"

    body = "\n".join(f"{indent}{line}" for line in lines)
    return f"=\n{body}"


def description_block(text: str) -> str:
    """`///`-prefixed lines above a declaration, unindented; no blank line to the declaration."""
    return "\n".join(f"/// {line}" if line else "///" for line in text.split("\n"))


def annotation(name: str, value: str, depth: int = 0) -> str:
    """`annotation name = value`, unindented at the front.

    Shares `expression_block`'s multi-line/whitespace handling: an annotation value can be
    arbitrary carried-over source text (see `PBIGEN_SourceExpression`), not just a short label.
    """
    return f"annotation {name} {expression_block(value, depth)}"


# ---------------------------------------------------------------------------
# database.tmdl / model.tmdl
# ---------------------------------------------------------------------------


def render_database(model_name: str) -> str:
    """`database.tmdl`, matching `te init`'s captured shape exactly.

    `id: SemanticModel` is a literal constant, not derived from `model_name` -- verified
    against two independent `te init` captures under different project names, where the `id`
    line never varied while the `database <name>` line did.
    """
    lines = [
        f"database {quote_name(model_name)}",
        "\t" + property_line("id", DATABASE_ID),
        "\t" + property_line("compatibilityLevel", str(COMPATIBILITY_LEVEL)),
        "\t" + property_line("compatibilityMode", COMPATIBILITY_MODE),
        "",
    ]
    return "\n".join(lines) + "\n"


def render_model(model: Model, ctx: GenerationContext) -> str:
    """`model.tmdl`: culture, then `ref table` lines, then `ref cultureInfo` if there is one.

    The `ref table` lines are not cosmetic: `ref` is how TMDL pins collection ordering across a
    TOM round-trip, and it is what stops Desktop/Fabric reordering our tables and producing a
    whole-file diff on first save.

    Deliberately emits no `annotation` lines at all -- as of 2026-08-21 Fabric's AMO server
    rejects `Add()`/`Update(ExpandFull)` for any model carrying a custom annotation on *any*
    object (Model, Measure, or Expression alike), live-tested and isolated down to this exact
    construct. This is confirmed to be a Fabric-side policy, not an undocumented client-side
    restriction: the TOM client object model Desktop ships validates only an annotation's
    *name* against identifier syntax -- its `Value` has no length limit, no schema check and no
    reserved-prefix rejection in that client library, for any TOM object type. Nothing in the
    client model would reject what Fabric's AMO server rejects, so the workaround here
    (never emit one) is correctly aimed at a server-side constraint this project cannot inspect
    or work around any other way. This includes `te init`'s own `annotation __TEdtr = 1`
    authoring marker, which was already deliberately omitted before this service-side regression for
    an unrelated reason (see `tests/data/canonical/PINS.md`).
    """
    lines = [
        "model Model",
        "\t" + property_line("culture", model.culture),
        "\t" + property_line("defaultPowerBIDataSourceVersion", DATA_SOURCE_VERSION),
        "\t" + property_line("sourceQueryCulture", model.culture),
        "",
    ]
    lines.extend(f"ref table {quote_name(t.name)}" for t in model.tables)
    # Only when `serialize/culture.py` writes the part: a dangling `ref` fails to deserialize.
    from pbipgen.serialize.culture import has_linguistic_metadata

    if has_linguistic_metadata(model):
        lines.append(f"ref cultureInfo {quote_name(model.culture)}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# relationships.tmdl
# ---------------------------------------------------------------------------


def _qualified_column(table: str, column: str) -> str:
    return f"{quote_name(table)}.{quote_name(column)}"


def render_relationship(rel: Relationship, ctx: GenerationContext) -> str:
    lines = [
        f"relationship {ctx.uuid_for(f'model/relationship/{rel.id}')}",
        "\t" + property_line("fromColumn", _qualified_column(rel.from_table, rel.from_column)),
        "\t" + property_line("toColumn", _qualified_column(rel.to_table, rel.to_column)),
    ]
    if rel.to_cardinality != "one":
        lines.append("\t" + property_line("toCardinality", rel.to_cardinality))
    if rel.cross_filtering_behavior != "oneDirection":
        lines.append("\t" + property_line("crossFilteringBehavior", rel.cross_filtering_behavior))
    if not rel.is_active:
        lines.append("\t" + property_line("isActive", "false"))
    return "\n".join(lines)


def render_relationships(model: Model, ctx: GenerationContext) -> str:
    blocks = [render_relationship(r, ctx) for r in model.relationships]
    return "\n\n".join(blocks) + "\n" if blocks else ""


# ---------------------------------------------------------------------------
# tables/<name>.tmdl
# ---------------------------------------------------------------------------


def _summarize_by(column: Column) -> str:
    if column.summarize_by is not None:
        return column.summarize_by.value
    return SummarizeBy.NONE.value


def render_column(ctx: GenerationContext, table: Table, column: Column) -> str:
    lines = []
    if column.comment:
        lines.append(description_block(column.comment))
    lines.append(f"column {quote_name(column.name)}")
    lines.append("\t" + property_line("dataType", snowflake_to_pbi_type(column.data_type)))
    fmt = column.format_string or get_format_string(column.data_type)
    if fmt:
        lines.append("\t" + property_line("formatString", fmt))
    if column.is_hidden:
        lines.append("\t" + boolean_property("isHidden"))
        # Verified live against Tabular Editor 3's BPA ("Set IsAvailableInMDX to false on
        # hidden columns"): a hidden column has no reason to be queryable in MDX, and leaving
        # the default true wastes attribute-hierarchy memory for no benefit.
        lines.append("\t" + property_line("isAvailableInMDX", "false"))
    if table.is_date_table and _is_date_key(table, column):
        lines.append("\t" + boolean_property("isKey"))
    lineage_path = f"model/table/{table.name}/column/{column.name}"
    lines.append("\t" + property_line("lineageTag", ctx.uuid_for(lineage_path)))
    if column.display_folder:
        lines.append("\t" + property_line("displayFolder", column.display_folder))
    lines.append("\t" + property_line("summarizeBy", _summarize_by(column)))
    if column.is_calculated:
        # No `sourceColumn` -- a calculated column has no partition-sourced value at all; its
        # value comes entirely from `expression`, evaluated in DAX row context.
        lines.append("\t" + property_line("type", "calculated"))
        lines.append("\t" + f"expression {expression_block(column.dax_expression, 2)}")
    else:
        lines.append("\t" + property_line("sourceColumn", column.name))
    if column.sort_by_column:
        lines.append("\t" + property_line("sortByColumn", quote_name(column.sort_by_column)))
    return "\n".join(lines)


def render_measure(ctx: GenerationContext, table: Table, measure: Measure) -> str:
    lines = []
    if measure.description:
        lines.append(description_block(measure.description))
    lines.append(f"measure {quote_name(measure.name)} {expression_block(measure.dax, 2)}")
    lineage_path = f"model/table/{table.name}/measure/{measure.name}"
    lines.append("\t" + property_line("lineageTag", ctx.uuid_for(lineage_path)))
    if measure.display_folder:
        lines.append("\t" + property_line("displayFolder", measure.display_folder))
    if measure.format_string:
        lines.append("\t" + property_line("formatString", measure.format_string))
    if measure.is_private:
        # Emitted only because a public measure depends on it; see `passes/measures.py`.
        lines.append("\t" + boolean_property("isHidden"))
    return "\n".join(lines)


def _is_date_key(table: Table, column: Column) -> bool:
    return len(table.primary_key) == 1 and table.primary_key[0].casefold() == column.name.casefold()


def render_hierarchy(ctx: GenerationContext, table: Table, hierarchy: Hierarchy) -> str:
    path = f"model/table/{table.name}/hierarchy/{hierarchy.name}"
    lines = [
        f"hierarchy {quote_name(hierarchy.name)}",
        "\t" + property_line("lineageTag", ctx.uuid_for(path)),
    ]
    for level in hierarchy.levels:
        lines.append("")
        lines.append(f"\tlevel {quote_name(level)}")
        lines.append("\t\t" + property_line("lineageTag", ctx.uuid_for(f"{path}/level/{level}")))
        lines.append("\t\t" + property_line("column", quote_name(level)))
    return "\n".join(lines)


def render_partition(ctx: GenerationContext, table: Table, target: ConnectionTarget) -> str:
    if table.uses_native_query:
        expr = partition_expression_text(table, target)
    else:
        expr = navigation_expression_text(table, target)
    lines = [
        f"partition {quote_name(table.name)} = m",
        "\t" + property_line("mode", table.storage_mode.value),
        "\t" + f"source {expression_block(expr, 2)}",
    ]
    return "\n".join(lines)


def render_table(ctx: GenerationContext, table: Table, target: ConnectionTarget) -> str:
    """One `tables/<name>.tmdl` file's full text."""
    lines = []
    if table.comment:
        lines.append(description_block(table.comment))
    lines.append(f"table {quote_name(table.name)}")
    lines.append("\t" + property_line("lineageTag", ctx.uuid_for(f"model/table/{table.name}")))
    if table.is_date_table:
        lines.append("\t" + property_line("dataCategory", "Time"))
    lines.append("")

    for column in table.columns:
        lines.append("\t" + render_column(ctx, table, column).replace("\n", "\n\t"))
        lines.append("")

    for measure in table.measures:
        lines.append("\t" + render_measure(ctx, table, measure).replace("\n", "\n\t"))
        lines.append("")

    for hierarchy in table.hierarchies:
        lines.append("\t" + render_hierarchy(ctx, table, hierarchy).replace("\n", "\n\t"))
        lines.append("")

    lines.append("\t" + render_partition(ctx, table, target).replace("\n", "\n\t"))

    return "\n".join(lines) + "\n"


def render_tables(model: Model, ctx: GenerationContext, target: ConnectionTarget) -> dict[str, str]:
    """`{table name: file text}` for every table, one file per table."""
    return {table.name: render_table(ctx, table, target) for table in model.tables}


__all__ = [
    "COMPATIBILITY_LEVEL",
    "COMPATIBILITY_MODE",
    "DATABASE_ID",
    "DATA_SOURCE_VERSION",
    "annotation",
    "boolean_property",
    "description_block",
    "expression_block",
    "property_line",
    "quote_name",
    "render_column",
    "render_database",
    "render_hierarchy",
    "render_measure",
    "render_model",
    "render_partition",
    "render_relationship",
    "render_relationships",
    "render_table",
    "render_tables",
]
