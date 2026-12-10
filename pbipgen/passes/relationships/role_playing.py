# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Role-playing dimensions: detection, and opt-in duplication.

A dimension a fact table joins more than once (ORDER_DATE and SHIP_DATE both into DATE_DIM) is
one table with several relationships from the same table, and Power BI allows only one of them
to be active. By default the rest are deactivated (`paths.py`, PBIGEN043) and reached with
USERELATIONSHIP, which keeps the model as small as the semantic view.

When the overlay asks for it (`role_playing.duplicate`), each further role instead gets its own
copy of the dimension, `<DIM> (<role>)`, with an active relationship of its own, so a report can
slice by both dates at once without writing DAX. The copy selects the same base object and has
the same columns, which is why it is exact: it is the same join, against a second instance of the
same rows. It carries no measures (they stay on the original, whose filter context they were
written for) and none of the dimension's own outgoing relationships, since copying those would
give the fact two paths to the outer table and recreate the ambiguity being removed.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace
from fnmatch import fnmatchcase

from pbipgen.diagnostics import Code, Diagnostic, Severity
from pbipgen.ir import Model, Relationship, Table


def detect_role_playing_dimensions(relationships: Sequence[Relationship]) -> dict[str, list[str]]:
    """Dimension tables referenced by more than one table.

    Returns a dict mapping the dimension's name to the tables referencing it, e.g.
    `{"NATION": ["CUSTOMER", "SUPPLIER"]}`.
    """
    dimension_refs: dict[str, list[str]] = defaultdict(list)
    for rel in relationships:
        dimension_refs[rel.to_table].append(rel.from_table)
    return {dim: refs for dim, refs in dimension_refs.items() if len(refs) > 1}


def _role(rel: Relationship) -> str:
    return "_".join(rel.source_columns) if rel.source_columns else rel.from_column


def duplicate_role_playing_dimensions(model: Model, patterns: Sequence[str]) -> Model:
    """Give every role but the first of each matched dimension its own copy (PBIGEN044).

    "First" is the relationship `paths.py` would keep active -- the lowest `id` of the pair --
    so the original dimension keeps the same relationship it has without the overlay. Run after
    composite-key synthesis (a role's relationship must already be single-column) and before
    path resolution (which then finds nothing left to deactivate between the pair).
    """
    if not patterns:
        return model
    by_pair: dict[tuple[str, str], list[Relationship]] = defaultdict(list)
    for rel in model.relationships:
        if rel.from_table != rel.to_table and any(
            fnmatchcase(rel.to_table.casefold(), p.casefold()) for p in patterns
        ):
            by_pair[(rel.from_table, rel.to_table)].append(rel)
    names = {t.name.casefold() for t in model.tables}
    moved: dict[str, Relationship] = {}
    copies: list[Table] = []
    diagnostics: list[Diagnostic] = []
    for (from_table, dim_name), rels in sorted(by_pair.items()):
        if len(rels) < 2:
            continue
        dim = model.table(dim_name)
        if dim is None:
            continue
        for rel in sorted(rels, key=lambda r: r.id)[1:]:
            name = f"{dim_name} ({_role(rel)})"
            suffix = 2
            while name.casefold() in names:
                name = f"{dim_name} ({_role(rel)} {suffix})"
                suffix += 1
            names.add(name.casefold())
            copies.append(replace(dim, name=name, measures=(), hierarchies=(), synonyms=()))
            moved[rel.id] = replace(rel, to_table=name, is_active=True)
            diagnostics.append(
                Diagnostic(
                    code=Code.ROLE_PLAYING_DIMENSION_DUPLICATED,
                    severity=Severity.INFO,
                    subject=f"{from_table} -> {dim_name}",
                    message=(
                        f"{from_table} joins {dim_name} more than once; the role through "
                        f"{_role(rel)} gets its own copy, table {name!r}, with an active "
                        "relationship, as role_playing.duplicate asks"
                    ),
                    remedy=(
                        f"the copy has {dim_name}'s columns but none of its measures or its "
                        "own relationships; drop the dimension from role_playing.duplicate "
                        "to use one table with USERELATIONSHIP instead"
                    ),
                )
            )
    if not copies:
        return model
    relationships = [moved.get(r.id, r) for r in model.relationships]
    return (
        model.with_tables([*model.tables, *copies])
        .with_relationships(relationships)
        .add_diagnostics(diagnostics)
    )
