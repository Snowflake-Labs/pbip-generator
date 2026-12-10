# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""IR -> a full Power BI Project: `<name>.pbip` + `<name>.SemanticModel/` + `<name>.Report/`.

A PBIP project is a directory of plain-text files. This module owns the three-item folder
shape and the per-file encoding rule -- and that rule is **not uniform**, which is the one
thing the earlier prototype's own docstring flagged as an unverified guess (it applied
CRLF to every file). `tests/data/canonical/PINS.md` now has the real answer, captured from
`te init --serialization pbip`:

* `.tmdl` files, `<name>.pbip`, and `<name>.SemanticModel/.platform` are bare `\\n`, with a
  trailing newline on `.tmdl` files and none on the other two.
* Every other JSON file (`<name>.Report/.platform`, everything under `<name>.Report/definition/`,
  the base-theme JSON, and `<name>.SemanticModel/definition.pbism`) is `\\r\\n` with no
  trailing newline.

`_encode_for_disk` below is the single place that decision is made; every renderer upstream of it
(`tmdl.py`, `pbir.py`, this module's own JSON renderers) emits pure `\\n` and lets this module
decide the rest -- exactly once, so no primitive has to reason about line-ending twice.

`pbir.py` owns the Report item's content the same way `tmdl.py` owns the semantic model's; this
module is the only place that knows how the three items compose.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from pbipgen.connection import ConnectionTarget, snowflake_host
from pbipgen.diagnostics import Code, Diagnostic, Severity
from pbipgen.genctx import GenerationContext
from pbipgen.ir import Model
from pbipgen.serialize import culture, pbir, tmdl

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pbipgen.merge.merge import MergeResult

# --- pins, verified live against `te init --serialization pbip` -----------

PLATFORM_SCHEMA = (
    "https://developer.microsoft.com/json-schemas/fabric/gitIntegration/platformProperties/"
    "2.0.0/schema.json"
)
PLATFORM_TYPE_SEMANTIC_MODEL = "SemanticModel"
PLATFORM_TYPE_REPORT = "Report"
PLATFORM_CONFIG_VERSION = "2.0"
PBISM_SCHEMA = (
    "https://developer.microsoft.com/json-schemas/fabric/item/semanticModel/"
    "definitionProperties/1.0.0/schema.json"
)
PBISM_VERSION = "4.2"

PBIP_SCHEMA = (
    "https://developer.microsoft.com/json-schemas/fabric/pbip/pbipProperties/1.0.0/schema.json"
)
PBIP_VERSION = "1.0"

GITIGNORE_TEXT = "**/.pbi/localSettings.json\n**/.pbi/cache.abf\n"

# Windows has a hard 260-character path limit; a long model, table or view name is the realistic
# way to hit it, and macOS/Linux CI would never notice.
_WINDOWS_ROOT_EXAMPLE = "C:\\Users\\" + "A" * 20 + "\\"
_WINDOWS_PATH_LIMIT = 260

# Paths (relative to the project root, i.e. the level `<name>.pbip` lives at) that stay bare
# `\n`. Everything else that is not a `.tmdl` file gets `\r\n`. See `tests/data/canonical/PINS.md`.
_BARE_LF_EXACT_SUFFIXES = (".pbip", ".SemanticModel/.platform")


def render_definition_pbism() -> str:
    return json.dumps({"$schema": PBISM_SCHEMA, "version": PBISM_VERSION, "settings": {}}, indent=2)


def render_platform(
    display_name: str, logical_id: str, *, item_type: str = PLATFORM_TYPE_SEMANTIC_MODEL
) -> str:
    return json.dumps(
        {
            "$schema": PLATFORM_SCHEMA,
            "metadata": {"type": item_type, "displayName": display_name},
            "config": {"version": PLATFORM_CONFIG_VERSION, "logicalId": logical_id},
        },
        indent=2,
    )


def render_pbip_project(model_name: str) -> str:
    """`<name>.pbip`.

    Only a single `report` artifact entry -- **not** the two-entry `report`+`dataset` shape
    `te init --serialization pbip` captures. Verified live: Power BI Desktop 2.156.951.0 (July
    2026) rejects a `dataset` entry outright ("Property 'dataset' has not been defined and the
    schema does not allow additional properties. ... Required properties are missing from
    object: report"). Tabular Editor 3's early preview (expires 2026-09-30) is evidently
    targeting a newer or prerelease Fabric PBIP schema than what production Desktop currently
    validates against -- `tests/data/canonical/PINS.md` is updated to flag this specific field as
    Desktop-contradicted rather than trusted verbatim. The semantic model is still fully wired
    up via `<name>.Report/definition.pbir`'s `datasetReference`; Desktop resolves it from
    there, not from a second `.pbip` artifact entry.
    """
    return json.dumps(
        {
            "$schema": PBIP_SCHEMA,
            "version": PBIP_VERSION,
            "artifacts": [{"report": {"path": f"{model_name}.Report"}}],
            "settings": {"enableAutoRecovery": True},
        },
        indent=2,
    )


def _check_path_length(relative_path: str, output_dir: Path | None = None) -> str | None:
    """A diagnostic string if `relative_path` would exceed Windows' 260-char limit, else None.

    Always checks a synthetic root (`_WINDOWS_ROOT_EXAMPLE`) so the guard fires identically on
    POSIX CI and on Windows, rather than silently passing wherever it happens to run. When
    `output_dir` is given, its real resolved path is checked too -- the synthetic root alone can
    both miss a genuinely long real output path and reject a short one needlessly.
    """
    candidates: list[tuple[str, str]] = [
        (_WINDOWS_ROOT_EXAMPLE, "a typical Windows user profile root")
    ]
    if output_dir is not None:
        candidates.append((str(output_dir.resolve()) + "\\", "the requested output_dir"))
    windows_relative = relative_path.replace("/", "\\")
    for root, description in candidates:
        simulated = root + windows_relative
        if len(simulated) > _WINDOWS_PATH_LIMIT:
            return (
                f"path {relative_path!r} would be {len(simulated)} characters under "
                f"{description} ({_WINDOWS_PATH_LIMIT} limit); shorten the model, table or "
                "view name"
            )
    return None


def build_files(model: Model, ctx: GenerationContext, target: ConnectionTarget) -> dict[str, str]:
    """Every text file's contents, keyed by path relative to the `.SemanticModel/` root.

    Returned as a mapping so tests can assert on one file without touching the rest, and so
    the encoding decision lives in exactly one place (`create_pbip`).
    """
    files: dict[str, str] = {
        "definition.pbism": render_definition_pbism(),
        ".platform": render_platform(model.name, ctx.uuid_for(f"model/{model.name}/platform")),
        "definition/database.tmdl": tmdl.render_database(model.name),
        "definition/model.tmdl": tmdl.render_model(model, ctx),
    }

    relationships_text = tmdl.render_relationships(model, ctx)
    if relationships_text:
        files["definition/relationships.tmdl"] = relationships_text

    # A shared `expression SnowflakeSource = ...` object carries its own annotations, which as of
    # 2026-08-21 Fabric's AMO server rejects outright on `Add()`/`Update(ExpandFull)` --
    # "Unexpected column name: Received column 'ObjectID.BindingInfo' in rowset 'Annotations'.
    # Expected column 'ObjectID.Function'." (Live-tested: the tenant rejects a custom `annotation`
    # block on *any* object right now, not just this one -- see `tmdl.render_model`'s docstring
    # and memory for the full diagnosis.) Inlining the `Snowflake.Databases(...)` call into each
    # partition instead of a shared expression avoids needing that annotated object at all.
    tables = tmdl.render_tables(model, ctx, replace(target, shared_source=False))
    for table_name, text in tables.items():
        files[f"definition/tables/{table_name}.tmdl"] = text

    culture_text = culture.render_culture(model)
    if culture_text:
        files[culture.culture_path(model)] = culture_text

    return files


def build_project_tree(
    model: Model,
    ctx: GenerationContext,
    target: ConnectionTarget,
    files: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Every text file in the project, keyed by path relative to `output_dir`.

    The single place that knows the three-item layout: `<name>.pbip`, the root `.gitignore`,
    `<name>.SemanticModel/` (via `build_files`), and `<name>.Report/` (via
    `pbir.build_report_files`, plus the Report's own `.platform`). Pass `files` when the caller
    already ran `build_files` with this `ctx`, so the model is not serialised twice.
    """
    tree: dict[str, str] = {
        f"{model.name}.pbip": render_pbip_project(model.name),
        ".gitignore": GITIGNORE_TEXT,
    }

    for relative, text in (files if files is not None else build_files(model, ctx, target)).items():
        tree[f"{model.name}.SemanticModel/{relative}"] = text

    report_platform = render_platform(
        model.name, ctx.uuid_for(f"report/{model.name}/platform"), item_type=PLATFORM_TYPE_REPORT
    )
    tree[f"{model.name}.Report/.platform"] = report_platform
    for relative, text in pbir.build_report_files(model.name, ctx).items():
        tree[f"{model.name}.Report/{relative}"] = text

    return tree


EXTENSIONS_PATH = ".pbipgen/extensions.json"


def _is_bare_lf(model_name: str, relative_path: str) -> bool:
    """Whether `relative_path` (project-root-relative) must stay bare `\\n`.

    Per `tests/data/canonical/PINS.md`: every `.tmdl` file, the top-level `<name>.pbip` pointer, and
    -- the one genuinely surprising case -- `<name>.SemanticModel/.platform` (its `.Report`
    sibling is CRLF). `.gitignore` is not part of the captured PBIP contract at all; it is kept
    LF because that is git's own convention, not because `te` said so.
    """
    if relative_path.endswith(".tmdl") or relative_path == ".gitignore":
        return True
    if relative_path.startswith(".pbipgen/"):
        return True  # pbipgen's own bookkeeping (the merge manifest), not part of the PBIP format
    if relative_path == f"{model_name}.pbip":
        return True
    if relative_path == f"{model_name}.SemanticModel/.platform":
        return True
    return False


def _encode_for_disk(model_name: str, relative_path: str, text: str) -> bytes:
    if _is_bare_lf(model_name, relative_path):
        return text.encode("utf-8")
    return text.replace("\n", "\r\n").encode("utf-8")


def _checked_tree(
    model: Model,
    output_dir: Path,
    *,
    server: str,
    warehouse: str,
    account: str,
    region: str,
    ctx: GenerationContext | None,
    role: str,
    implementation: str,
) -> dict[str, str]:
    """`build_project_tree`, after every check that must pass before anything is written."""
    problems = model.validate()
    if problems:
        raise ValueError("model is not valid for serialization:\n  " + "\n  ".join(problems))

    context = ctx or GenerationContext()
    host = server or snowflake_host(account, region)
    if not host:
        raise ValueError("a server hostname or account identifier is required")
    if not warehouse:
        raise ValueError("a warehouse is required: DirectQuery cannot run without one")

    conn_target = ConnectionTarget(
        server=host, warehouse=warehouse, role=role, implementation=implementation
    )
    tree = build_project_tree(model, context, conn_target)

    path_problems = [
        problem for relative in tree if (problem := _check_path_length(relative, output_dir))
    ]
    if path_problems:
        diagnostic = Diagnostic(
            code=Code.PATH_TOO_LONG,
            severity=Severity.ERROR,
            subject=model.name,
            message=(
                "model would exceed Windows' 260-character path limit:\n  "
                + "\n  ".join(path_problems)
            ),
            remedy="shorten the model name, table names, or output_dir",
        )
        raise ValueError(diagnostic.format())
    return tree


def create_pbip(
    model: Model,
    *,
    output_dir: Path,
    server: str = "",
    warehouse: str = "",
    account: str = "",
    region: str = "",
    ctx: GenerationContext | None = None,
    role: str = "",
    implementation: str = "2.0",
    overwrite: bool = False,
) -> list[Path]:
    """Write a complete `<name>.pbip` Power BI Project under `output_dir`.

    Returns every path written. Raises `ValueError` if the model fails its own validation, or
    if a warehouse is missing -- both would otherwise produce a project Fabric/Desktop rejects
    with no diagnostic from this tool at all.

    Written to a sibling staging directory first, then swapped into place with one
    `Path.replace` -- a failure partway through (disk full, a permission error on one file)
    leaves `output_dir` exactly as it was, never a half-written project Power BI Desktop would
    still open. If `output_dir` already exists and is non-empty, `overwrite` must be `True`, or
    this raises `ValueError` rather than silently overwriting file-by-file and leaving behind
    stale files the current model no longer produces.

    Each table's storage mode (`Table.storage_mode`) is the single source of truth for the
    `mode` property written into its own partition -- there is no model-wide override here;
    set it via `passes.build.build(..., storage_mode=...)` before serializing.

    Alongside the project goes `.pbipgen/manifest.json`, the record of which objects pbipgen
    wrote that a later `merge_pbip` (`generate --merge-into`) uses to tell them from hand-made
    ones. It is not part of the PBIP format, so `build_project_tree` (and the stored procedure,
    whose callers never merge) leave it out.
    """
    from pbipgen.merge.merge import MANIFEST_PATH, manifest_for

    if output_dir.exists() and any(output_dir.iterdir()) and not overwrite:
        raise ValueError(
            f"{output_dir} already exists and is not empty; pass overwrite=True to replace it"
        )
    tree = _checked_tree(
        model,
        output_dir,
        server=server,
        warehouse=warehouse,
        account=account,
        region=region,
        ctx=ctx,
        role=role,
        implementation=implementation,
    )
    tree[MANIFEST_PATH] = manifest_for(tree).render()
    if model.extensions:
        tree[EXTENSIONS_PATH] = (
            json.dumps({subject: json.loads(text) for subject, text in model.extensions}, indent=2)
            + "\n"
        )

    staging = output_dir.parent / f".{output_dir.name}.pbipgen-tmp"
    shutil.rmtree(staging, ignore_errors=True)
    written: list[Path] = []
    try:
        for relative, text in tree.items():
            target = staging / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(_encode_for_disk(model.name, relative, text))
            written.append(output_dir / relative)
        shutil.rmtree(output_dir, ignore_errors=True)
        staging.replace(output_dir)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    return written


def merge_pbip(
    model: Model,
    *,
    project_dir: Path,
    server: str = "",
    warehouse: str = "",
    account: str = "",
    region: str = "",
    ctx: GenerationContext | None = None,
    role: str = "",
    implementation: str = "2.0",
    keep_orphans: bool = False,
    respect_edits: bool = False,
) -> MergeResult:
    """Regenerate `model` into an existing project, keeping every object a person added.

    The rules are `pbipgen/merge/merge.py`'s. Nothing is written when the result is `aborted`
    (a PBIGEN112/113 error); otherwise the merged files are swapped in atomically, exactly as
    `create_pbip` writes. A `project_dir` that does not exist yet is simply generated.
    """
    from pbipgen.merge.merge import apply_merge, merge_trees, read_project

    context = ctx or GenerationContext()
    tree = _checked_tree(
        model,
        project_dir,
        server=server,
        warehouse=warehouse,
        account=account,
        region=region,
        ctx=context,
        role=role,
        implementation=implementation,
    )
    old, manifest = read_project(project_dir)
    result = merge_trees(
        tree,
        old,
        manifest,
        model_name=model.name,
        ctx=context,
        keep_orphans=keep_orphans,
        respect_edits=respect_edits,
    )
    if not result.aborted:
        apply_merge(project_dir, model.name, result)
    return result


__all__ = [
    "GITIGNORE_TEXT",
    "PBIP_SCHEMA",
    "PBIP_VERSION",
    "PBISM_SCHEMA",
    "PBISM_VERSION",
    "PLATFORM_CONFIG_VERSION",
    "PLATFORM_SCHEMA",
    "PLATFORM_TYPE_REPORT",
    "PLATFORM_TYPE_SEMANTIC_MODEL",
    "build_files",
    "build_project_tree",
    "create_pbip",
    "merge_pbip",
    "render_definition_pbism",
    "render_pbip_project",
    "render_platform",
]
