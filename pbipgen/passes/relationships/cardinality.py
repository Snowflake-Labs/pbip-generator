# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Cardinality inference.

`DESCRIBE SEMANTIC VIEW` reports no cardinality, so it is inferred from `PRIMARY_KEY` -- and
where no key is declared, the assumption is stated as a warning rather than made silently.
"""

from __future__ import annotations

from dataclasses import replace

from pbipgen.diagnostics import Code, Diagnostic, Severity
from pbipgen.ir import Model, Relationship


def infer_cardinality(model: Model) -> Model:
    """Set each relationship's `to_cardinality` from the target table's primary or unique keys.

    `DESCRIBE SEMANTIC VIEW` reports no cardinality. Where the referenced column set *is* the
    referenced table's declared primary key, one-side uniqueness is guaranteed and the
    relationship is many-to-one. Where it is not, Power BI will reject a one-side that turns
    out non-unique at refresh time with an error that names the column but not the cause, so
    say so up front.
    """
    new_relationships: list[Relationship] = []
    diagnostics: list[Diagnostic] = []

    for rel in model.relationships:
        target = model.table(rel.to_table)
        if target is None:  # pragma: no cover
            new_relationships.append(rel)
            continue

        ref_columns = rel.ref_columns or (rel.to_column,)
        pk = tuple(c.casefold() for c in target.primary_key)
        refs = {c.casefold() for c in ref_columns}
        # An OSSIE `unique_keys` entry guarantees one-side uniqueness exactly as the primary
        # key does; Snowflake input never sets them.
        keys = [set(pk)] if pk else []
        keys.extend({c.casefold() for c in key} for key in target.unique_keys)

        if any(refs == key for key in keys):
            new_relationships.append(replace(rel, to_cardinality="one"))
            continue

        if keys:
            declared = [", ".join(target.primary_key)] if pk else []
            declared.extend(", ".join(key) for key in target.unique_keys)
            described = (
                f"its declared primary key ({declared[0]})"
                if pk and not target.unique_keys
                else "any of its declared keys (" + "; ".join(declared) + ")"
            )
            diagnostics.append(
                Diagnostic(
                    code=Code.MISSING_PRIMARY_KEY,
                    severity=Severity.WARNING,
                    subject=f"{rel.from_table} -> {rel.to_table}",
                    message=(
                        f"relationship references ({', '.join(ref_columns)}) on {rel.to_table}, "
                        f"which is not {described}. "
                        "One-side uniqueness is assumed; if it does not hold, Power BI will "
                        "fail the refresh"
                    ),
                    remedy=(
                        f"declare ({', '.join(ref_columns)}) unique on {rel.to_table}, or point "
                        "the relationship at the primary key"
                    ),
                )
            )
        new_relationships.append(replace(rel, to_cardinality="one"))

    return model.with_relationships(new_relationships).add_diagnostics(diagnostics)
