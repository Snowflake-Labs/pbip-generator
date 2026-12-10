# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Disconnected/self-referencing/columnless table diagnostics.

These are structural warnings about the relationship graph, distinct from the composite-key and
cardinality passes: they flag shapes that are legal but likely to surprise whoever opens the
report.
"""

from __future__ import annotations

from pbipgen.diagnostics import Code, Diagnostic, Severity
from pbipgen.ir import Model, Relationship


def report_disconnected_tables(model: Model) -> Model:
    """Warn about tables no relationship touches.

    A disconnected table is not an error -- it may be deliberate -- but in a report it produces
    visuals that ignore every slicer, which reads as a data bug rather than a modelling one.
    The 912-row corpus view has 6 tables and 3 relationships, so this fires there.
    """
    connected: set[str] = set()
    for rel in model.relationships:
        connected.add(rel.from_table.casefold())
        connected.add(rel.to_table.casefold())

    if len(model.tables) < 2:
        return model

    diagnostics = [
        Diagnostic(
            code=Code.DISCONNECTED_TABLE,
            severity=Severity.WARNING,
            subject=table.name,
            message=(
                "no relationship connects this table to the rest of the model, so visuals "
                "built on it will not respond to slicers on other tables"
            ),
            remedy="add a RELATIONSHIP to the semantic view, or drop the table from the model",
        )
        for table in model.tables
        if table.name.casefold() not in connected
    ]
    return model.add_diagnostics(diagnostics)


def drop_self_relationships(model: Model) -> Model:
    """Remove relationships whose two sides are the same table.

    Power BI rejects a self-referencing relationship outright. Reported rather than skipped
    silently, because a silently missing hierarchy join looks like a data problem to whoever
    opens the report.
    """
    kept: list[Relationship] = []
    diagnostics: list[Diagnostic] = []
    for rel in model.relationships:
        if rel.from_table.casefold() == rel.to_table.casefold():
            diagnostics.append(
                Diagnostic(
                    code=Code.SELF_RELATIONSHIP_DROPPED,
                    severity=Severity.WARNING,
                    subject=rel.from_table,
                    message=(
                        "self-referencing relationship dropped; Power BI does not permit a "
                        "relationship from a table to itself"
                    ),
                    detail=(
                        f"{rel.from_table}[{rel.from_column}] -> {rel.to_table}[{rel.to_column}]"
                    ),
                    remedy="model the hierarchy with a PATH() calculated column in Power BI",
                )
            )
            continue
        kept.append(rel)
    if not diagnostics:
        return model
    return model.with_relationships(kept).add_diagnostics(diagnostics)


def report_columnless_tables(model: Model) -> Model:
    """Warn about a table with no user-visible columns.

    `PEOPLE` in the acceptance-case view is exactly this: a logical table with a declared
    PRIMARY_KEY and not a single DIMENSION or FACT. It is still worth emitting, because the
    relationship through it makes the join graph correct, but a table that shows nothing in
    the field list looks like the generator lost something.
    """
    diagnostics = [
        Diagnostic(
            code=Code.TABLE_WITHOUT_VISIBLE_COLUMNS,
            severity=Severity.WARNING,
            subject=table.name,
            message=(
                "this logical table declares no dimensions or facts, so it contributes no "
                "visible columns to the report; only its hidden join key is projected"
            ),
            remedy="declare DIMENSIONs on the logical table in the semantic view",
        )
        for table in model.tables
        if not any(not c.is_hidden for c in table.columns)
    ]
    return model.add_diagnostics(diagnostics)
