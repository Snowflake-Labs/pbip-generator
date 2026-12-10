# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""The stored-procedure handlers: a live semantic view name -> PBIP/TMDL output, in one call.

`SYSTEM$EXPORT_TDS_FROM_SEMANTIC_VIEW('<view>')` is a Snowflake-shipped `SYSTEM$` built-in that
takes a view name and returns Tableau's TDS as a single VARCHAR -- no pre-fetched rows, no file
writes. Both handlers below share that shape:

* each runs `DESCRIBE SEMANTIC VIEW` itself, via the live session -- the one place in this
  package that executes SQL (everywhere else deliberately doesn't);
* each returns a `dict[str, str]` (path -> file text), which a Python stored procedure
  serializes to VARIANT automatically -- the practical equivalent of "just returns a value".

`generate_tmdl_from_semantic_view` is the closer analogue and the recommended default: like the
Tableau built-in, it returns a single artifact type -- the `.SemanticModel/`-relative TMDL/JSON
files, nothing else.

`generate_pbip_from_semantic_view` is deprecated (but fully supported -- no removal planned, no
runtime warning). It returns a **complete PBIP project** -- `<name>.pbip`,
`<name>.SemanticModel/`, and `<name>.Report/` -- for callers who specifically want an openable
project via a live `CALL` rather than just the semantic model; most callers of the TMDL-only
handler don't need `<name>.Report/`, since it's intentionally minimal (one blank page, no
visuals). the maintainers' live suite asserts `generate_pbip_from_semantic_view`'s
output is byte-identical to `pbipgen.cli`'s local `generate` command over the same input, so the
two packaging routes never silently drift apart.

`generate_tmdl_zip_url_from_semantic_view` and `generate_pbip_zip_url_from_semantic_view` wrap the
two handlers above: same underlying trees, but zipped in memory, uploaded to a stage, and returned
as a presigned download URL (a plain `str`) instead of a raw `dict[str, str]` -- for callers who
just want a file (e.g. a browser download) rather than something to decode in a script. See
`_zip_tree_and_get_presigned_url` for why the export filename comes from a SQL `UUID_STRING()`
call rather than Python's `uuid` module.

`sql/install.sql` defines the four procedures over these handlers; install it with `EXECUTE
IMMEDIATE FROM` a Git repository tag, or from a checkout with `tools/deploy_sproc.py`.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import zipfile
from collections.abc import Iterable, Mapping
from typing import Any

from pbipgen.adapters.snowflake.describe import extract
from pbipgen.adapters.snowflake.session import rows_to_mappings
from pbipgen.config import is_config_error, load_overlay
from pbipgen.connection import ConnectionTarget
from pbipgen.diagnostics import Diagnostic
from pbipgen.genctx import GenerationContext
from pbipgen.ir import Model
from pbipgen.merge.merge import Manifest
from pbipgen.passes.build import build
from pbipgen.passes.storage import parse_storage_choice
from pbipgen.publish.fabric import (
    local_model_from_files,
    plan_publish,
    project_tree,
    rehash,
    snowflake_sources,
)
from pbipgen.serialize.pbip import _encode_for_disk, build_files, build_project_tree
from pbipgen.serialize.pbir import render_definition_pbir_by_connection
from pbipgen.sproc.context import resolve_role, resolve_server_and_warehouse


def _build_model_and_target(
    session: Any,
    view_fqn: str,
    *,
    server: str,
    warehouse: str,
    mode: str,
    role: str,
    implementation: str,
    allow_approximate: bool = False,
    config: dict[str, Any] | None = None,
) -> tuple[Model, ConnectionTarget]:
    """Shared prefix for both handlers: describe -> extract -> build -> validate -> resolve.

    `view_fqn` should be fully qualified (`DB.SCHEMA.VIEW`). Bound via `IDENTIFIER(?)` rather
    than interpolated into the SQL text, since `DESCRIBE SEMANTIC VIEW`'s target cannot be a
    plain bind variable -- verified live against a real
    Snowflake connection by the maintainers' live suite.

    `config` is the optional `pbipgen.yml` overlay as a VARIANT (`pbipgen/config.py`). It is
    validated before the DESCRIBE runs, and any PBIGEN120/121 raises `ValueError`, exactly where
    the CLI exits 2 -- a typo in an overlay never produces output.
    """
    if not isinstance(config, (str, os.PathLike, Mapping)):
        config = None  # a SQL NULL arrives as Snowpark's `sqlNullWrapper`, not None
    overlay = load_overlay(config)  # ConfigError is a ValueError
    rows = session.sql("DESCRIBE SEMANTIC VIEW IDENTIFIER(?)", params=[view_fqn]).collect()
    extraction = extract(rows_to_mappings(rows), view_fqn=view_fqn)
    model = build(
        extraction,
        storage_mode=parse_storage_choice(mode),
        allow_approximate=allow_approximate,
        overlay=overlay,
    )
    config_errors = [d.format() for d in model.diagnostics if is_config_error(d)]
    if config_errors:
        raise ValueError("the overlay does not fit the model:\n  " + "\n  ".join(config_errors))

    problems = model.validate()
    if problems:
        raise ValueError("model is not valid for serialization:\n  " + "\n  ".join(problems))

    resolved_server, resolved_warehouse = resolve_server_and_warehouse(
        session, server=server, warehouse=warehouse
    )
    if not resolved_server:
        raise ValueError("could not resolve a server hostname from the session or 'server'")
    if not resolved_warehouse:
        raise ValueError("could not resolve a warehouse from the session or 'warehouse'")

    target = ConnectionTarget(
        server=resolved_server,
        warehouse=resolved_warehouse,
        role=resolve_role(role=role),
        implementation=implementation,
    )
    return model, target


build_model_and_target = _build_model_and_target  # the entry point sync_handler reuses


def generate_pbip_from_semantic_view(
    session: Any,
    view_fqn: str,
    *,
    server: str = "",
    warehouse: str = "",
    mode: str = "directQuery",
    role: str = "",
    implementation: str = "2.0",
    allow_approximate: bool = False,
    config: dict[str, Any] | None = None,
) -> dict[str, str]:
    """The registered handler for `EXPORT_PBIP_FROM_SEMANTIC_VIEW`.

    Deprecated: prefer `generate_tmdl_from_semantic_view` unless you specifically need the full
    openable project. Kept fully supported, with no runtime warning and no removal planned.

    Returns the full PBIP project tree: `<name>.pbip`, `<name>.SemanticModel/`, and
    `<name>.Report/`.
    """
    model, target = _build_model_and_target(
        session,
        view_fqn,
        server=server,
        warehouse=warehouse,
        mode=mode,
        role=role,
        implementation=implementation,
        allow_approximate=allow_approximate,
        config=config,
    )
    return build_project_tree(model, GenerationContext(), target)


def generate_tmdl_from_semantic_view(
    session: Any,
    view_fqn: str,
    *,
    server: str = "",
    warehouse: str = "",
    mode: str = "directQuery",
    role: str = "",
    implementation: str = "2.0",
    allow_approximate: bool = False,
    config: dict[str, Any] | None = None,
) -> dict[str, str]:
    """The registered handler for `EXPORT_TMDL_FROM_SEMANTIC_VIEW`.

    Returns only the `<name>.SemanticModel/`-relative files (TMDL + a couple of small JSON
    files) -- no `<name>.pbip` pointer, no `<name>.Report/`. The closer analogue to
    `SYSTEM$EXPORT_TDS_FROM_SEMANTIC_VIEW`'s single-artifact return.
    """
    model, target = _build_model_and_target(
        session,
        view_fqn,
        server=server,
        warehouse=warehouse,
        mode=mode,
        role=role,
        implementation=implementation,
        allow_approximate=allow_approximate,
        config=config,
    )
    return build_files(model, GenerationContext(), target)


def _zip_tree_and_get_presigned_url(
    session: Any,
    tree: dict[str, str],
    model_name: str,
    *,
    stage_fqn: str,
    expiration_seconds: int,
    encode_path_prefix: str = "",
) -> str:
    """Zip `tree` in memory, upload it to `stage_fqn`, and return a presigned download URL.

    `encode_path_prefix` is prepended to each key only when asking `_encode_for_disk` whether it
    must stay bare-`\\n` -- that function's one path-shaped special case
    (`<name>.SemanticModel/.platform`, see its docstring) is written against full
    project-root-relative paths, but `build_files`'s tree (unlike `build_project_tree`'s) is
    already `.SemanticModel/`-relative, so its own `.platform` key needs
    `f"{model_name}.SemanticModel/"` prepended back on for that check to fire correctly. The zip
    entry name itself is written using the tree's own (unprefixed) key, unaffected.

    The remote file is named `<slug>-<YYYY-MM-DD>.zip` (what a browser saves it as), made unique by
    a `<uuid>/` directory above it. The UUID and date both come from SQL, rather than
    Python's `uuid`/`datetime` -- `tests/unit/test_no_ambient_nondeterminism.py` forbids ambient
    randomness/clock reads anywhere under `pbipgen/` except `genctx.py`, so that this package's
    serialization stays reproducible for a given input.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for relative_path, text in tree.items():
            encoded = _encode_for_disk(model_name, f"{encode_path_prefix}{relative_path}", text)
            archive.writestr(relative_path, encoded)
    buffer.seek(0)

    suffix, today = session.sql("SELECT UUID_STRING(), TO_VARCHAR(CURRENT_DATE())").collect()[0]
    slug = re.sub(r"[^a-z0-9]+", "-", model_name.lower()).strip("-") or "model"
    relative_path = f"exports/{model_name}/{suffix}/{slug}-{today}.zip"
    session.file.put_stream(
        buffer, f"@{stage_fqn}/{relative_path}", auto_compress=False, overwrite=True
    )

    # Bind params (`?`) to GET_PRESIGNED_URL came through as NULL when this ran inside the
    # deployed procedure (confirmed live), even though the identical pattern works for
    # `DESCRIBE SEMANTIC VIEW IDENTIFIER(?)` above -- so this one query is built as a literal
    # instead. `relative_path` is entirely server-generated (a SQL UUID + the model's own
    # sanitized name), not caller input, so escaping its single quotes is a defensive measure,
    # not a security boundary.
    escaped_path = relative_path.replace("'", "''")
    rows = session.sql(
        f"SELECT GET_PRESIGNED_URL(@{stage_fqn}, '{escaped_path}', {int(expiration_seconds)})"
    ).collect()
    url = rows[0][0]
    if not isinstance(url, str) or not url:
        raise RuntimeError("GET_PRESIGNED_URL returned no URL")
    return url


def generate_tmdl_zip_url_from_semantic_view(
    session: Any,
    view_fqn: str,
    *,
    stage_fqn: str,
    expiration_seconds: int = 3600,
    server: str = "",
    warehouse: str = "",
    mode: str = "directQuery",
    role: str = "",
    implementation: str = "2.0",
    allow_approximate: bool = False,
    config: dict[str, Any] | None = None,
) -> str:
    """The registered handler for `EXPORT_TMDL_ZIP_URL_FROM_SEMANTIC_VIEW`.

    Same content as `generate_tmdl_from_semantic_view`, packaged as a zip on `stage_fqn` and
    returned as a presigned download URL instead of a raw `dict[str, str]`, for callers who want
    a file (e.g. to open in a browser) rather than something to decode in a script.
    """
    model, target = _build_model_and_target(
        session,
        view_fqn,
        server=server,
        warehouse=warehouse,
        mode=mode,
        role=role,
        implementation=implementation,
        allow_approximate=allow_approximate,
        config=config,
    )
    tree = build_files(model, GenerationContext(), target)
    return _zip_tree_and_get_presigned_url(
        session,
        tree,
        model.name,
        stage_fqn=stage_fqn,
        expiration_seconds=expiration_seconds,
        encode_path_prefix=f"{model.name}.SemanticModel/",
    )


def generate_pbip_zip_url_from_semantic_view(
    session: Any,
    view_fqn: str,
    *,
    stage_fqn: str,
    expiration_seconds: int = 3600,
    server: str = "",
    warehouse: str = "",
    mode: str = "directQuery",
    role: str = "",
    implementation: str = "2.0",
    allow_approximate: bool = False,
    config: dict[str, Any] | None = None,
) -> str:
    """The registered handler for `EXPORT_PBIP_ZIP_URL_FROM_SEMANTIC_VIEW`.

    Same content as `generate_pbip_from_semantic_view` (the full PBIP project tree), packaged as
    a zip and returned as a presigned download URL. See `generate_tmdl_zip_url_from_semantic_view`
    for the rationale.
    """
    model, target = _build_model_and_target(
        session,
        view_fqn,
        server=server,
        warehouse=warehouse,
        mode=mode,
        role=role,
        implementation=implementation,
        allow_approximate=allow_approximate,
        config=config,
    )
    tree = build_project_tree(model, GenerationContext(), target)
    return _zip_tree_and_get_presigned_url(
        session, tree, model.name, stage_fqn=stage_fqn, expiration_seconds=expiration_seconds
    )


def _diagnostic_dicts(diagnostics: Iterable[Diagnostic]) -> list[dict[str, str]]:
    return [
        {
            "code": d.code.value,
            "severity": d.severity.value,
            "subject": d.subject,
            "message": d.message,
            "detail": d.detail,
            "remedy": d.remedy,
        }
        for d in diagnostics
    ]


def preview_pbip_from_semantic_view(
    session: Any,
    view_fqn: str,
    *,
    server: str = "",
    warehouse: str = "",
    mode: str = "directQuery",
    role: str = "",
    implementation: str = "2.0",
    allow_approximate: bool = False,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The registered handler for `PREVIEW_PBIP_FROM_SEMANTIC_VIEW`: a dry run, nothing staged.

    Returns the model name, the project's file paths with sizes, every diagnostic as
    `{code, severity, subject, message, detail, remedy}`, and the Snowflake `partitions`
    (server/warehouse pairs) the model connects to, plus the `tables` (columns, measures, storage
    mode) and `relationships` a UI draws -- what it shows before download or publish.
    """
    model, target = _build_model_and_target(
        session,
        view_fqn,
        server=server,
        warehouse=warehouse,
        mode=mode,
        role=role,
        implementation=implementation,
        allow_approximate=allow_approximate,
        config=config,
    )
    ctx = GenerationContext()
    files = build_files(model, ctx, target)
    tree = build_project_tree(model, ctx, target, files)
    local = local_model_from_files(model.name, files)
    return {
        "name": model.name,
        "files": {path: len(text.encode("utf-8")) for path, text in sorted(tree.items())},
        "diagnostics": _diagnostic_dicts(model.diagnostics),
        "partitions": [{"server": s, "warehouse": w} for s, w in sorted(snowflake_sources(local))],
        "tables": [
            {
                "name": t.name,
                "mode": t.storage_mode.value,
                "columns": [
                    {
                        "name": c.name,
                        "type": c.data_type,
                        "role": c.role.value,
                        "hidden": c.is_hidden,
                        "key": c.name in t.primary_key,
                    }
                    for c in t.columns
                ],
                "measures": [m.name for m in t.measures],
            }
            for t in model.tables
        ],
        "relationships": [
            {
                "from_table": r.from_table,
                "from_column": r.from_column,
                "to_table": r.to_table,
                "to_column": r.to_column,
                "active": r.is_active,
                "cross_filter": r.cross_filtering_behavior,
                "to_cardinality": r.to_cardinality,
            }
            for r in model.relationships
        ],
    }


REPORT_MODEL_ID_PLACEHOLDER = "__MODEL_ID__"


def plan_fabric_publish(
    session: Any,
    view_fqn: str,
    *,
    workspace: str,
    service_definition: dict[str, str] | None = None,
    record: dict[str, Any] | None = None,
    model_name: str = "",
    keep_orphans: bool = False,
    respect_edits: bool = False,
    server: str = "",
    warehouse: str = "",
    mode: str = "directQuery",
    role: str = "",
    implementation: str = "2.0",
    allow_approximate: bool = False,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The registered handler for `PLAN_FABRIC_PUBLISH`: merge, with no egress and no tokens.

    `service_definition` is the target model's current definition as `{part path: base64}`
    (None: not yet published); `record` is its stored ownership manifest (None: no record). The
    result carries the merged `parts` (base64), the new `manifest` text, `created`, `aborted`
    and the diagnostics, and `table_modes` (`{table: storage mode}`, so the caller knows whether a
    refresh is needed). `report` is the scaffold's parts (base64, `.Report`-relative) with
    `definition.pbir` pointing at the placeholder model ID `__MODEL_ID__`, for the caller to
    fill. The caller sends the parts to Fabric itself.
    """
    if not isinstance(service_definition, Mapping):
        service_definition = None  # a SQL NULL arrives as Snowpark's `sqlNullWrapper`
    if not isinstance(record, Mapping):
        record = None
    model, target = _build_model_and_target(
        session,
        view_fqn,
        server=server,
        warehouse=warehouse,
        mode=mode,
        role=role,
        implementation=implementation,
        allow_approximate=allow_approximate,
        config=config,
    )
    ctx = GenerationContext()
    local = local_model_from_files(model.name, build_files(model, ctx, target))
    name = model_name or model.name
    service_parts = (
        None
        if service_definition is None
        else {path: base64.b64decode(data) for path, data in service_definition.items()}
    )
    manifest = None if record is None else Manifest.parse(json.dumps({"version": 1, **record}))
    plan = plan_publish(
        local,
        service_parts,
        manifest,
        record_key=f"{workspace}/{name}",
        ctx=ctx,
        keep_orphans=keep_orphans,
        respect_edits=respect_edits,
    )
    prefix = f"{model.name}.Report/"
    report = {
        path[len(prefix) :]: base64.b64encode(_encode_for_disk(model.name, path, text)).decode(
            "ascii"
        )
        for path, text in sorted(build_project_tree(model, ctx, target).items())
        if path.startswith(prefix)
    }
    report["definition.pbir"] = base64.b64encode(
        render_definition_pbir_by_connection(REPORT_MODEL_ID_PLACEHOLDER).encode("utf-8")
    ).decode("ascii")
    return {
        "name": name,
        "report": dict(sorted(report.items())),
        "created": plan.created,
        "aborted": plan.aborted,
        "parts": {
            path: base64.b64encode(data).decode("ascii")
            for path, data in sorted(plan.parts.items())
        },
        "manifest": json.loads(plan.manifest.render()),
        "diagnostics": _diagnostic_dicts(plan.diagnostics),
        "partitions": [{"server": s, "warehouse": w} for s, w in sorted(snowflake_sources(local))],
        "table_modes": {t.name: t.storage_mode.value for t in model.tables},
    }


def rehash_fabric_record(
    manifest: dict[str, Any],
    published_definition: dict[str, str],
    *,
    model_name: str,
) -> dict[str, Any]:
    """The registered handler for `REHASH_FABRIC_RECORD`: the ownership record to store.

    `manifest` is the plan's manifest; `published_definition` is the definition read back from
    the service after the publish, as `{part path: base64}`. Hashes are taken from the service's
    re-serialized text, as `pbipgen publish` does. Pure: no session, no egress.
    """
    parts = {path: base64.b64decode(data) for path, data in published_definition.items()}
    tree = project_tree(f"{model_name}.SemanticModel/", parts)
    return json.loads(rehash(Manifest.parse(json.dumps({"version": 1, **manifest})), tree).render())  # type: ignore[no-any-return]


__all__ = [
    "generate_pbip_from_semantic_view",
    "generate_pbip_zip_url_from_semantic_view",
    "generate_tmdl_from_semantic_view",
    "generate_tmdl_zip_url_from_semantic_view",
    "plan_fabric_publish",
    "preview_pbip_from_semantic_view",
    "rehash_fabric_record",
]
