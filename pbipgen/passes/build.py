# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""The one correct order to run the model passes in."""

from __future__ import annotations

from pbipgen.config import (
    Overlay,
    apply_home_tables,
    apply_model_hints,
    apply_relationship_activity,
    apply_storage,
    check_references,
)
from pbipgen.extraction import Extraction
from pbipgen.ir import Model, StorageMode
from pbipgen.passes.directquery_pushdown import push_directquery_multiplications
from pbipgen.passes.facts import generate_fact_measures
from pbipgen.passes.formats import apply_formats
from pbipgen.passes.materialise_non_equi import materialise_non_equi_joins
from pbipgen.passes.measures import build_measures
from pbipgen.passes.metadata import apply_metadata
from pbipgen.passes.navigation import classify_navigation
from pbipgen.passes.projection import project_undeclared_references
from pbipgen.passes.references import verify_emitted_references
from pbipgen.passes.relationships import refine_relationships
from pbipgen.passes.storage import (
    StorageChoice,
    assign_storage_mode,
    check_limited_relationships,
    enforce_calculated_column_dax_legality,
    enforce_directquery_dax_legality,
    flag_calculated_relationship_columns,
)
from pbipgen.passes.typecheck import report_unknown_data_types


def build(
    extraction: Extraction,
    *,
    storage_mode: StorageChoice = StorageMode.DIRECT_QUERY,
    allow_approximate: bool = False,
    overlay: Overlay | None = None,
    materialise_non_equi: bool = False,
) -> Model:
    """Refine a raw extraction into a model ready for serialization.

    Ordering constraints, each of which caused a bug when violated:

    * relationships before measures -- composite-key synthesis adds hidden columns, and the
      translator resolves column references against the table's final column list;
    * projection before measures, for the same reason: metrics routinely reference base-table
      columns the semantic view never declared, and those have to exist as columns before the
      translator will resolve them;
    * the overlay's per-table storage overrides immediately after the model-wide assignment,
      so every pass that reads a table's storage mode sees the final one;
    * storage-mode *assignment* before `push_directquery_multiplications` and before measures --
      the pushdown pass needs each table's final storage mode to decide whether a metric's `*`
      is DirectQuery's problem to dodge, and it has to rewrite metric SQL before `build_measures`
      ever translates it;
    * the DirectQuery-multiplication pushdown before measures, for the same reason projection
      is: it adds a hidden column the translator must be able to resolve, and it rewrites the
      metric SQL that `build_measures` is about to translate. The pushdown pass returns its
      rewritten metrics rather than mutating `extraction.metrics` in place (ARCH-2), so this
      ordering is now enforced by data flow -- passing the wrong metrics list to `build_measures`
      is a variable-name bug, not a silent side-channel;
    * declared metrics before generated ones -- `generate_fact_measures` only fires on tables
      that ended up with no measures, so it has to see the real ones first;
    * navigation classification after relationships/projection/pushdown *and after measures*,
      for the same reason as projection above: it needs the synthesised surrogate keys and
      undeclared/pushed-down base columns already in place before it can decide whether a
      table's remaining columns are all navigable -- and `build_measures` itself pushes
      untranslatable row expressions down into computed columns (`passes/pushdown.py`), which
      keep their table on a native query;
    * the storage-mode *legality gates* last -- `enforce_directquery_dax_legality` inspects
      final measure DAX, `enforce_calculated_column_dax_legality` inspects the DAX
      `classify_navigation` just emitted, and `flag_calculated_relationship_columns` inspects
      final relationship/column shape, so all three must run after every column and measure
      exists;
    * folders, hierarchies and date tables (`apply_metadata`) after the gates, for the same
      reason: a folder is chosen from a measure's final DAX, and a hierarchy level must be a
      column that survived; a refused measure must not leave behind a folder for nothing;
    * format strings (`apply_formats`) likewise, since a percent or a count is read from the
      final DAX's shape;
    * reference verification last of all -- `verify_emitted_references` resolves `'T'[C]` against
      the *final* column and measure lists, so it must follow every pass that can add or remove
      one, including the legality gates immediately above it, which themselves drop measures.
      Running it any earlier would resolve against a list that is still going to shrink, which is
      the precise bug it exists to catch;
    * the overlay's reference check after that, against the same final lists: an overlay entry
      that names an object a gate refused is as much a typo-shaped no-op as a misspelling.
    """
    base_model = extraction.model
    if overlay is not None:
        base_model = apply_model_hints(base_model, overlay)
    if materialise_non_equi and storage_mode is StorageMode.IMPORT and extraction.non_equi_joins:
        base_model = materialise_non_equi_joins(base_model, extraction.non_equi_joins)
    model = refine_relationships(
        base_model,
        duplicate_role_playing=overlay.duplicate_role_playing if overlay is not None else (),
    )
    model = project_undeclared_references(model, extraction.metrics)
    model = assign_storage_mode(model, storage_mode)
    if overlay is not None:
        model = apply_storage(model, overlay)
        model = check_limited_relationships(
            model, allowed=overlay.allow_limited_relationships, source=overlay.source
        )
    extracted_metrics = extraction.metrics
    if overlay is not None:
        model = apply_relationship_activity(model, overlay)
        extracted_metrics, placement_problems = apply_home_tables(extracted_metrics, model, overlay)
        model = model.add_diagnostics(placement_problems)
    model, metrics = push_directquery_multiplications(model, extracted_metrics)
    model = build_measures(model, metrics, allow_approximate=allow_approximate)
    model = classify_navigation(model)
    model = generate_fact_measures(model)
    model = enforce_directquery_dax_legality(model)
    model = enforce_calculated_column_dax_legality(model)
    model = flag_calculated_relationship_columns(model)
    model = apply_metadata(model, overlay)
    model = apply_formats(model, overlay)
    model = verify_emitted_references(model)
    model = report_unknown_data_types(model)
    if overlay is not None:
        model = model.add_diagnostics(check_references(model, overlay))
    return model


__all__ = ["build"]
