# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""`pbipgen generate|describe|validate|diff|publish` -- the command-line front end.

The local counterpart to `sproc/handler.py`: both call the same `adapters` -> `passes` ->
`serialize` pipeline, and `tools/build_artifacts.py` proves their output is byte-identical over
the same input. Nothing in this module talks to Snowflake directly except through
`adapters.snowflake.session`, so `describe`/`generate` degrade to a clear connection error
rather than a stack trace when `snowflake-snowpark-python` (a `dev` extra, never a runtime
dependency of the package itself) is not installed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

import yaml

from pbipgen.adapters.ossie.reader import extract_ossie, load_ossie_file
from pbipgen.adapters.snowflake.describe import extract
from pbipgen.config import ConfigError, Overlay, is_config_error, load_overlay
from pbipgen.diagnostics import Diagnostic, Severity
from pbipgen.genctx import GenerationContext
from pbipgen.ir import Model, StorageMode
from pbipgen.merge.diff import diff_projects, format_diff
from pbipgen.passes.build import build
from pbipgen.passes.storage import STORAGE_CHOICES, StorageChoice, parse_storage_choice
from pbipgen.report import FORMATS, render
from pbipgen.serialize.pbip import create_pbip, merge_pbip


def _extract_from_connection(
    connection: str,
    view_fqn: str,
    *,
    storage_mode: StorageChoice = StorageMode.DIRECT_QUERY,
    allow_approximate: bool = False,
    materialise_non_equi: bool = False,
    overlay: Overlay | None = None,
) -> Model:
    """Open a live session, run `DESCRIBE SEMANTIC VIEW`, and build a `Model`.

    Imports `snowflake.snowpark` lazily so `pbipgen describe`/`generate --help` and every other
    CLI path that never touches Snowflake works without the package installed.
    """
    from pbipgen.adapters.snowflake.session import describe_semantic_view, open_session

    session = open_session(connection)
    try:
        rows = describe_semantic_view(session, view_fqn)
    finally:
        session.close()
    extraction = extract(rows, view_fqn=view_fqn)
    return build(
        extraction,
        storage_mode=storage_mode,
        allow_approximate=allow_approximate,
        materialise_non_equi=materialise_non_equi,
        overlay=overlay,
    )


def _load_overlay(args: argparse.Namespace) -> Overlay | None:
    """The `--config` overlay, or None; raises `ConfigError` (PBIGEN120)."""
    return load_overlay(args.config) if args.config else None


class _Sink:
    """Where a command's diagnostics go: `--diagnostics-format` and `--diagnostics-output`.

    `text` streams each diagnostic to stderr as it arrives, exactly as before the flag existed.
    `json` and `sarif` are whole documents, so they collect and are written once, when the
    command returns -- on every exit path, so a failed run still reports why it failed.
    """

    def __init__(self, fmt: str, output: str, anchor: str) -> None:
        self.fmt, self.output, self.anchor = fmt, output, anchor
        self.collected: list[Diagnostic] = []
        self.severities: set[Severity] = set()

    def add(self, diagnostics: Iterable[Diagnostic]) -> None:
        for diagnostic in diagnostics:
            self.severities.add(diagnostic.severity)
            if self.fmt == "text" and self.output == "-":
                # Resolved per call, so a redirected `sys.stderr` is honoured.
                print(diagnostic.format(), file=sys.stderr)
            else:
                self.collected.append(diagnostic)

    def gate(self, code: int, fail_on: str) -> int:
        """`--fail-on`: turn a successful exit into 1 when a diagnostic at or above the
        threshold was reported. A failing exit code is never softened."""
        if code or not fail_on:
            return code
        blocking = {Severity.ERROR} if fail_on == "error" else {Severity.ERROR, Severity.WARNING}
        return 1 if self.severities & blocking else 0

    def close(self) -> None:
        if self.fmt == "text" and self.output == "-":
            return
        text = render(self.collected, self.fmt, anchor=self.anchor)
        if self.output == "-":
            sys.stderr.write(text)
        else:
            Path(self.output).write_text(text, encoding="utf-8")


@contextmanager
def _sink(args: argparse.Namespace, anchor: str = "") -> Iterator[_Sink]:
    sink = _Sink(
        getattr(args, "diagnostics_format", "text"),
        getattr(args, "diagnostics_output", "-"),
        getattr(args, "diagnostics_anchor", "") or anchor or getattr(args, "config", ""),
    )
    try:
        yield sink
    finally:
        sink.close()


def _print_config_error(error: ConfigError, sink: _Sink) -> int:
    sink.add(error.diagnostics)
    return 2


def _config_errors(model: Model, sink: _Sink) -> bool:
    """Report the overlay's PBIGEN121s, if any: an overlay that names nothing generates nothing."""
    errors = [d for d in model.errors if is_config_error(d)]
    sink.add(errors)
    return bool(errors)


def cmd_describe(args: argparse.Namespace) -> int:
    """`pbipgen describe`: run the pipeline against a live view and print a JSON summary.

    Writes nothing to disk -- useful for a quick "will this view even build a valid model"
    check before committing to a `generate` run's `--output-dir`.
    """
    with _sink(args) as sink:
        return sink.gate(_describe(args, sink), args.fail_on)


def _describe(args: argparse.Namespace, sink: _Sink) -> int:
    try:
        overlay = _load_overlay(args)
    except ConfigError as error:
        return _print_config_error(error, sink)
    model = _extract_from_connection(
        args.connection, args.view, allow_approximate=args.allow_approximate, overlay=overlay
    )
    summary = {
        "name": model.name,
        "source_fqn": model.source_fqn,
        "tables": [t.name for t in model.tables],
        "relationships": len(model.relationships),
        "measures": [m.name for m in model.measures],
        "diagnostics": len(model.diagnostics),
        "errors": len(model.errors),
    }
    print(json.dumps(summary, indent=2))
    sink.add(model.diagnostics)
    return 1 if model.errors else 0


def cmd_generate(args: argparse.Namespace) -> int:
    """`pbipgen generate`: run the pipeline against a live view, or an OSSIE file (`--ossie`),
    and write a PBIP project to disk.

    The local counterpart to `pbipgen/sproc/handler.py::generate_pbip_from_semantic_view` --
    the maintainers' live suite asserts the two are byte-identical over the
    same input.
    """
    with _sink(args) as sink:
        return sink.gate(_generate(args, sink), args.fail_on)


def _generate(args: argparse.Namespace, sink: _Sink) -> int:
    try:
        overlay = _load_overlay(args)
    except ConfigError as error:
        return _print_config_error(error, sink)
    storage_mode = parse_storage_choice(args.mode)
    if args.ossie:
        # No session: the model comes from the file, and only the M sources it generates point at
        # Snowflake -- which is why --warehouse and --server are still needed.
        try:
            extraction = load_ossie_file(args.ossie)
        except (yaml.YAMLError, OSError) as exc:
            print(f"error: {args.ossie} is not a readable OSSIE file: {exc}", file=sys.stderr)
            return 2
        model = build(
            extraction,
            storage_mode=storage_mode,
            allow_approximate=args.allow_approximate,
            materialise_non_equi=args.materialise_asof,
            overlay=overlay,
        )
    else:
        model = _extract_from_connection(
            args.connection,
            args.view,
            storage_mode=storage_mode,
            allow_approximate=args.allow_approximate,
            materialise_non_equi=args.materialise_asof,
            overlay=overlay,
        )
    if _config_errors(model, sink):
        return 2
    problems = model.validate()
    if problems:
        print("model is not valid for serialization:", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return 2

    target = {
        "server": args.server,
        "warehouse": args.warehouse,
        "account": args.account,
        "region": args.region,
        "role": args.role or "",
        "implementation": args.implementation,
        "ctx": GenerationContext.now() if args.timestamp == "now" else GenerationContext(),
    }
    try:
        if args.merge_into:
            project = Path(args.merge_into)
            result = merge_pbip(
                model,
                project_dir=project,
                keep_orphans=args.keep_orphans,
                respect_edits=args.respect_edits,
                **target,
            )
            sink.add(result.diagnostics)
            if result.aborted:
                print(f"error: merge into {project} aborted; nothing was written", file=sys.stderr)
                sink.add(model.diagnostics)
                return 2
            written = [project / relative for relative in result.files]
            for relative in result.deletes:
                print(f"deleted {project / relative}")
        else:
            written = create_pbip(
                model,
                output_dir=Path(args.output_dir),
                overwrite=True,
                **target,
            )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    for path in sorted(written):
        print(path)
    sink.add(model.diagnostics)
    return 1 if model.errors else 0


def cmd_validate(args: argparse.Namespace) -> int:
    """Offline validation of a captured `DESCRIBE SEMANTIC VIEW` fixture or an OSSIE file.

    Takes the same JSON shape `tools/capture_corpus.py` writes: `{"source_fqn": ..., "rows":
    [...]}`, or an Apache OSSIE `.yaml`/`.yml`/`.json` model. Useful in CI against a committed
    fixture, or against a fresh capture, without ever touching Snowflake at validate-time.

    Checks only structural IR validity (`Model.validate()`) -- a refused metric (an
    UNSUPPORTED_WINDOW_FUNCTION diagnostic for a `ROW_NUMBER`, say) is expected, successful
    behaviour for the bounded translator, not an invalid model, so it is reported alongside
    every other diagnostic but does not by itself fail this command. An overlay (`--config`)
    that does not fit its schema exits 2; one naming objects the model lacks fails it (1).
    """
    with _sink(args, anchor=args.fixture) as sink:
        return sink.gate(_validate(args, sink), args.fail_on)


def _is_ossie_document(payload: object) -> bool:
    """A `.json` file is an OSSIE model, not a capture fixture, if it has a top-level `version`
    and the model's own content: `datasets` (0.3, where the root is the model) or
    `semantic_model` (the 0.2 wrapper). A capture fixture has `source_fqn` and `rows` instead.
    """
    return (
        isinstance(payload, dict)
        and "version" in payload
        and ("datasets" in payload or "semantic_model" in payload)
    )


def _validate(args: argparse.Namespace, sink: _Sink) -> int:
    try:
        if Path(args.fixture).suffix.lower() in (".yaml", ".yml"):
            extraction = load_ossie_file(args.fixture)
        else:
            payload = json.loads(Path(args.fixture).read_text(encoding="utf-8"))
            if _is_ossie_document(payload):
                extraction = extract_ossie(payload, source_path=args.fixture)
            else:
                extraction = extract(payload["rows"], view_fqn=payload["source_fqn"])
    except (json.JSONDecodeError, yaml.YAMLError, KeyError, TypeError, OSError) as exc:
        print(
            f"error: {args.fixture} is not a capture fixture or OSSIE file: {exc}", file=sys.stderr
        )
        return 2
    try:
        overlay = _load_overlay(args)
    except ConfigError as error:
        return _print_config_error(error, sink)
    model = build(extraction, allow_approximate=args.allow_approximate, overlay=overlay)
    problems = model.validate()
    sink.add(model.diagnostics)
    for problem in problems:
        print(f"invalid: {problem}", file=sys.stderr)
    if problems or any(is_config_error(d) for d in model.errors):
        return 1
    print(f"{model.name}: valid ({len(model.tables)} tables, {len(model.measures)} measures)")
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    """`pbipgen diff <old> <new>`: added/removed/changed TMDL objects, then drift. Exit 1 on any
    difference, so a CI step can gate on it; the text is stable enough to post as a PR comment.
    """
    old, new = Path(args.old), Path(args.new)
    for root in (old, new):
        if not root.is_dir():
            print(f"error: {root} is not a directory", file=sys.stderr)
            return 2
    result = diff_projects(old, new)
    sys.stdout.write(format_diff(result))
    return 0 if result.empty else 1


def cmd_publish(args: argparse.Namespace) -> int:
    """`pbipgen publish <project> --workspace NAME`: create or merge-update the project's semantic
    model in a Fabric workspace, bind it to the workspace's Snowflake connection, and optionally
    refresh it. See `pbipgen/publish/fabric.py`. A failed step exits 1 with its PBIGEN13x."""
    with _sink(args, anchor=args.project) as sink:
        return sink.gate(_publish(args, sink), args.fail_on)


def _publish(args: argparse.Namespace, sink: _Sink) -> int:
    from pbipgen.publish.fabric import (
        FabricClient,
        PublishError,
        Redactor,
        default_tokens,
        publish,
        urllib_transport,
    )

    redactor = Redactor()
    try:
        tokens = default_tokens(args.auth, urllib_transport, redactor)
        client = FabricClient(tokens, transport=urllib_transport, redactor=redactor)
        result = publish(
            Path(args.project),
            workspace=args.workspace,
            client=client,
            dataset_name=args.dataset_name or None,
            connection_id=args.connection_id or None,
            bind=not args.no_bind,
            refresh=args.refresh,
            keep_orphans=args.keep_orphans,
            respect_edits=args.respect_edits,
            dry_run=args.dry_run,
        )
    except PublishError as error:
        sink.add([redactor.diagnostic(error.diagnostic)])
        return 1
    except ValueError as exc:
        print(f"error: {redactor(str(exc))}", file=sys.stderr)
        return 2
    except Exception as exc:  # never let a token reach `main`'s generic message
        raise RuntimeError(redactor(str(exc))) from None
    sink.add(result.diagnostics)
    if any(d.severity is Severity.ERROR for d in result.diagnostics):
        print(f"error: merge into {result.dataset!r} aborted; nothing was sent", file=sys.stderr)
        return 2
    for part in result.parts:
        print(part)
    print(result.summary())
    return 0


_ALLOW_APPROXIMATE_HELP = (
    "emit APPROX_PERCENTILE / APPROX_COUNT_DISTINCT / HLL as the exact DAX aggregate, with a "
    "PBIGEN026 warning, instead of refusing them (PBIGEN025)"
)


def _add_diagnostics_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--diagnostics-format",
        choices=FORMATS,
        default="text",
        help="text (default), json, or sarif for GitHub code scanning",
    )
    parser.add_argument(
        "--diagnostics-output",
        default="-",
        help="a file to write diagnostics to; - is stderr",
    )
    parser.add_argument(
        "--diagnostics-anchor",
        default="",
        help="the file SARIF results point at, e.g. the view's DDL (default: --config, or the "
        "fixture for validate)",
    )
    parser.add_argument(
        "--fail-on",
        choices=["error", "warning"],
        default="",
        help="exit 1 if any diagnostic at or above this severity was reported (a CI gate)",
    )


_CONFIG_HELP = (
    "a pbipgen.yml overlay: per-table storage, display folders, hierarchies, formats "
    "(schema: pbipgen/config.schema.json)"
)


def build_parser() -> argparse.ArgumentParser:
    """Build the `pbipgen` argparse parser: `describe`, `generate`, `validate`, `diff` and
    `publish`.

    A standalone function (rather than inlined into `main`) so tests can introspect the real
    parser -- `tests/unit/test_quickstart_doc.py` uses it to assert the quickstart doc never
    mentions a flag or subcommand that doesn't actually exist.
    """
    parser = argparse.ArgumentParser(prog="pbipgen", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    describe = sub.add_parser("describe", help="describe a semantic view without writing files")
    describe.add_argument("view", help="DB.SCHEMA.VIEW")
    describe.add_argument("--connection", default="default", help="a `snow` CLI connection name")
    describe.add_argument("--allow-approximate", action="store_true", help=_ALLOW_APPROXIMATE_HELP)
    describe.add_argument("--config", default="", help=_CONFIG_HELP)
    _add_diagnostics_flags(describe)
    describe.set_defaults(func=cmd_describe)

    generate = sub.add_parser(
        "generate", help="export a semantic view, or an OSSIE model, as a PBIP project"
    )
    source = generate.add_mutually_exclusive_group(required=True)
    source.add_argument("view", nargs="?", default="", help="DB.SCHEMA.VIEW")
    source.add_argument(
        "--ossie",
        default="",
        metavar="FILE",
        help="read an Apache OSSIE model (.yaml/.yml/.json) instead of a semantic view; "
        "no Snowflake connection is opened",
    )
    generate.add_argument("--connection", default="default", help="a `snow` CLI connection name")
    destination = generate.add_mutually_exclusive_group(required=True)
    destination.add_argument(
        "--output-dir", default="", help="write a fresh project, replacing anything there"
    )
    destination.add_argument(
        "--merge-into",
        default="",
        help="regenerate into an existing project, keeping every object pbipgen did not write",
    )
    generate.add_argument(
        "--keep-orphans",
        action="store_true",
        help="with --merge-into: keep generated objects the view no longer has (PBIGEN111)",
    )
    generate.add_argument(
        "--respect-edits",
        action="store_true",
        help="with --merge-into: keep hand edits to generated objects, which disowns them "
        "(PBIGEN114)",
    )
    generate.add_argument("--server", default="", help="Snowflake connector hostname")
    generate.add_argument(
        "--account", default="", help="account identifier, if --server is not given"
    )
    generate.add_argument("--region", default="")
    generate.add_argument("--warehouse", required=True)
    generate.add_argument(
        "--mode",
        choices=STORAGE_CHOICES,
        default=StorageMode.DIRECT_QUERY.value,
        help="storage mode for every table; `composite` makes dimensions Dual and facts "
        "DirectQuery",
    )
    generate.add_argument("--role", default="")
    generate.add_argument("--implementation", default="2.0")
    generate.add_argument(
        "--timestamp",
        choices=["pinned", "now"],
        default="pinned",
        help="'pinned' (default) keeps output byte-reproducible; 'now' stamps the real time",
    )
    generate.add_argument("--allow-approximate", action="store_true", help=_ALLOW_APPROXIMATE_HELP)
    generate.add_argument(
        "--materialise-asof",
        action="store_true",
        help="with --mode import, rebuild ASOF and range relationships as an equality on a "
        "column matched in the native query (PBIGEN053)",
    )
    generate.add_argument("--config", default="", help=_CONFIG_HELP)
    _add_diagnostics_flags(generate)
    generate.set_defaults(func=cmd_generate)

    validate = sub.add_parser(
        "validate", help="validate a captured DESCRIBE fixture or an OSSIE file, offline"
    )
    validate.add_argument(
        "fixture",
        help="a JSON capture fixture (tools/capture_corpus.py's shape), or an OSSIE "
        ".yaml/.yml/.json",
    )
    validate.add_argument("--allow-approximate", action="store_true", help=_ALLOW_APPROXIMATE_HELP)
    validate.add_argument("--config", default="", help=_CONFIG_HELP)
    _add_diagnostics_flags(validate)
    validate.set_defaults(func=cmd_validate)

    diff = sub.add_parser("diff", help="list the objects that differ between two PBIP projects")
    diff.add_argument("old", help="the project as it was")
    diff.add_argument("new", help="the project as it is now")
    diff.set_defaults(func=cmd_diff)

    publish = sub.add_parser(
        "publish", help="create or update a project's semantic model in a Fabric workspace"
    )
    publish.add_argument("project", help="a PBIP project directory (one *.SemanticModel)")
    publish.add_argument("--workspace", required=True, help="the Fabric workspace name")
    publish.add_argument(
        "--dataset-name", default="", help="the semantic model's name (default: the folder's)"
    )
    publish.add_argument(
        "--auth",
        choices=["env", "azure-cli"],
        default="env",
        help="env (default): a service principal from PBIPGEN_PBI_TENANT_ID, "
        "PBIPGEN_PBI_CLIENT_ID and PBIPGEN_PBI_CLIENT_SECRET; azure-cli: the `az login` identity",
    )
    publish.add_argument(
        "--connection-id",
        default="",
        help="the Fabric connection to bind to (default: the one Snowflake cloud connection "
        "matching the model's server and warehouse)",
    )
    publish.add_argument("--no-bind", action="store_true", help="skip the connection bind")
    publish.add_argument(
        "--refresh", action="store_true", help="refresh the model after publishing, and wait"
    )
    publish.add_argument(
        "--keep-orphans",
        action="store_true",
        help="keep generated objects the project no longer has (PBIGEN111)",
    )
    publish.add_argument(
        "--respect-edits",
        action="store_true",
        help="keep service edits to generated objects, which disowns them (PBIGEN114)",
    )
    publish.add_argument(
        "--dry-run",
        action="store_true",
        help="fetch and merge, then report what would be sent; nothing is written or bound",
    )
    _add_diagnostics_flags(publish)
    publish.set_defaults(func=cmd_publish)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for the `pbipgen` console script: parse args, dispatch, and translate any
    connection/query failure into a clean CLI error rather than a stack trace.

    Set `PBIPGEN_TRACEBACK` in the environment to let an exception propagate with its full
    traceback instead, for debugging.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    if os.environ.get("PBIPGEN_TRACEBACK"):
        return int(args.func(args))
    try:
        return int(args.func(args))
    except ImportError:
        print(
            "error: this command needs the Snowflake extras: pip install 'pbipgen[snowflake]'",
            file=sys.stderr,
        )
        return 3
    except Exception as exc:  # CLI boundary, message is the product
        print(f"error: could not connect or query: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
