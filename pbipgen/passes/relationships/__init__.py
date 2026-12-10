# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Relationship refinement.

`detect_ambiguous_paths`, `detect_role_playing_dimensions` and the PBI relationship shape are
ported from an earlier prototype (itself ported from an earlier
`pbi_helpers/pbit_builder.py`), unchanged. The composite-key synthesis and cardinality
inference are the part that actually earns this module's existence: the semantic view reports
neither.

Three things Power BI enforces that a semantic view does not, and that therefore have to be
resolved here rather than left to Desktop:

1. **No composite relationships.** A multi-column foreign key must be reduced to one column on
   each side, so a surrogate key is synthesised on both tables.
2. **At most one active path between any two tables.** A diamond loads as an error, so all but
   the shortest path is deactivated.
3. **A one-side must be unique.** The semantic view reports no cardinality, so it is inferred
   from `PRIMARY_KEY` -- and where no key is declared, the assumption is stated as a warning
   rather than made silently.

Split into one submodule per concern (`composite_keys`, `cardinality`, `role_playing`, `paths`,
`reporting`); this file re-exports the package's public surface and holds the two functions that
tie the submodules together.
"""

from __future__ import annotations

from collections.abc import Sequence

from pbipgen.ir import Model

from .cardinality import infer_cardinality
from .composite_keys import (
    COMPOSITE_KEY_PREFIX,
    COMPOSITE_KEY_SEPARATOR_SQL,
    synthesise_composite_keys,
)
from .paths import MAX_PATH_DEPTH, detect_ambiguous_paths, resolve_ambiguous_paths
from .reporting import drop_self_relationships, report_columnless_tables, report_disconnected_tables
from .role_playing import detect_role_playing_dimensions, duplicate_role_playing_dimensions


def refine_relationships(model: Model, *, duplicate_role_playing: Sequence[str] = ()) -> Model:
    """Run every relationship pass, in the one order that is correct.

    Composite reduction must precede cardinality inference (it changes which columns the
    relationship references) and both must precede ambiguity resolution (which counts paths).
    Role-playing duplication (opt-in, `duplicate_role_playing` table globs) goes between them:
    the copies take over relationships that resolution would otherwise deactivate.
    """
    model = drop_self_relationships(model)
    model = synthesise_composite_keys(model)
    model = infer_cardinality(model)
    model = duplicate_role_playing_dimensions(model, duplicate_role_playing)
    model = resolve_ambiguous_paths(model)
    model = report_disconnected_tables(model)
    # After key synthesis, so a table whose only column is a synthesised key is still reported.
    return report_columnless_tables(model)


def to_pbi_relationships(model: Model) -> list[dict[str, object]]:
    """Emit the TMSL/TMDL relationship objects, with `toCardinality` explicit."""
    out: list[dict[str, object]] = []
    for rel in model.relationships:
        out.append(
            {
                "name": rel.name,
                "fromTable": rel.from_table,
                "fromColumn": rel.from_column,
                "toTable": rel.to_table,
                "toColumn": rel.to_column,
                "crossFilteringBehavior": rel.cross_filtering_behavior,
                "toCardinality": rel.to_cardinality,
                "isActive": rel.is_active,
            }
        )
    return out


__all__ = [
    "COMPOSITE_KEY_PREFIX",
    "COMPOSITE_KEY_SEPARATOR_SQL",
    "MAX_PATH_DEPTH",
    "detect_ambiguous_paths",
    "detect_role_playing_dimensions",
    "drop_self_relationships",
    "duplicate_role_playing_dimensions",
    "infer_cardinality",
    "refine_relationships",
    "report_columnless_tables",
    "report_disconnected_tables",
    "resolve_ambiguous_paths",
    "synthesise_composite_keys",
    "to_pbi_relationships",
]
