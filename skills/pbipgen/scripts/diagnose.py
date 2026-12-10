# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Read-only checks for every way of running pbipgen.

Standard library only, so it runs before pbipgen is installed. It runs `SHOW` and `SELECT
CURRENT_*()` through `snow sql` and nothing else: no DDL, no DML, no GRANT, and it never reads a
secret's value (only names from `SHOW SECRETS`).

    python skills/pbipgen/scripts/diagnose.py --path app --connection <name>

Prints one line per check (PASS, FAIL or SKIP) with the troubleshooting section for each
failure, and exits 1 if anything failed.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

_DOCS = "docs/troubleshooting.md"
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
_QUALIFIED = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*(\.[A-Za-z_][A-Za-z0-9_$]*){0,2}$")
_MIN_SNOW = (3, 34)
_APP_SECRETS = ("FABRIC_TENANT_ID", "FABRIC_CLIENT_ID", "FABRIC_SP", "SESSION_KEY")

_EXPORT_PROCS = (
    "EXPORT_TMDL_FROM_SEMANTIC_VIEW",
    "EXPORT_PBIP_FROM_SEMANTIC_VIEW",
    "EXPORT_TMDL_ZIP_URL_FROM_SEMANTIC_VIEW",
    "EXPORT_PBIP_ZIP_URL_FROM_SEMANTIC_VIEW",
)
_APP_PROCS = (
    "EXPORT_PBIP_ZIP_URL_FROM_SEMANTIC_VIEW",
    "PREVIEW_PBIP_FROM_SEMANTIC_VIEW",
    "PLAN_FABRIC_PUBLISH",
    "REHASH_FABRIC_RECORD",
)
_SYNC_PROCS = (
    "PLAN_SYNC_JOB",
    "SAVE_SYNC_JOB",
    "RUN_SYNC_JOB",
    "SET_SYNC_STATE",
    "APPLY_SV_REVIEW",
    "ROLLBACK_SYNC_JOB",
    "MIGRATE_PUBLISH_RECORDS",
)
_SYNC_TABLES = tuple(
    f"PBIPGEN_SYNC_{t}" for t in ("SETTINGS", "JOBS", "SNAPSHOTS", "RUNS", "REVIEW", "AUDIT")
)

Row = dict[str, object]


@dataclass(frozen=True)
class Result:
    status: str  # PASS, FAIL or SKIP
    name: str
    detail: str = ""
    fix: str = ""


def _pass(name: str, detail: str = "") -> Result:
    return Result("PASS", name, detail)


def _fail(name: str, detail: str, fix: str) -> Result:
    return Result("FAIL", name, detail, fix)


def _skip(name: str, detail: str) -> Result:
    return Result("SKIP", name, detail)


def _run(cmd: list[str]) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(  # noqa: S603 -- argv list, never a shell
            cmd, capture_output=True, text=True, timeout=180, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)
    return proc.returncode, proc.stdout, proc.stderr


def _error_line(text: str) -> str:
    """The message from `snow`'s boxed error output, on one line."""
    lines = [line.strip(" │╭╮╰╯─┃━") for line in text.splitlines()]
    words = [line for line in lines if line and not line.startswith("Error")]
    return " ".join(words)[:200] if words else "failed"


def _version_tuple(text: str) -> tuple[int, ...] | None:
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text)
    if match is None:
        return None
    return tuple(int(part) for part in match.groups() if part is not None)


# --- local ---------------------------------------------------------------------------------


def check_python() -> Result:
    found = ".".join(str(n) for n in sys.version_info[:3])
    if sys.version_info >= (3, 11):  # noqa: UP036 -- the point is to report an old interpreter
        return _pass("python", found)
    return _fail("python", f"{found}, need 3.11 or later", "docs/usage.md#installation")


def check_module(module: str, dist: str, *, required: bool, why: str) -> Result:
    if importlib.util.find_spec(module.split(".")[0]) is None or (
        "." in module and _find_submodule(module) is None
    ):
        if required:
            return _fail(
                module,
                f"not importable ({why})",
                f"{_DOCS}#modulenotfounderror-no-module-named-sqlglot",
            )
        return _skip(module, f"not installed; {why}")
    try:
        version = importlib.metadata.version(dist)
    except importlib.metadata.PackageNotFoundError:
        version = "installed"
    return _pass(module, version)


def _find_submodule(module: str) -> object | None:
    try:
        return importlib.util.find_spec(module)
    except ModuleNotFoundError:
        return None


def check_snow(*, minimum: tuple[int, int] | None) -> Result:
    path = shutil.which("snow")
    if path is None:
        return _fail("snow", "not on PATH", f"{_DOCS}#snow-command-problems")
    code, out, err = _run([path, "--version"])
    version = _version_tuple(out or err) if code == 0 else None
    if version is None:
        return _fail(
            "snow",
            f"`snow --version` failed: {(err or out).strip()[:120]}",
            f"{_DOCS}#snow-command-problems",
        )
    shown = ".".join(str(n) for n in version)
    if minimum is not None and version < minimum:
        need = ".".join(str(n) for n in minimum)
        return _fail("snow", f"{shown}, need {need} or later", f"{_DOCS}#snow-command-problems")
    return _pass("snow", shown)


def check_tool(tool: str, fix: str) -> Result:
    path = shutil.which(tool)
    if path is None:
        return _fail(tool, "not on PATH", fix)
    code, out, err = _run([path, "--version"])
    return _pass(tool, (out or err).strip().splitlines()[0] if code == 0 and (out or err) else path)


# --- Snowflake -----------------------------------------------------------------------------


class Snow:
    """Runs read-only statements through `snow sql` and caches the rows per statement."""

    def __init__(self, connection: str, role: str = "") -> None:
        self.connection = connection
        self.role = role
        self._cache: dict[str, list[Row] | str] = {}

    def rows(self, query: str) -> list[Row] | str:
        """The rows, with lowercased keys, or the error text."""
        if query not in self._cache:
            self._cache[query] = self._query(query)
        return self._cache[query]

    def _query(self, query: str) -> list[Row] | str:
        snow = shutil.which("snow")
        if snow is None:
            return "snow is not on PATH"
        role = ["--role", self.role] if self.role else []
        code, out, err = _run(
            [snow, "sql", "-c", self.connection, *role, "--format", "json", "-q", query]
        )
        if code != 0:
            return _error_line(err or out)
        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            return f"unexpected output: {out.strip()[:120]}"
        if data and isinstance(data, list) and isinstance(data[0], list):
            data = data[-1]
        if not isinstance(data, list):
            return "unexpected output"
        return [
            {str(k).lower(): v for k, v in row.items()} for row in data if isinstance(row, dict)
        ]

    def names(self, query: str) -> set[str] | str:
        rows = self.rows(query)
        if isinstance(rows, str):
            return rows
        return {str(row.get("name", "")).upper() for row in rows}


def check_context(snow: Snow, *, needs_warehouse: bool) -> list[Result]:
    rows = snow.rows("SELECT CURRENT_ROLE() AS ROLE, CURRENT_WAREHOUSE() AS WAREHOUSE")
    if isinstance(rows, str) or not rows:
        detail = rows if isinstance(rows, str) else "no rows"
        return [_fail("connection", detail, "skills/pbipgen/references/install.md")]
    role, warehouse = rows[0].get("role"), rows[0].get("warehouse")
    results = [_pass("connection", f"{snow.connection}, role {role}")]
    if warehouse:
        results.append(_pass("warehouse", str(warehouse)))
    elif needs_warehouse:
        results.append(_fail("warehouse", "none set on the connection", "docs/usage.md#installing"))
    else:
        results.append(_skip("warehouse", "none set; describe works without one"))
    return results


def check_semantic_views(snow: Snow) -> Result:
    rows = snow.rows("SHOW SEMANTIC VIEWS IN ACCOUNT LIMIT 20")
    if isinstance(rows, str):
        return _fail("semantic views", rows, f"{_DOCS}#no-semantic-views-found")
    if not rows:
        return _fail(
            "semantic views", "none visible to this role", f"{_DOCS}#no-semantic-views-found"
        )
    return _pass("semantic views", f"{len(rows)}{'+' if len(rows) == 20 else ''} visible")


def check_procedures(snow: Snow, fqn: str, wanted: tuple[str, ...], label: str, fix: str) -> Result:
    names = snow.names(f"SHOW PROCEDURES IN SCHEMA {fqn}")
    if isinstance(names, str):
        return _fail(label, names, fix)
    missing = [p for p in wanted if p not in names]
    if missing:
        return _fail(label, f"missing in {fqn}: {', '.join(missing)}", fix)
    return _pass(label, f"{len(wanted)} in {fqn}")


def check_export_procedures(snow: Snow, fqn: str) -> Result:
    names = snow.names(f"SHOW PROCEDURES IN SCHEMA {fqn}")
    fix = f"{_DOCS}#procedures-missing"
    if isinstance(names, str):
        return _fail("export procedures", names, fix)
    present = [p for p in _EXPORT_PROCS if p in names]
    if not present:
        return _fail("export procedures", f"none in {fqn}", fix)
    return _pass("export procedures", ", ".join(present))


def check_named(snow: Snow, query: str, wanted: tuple[str, ...], label: str, fix: str) -> Result:
    names = snow.names(query)
    if isinstance(names, str):
        return _fail(label, names, fix)
    missing = [n for n in wanted if n not in names]
    if missing:
        return _fail(label, f"missing: {', '.join(missing)}", fix)
    return _pass(label, ", ".join(wanted))


def check_any(snow: Snow, query: str, wanted: tuple[str, ...], label: str, fix: str) -> Result:
    """Passes when any of `wanted` exists: the shared rule, or one created for sync alone."""
    names = snow.names(query)
    if isinstance(names, str):
        return _fail(label, names, fix)
    found = [n for n in wanted if n in names]
    if not found:
        return _fail(label, f"none of: {', '.join(wanted)}", fix)
    return _pass(label, ", ".join(found))


def check_app_service(snow: Snow, database: str, schema: str) -> Result:
    rows = snow.rows("SHOW APPLICATION SERVICES")
    fix = "apps/snowsight-pbip/README.md#deploy"
    if isinstance(rows, str):
        return _fail("application service", rows, fix)
    here = [
        r
        for r in rows
        if str(r.get("database_name", database)).upper() == database
        and str(r.get("schema_name", schema)).upper() == schema
    ]
    if not here:
        return _fail(
            "application service", f"none in {database}.{schema} visible to this role", fix
        )
    shown = ", ".join(f"{r.get('name')} ({r.get('status', r.get('state', '?'))})" for r in here)
    return _pass("application service", shown)


def check_app_secrets(snow: Snow, fqn: str) -> list[Result]:
    names = snow.names(f"SHOW SECRETS IN SCHEMA {fqn}")
    if isinstance(names, str):
        return [_fail("secrets", names, "apps/snowsight-pbip/README.md#deploy")]
    results = []
    if "FABRIC_SP" in names:
        results.append(_pass("secret FABRIC_SP", "present (value not read)"))
    else:
        results.append(
            _fail(
                "secret FABRIC_SP",
                "missing; service-principal publish is off",
                f"{_DOCS}#pbigen136-invalid_client",
            )
        )
    for name in ("FABRIC_TENANT_ID", "FABRIC_CLIENT_ID"):
        if name in names:
            results.append(_pass(f"secret {name}", "present"))
        else:
            results.append(_skip(f"secret {name}", "missing; fine if set as env in web/app.yml"))
    if "SESSION_KEY" in names:
        results.append(_pass("secret SESSION_KEY", "present"))
    else:
        results.append(_skip("secret SESSION_KEY", "missing; device sign-in is off"))
    results.append(check_secret_mounting(snow, fqn))
    return results


def _when(value: object) -> datetime | None:
    """A `snow --format json` timestamp, or None if it is missing or unreadable."""
    if not value:
        return None
    text = re.sub(r"\s+([+-]\d{2}:?\d{2})$", r"\1", str(value).strip())
    text = text.replace(" ", "T", 1).replace("Z", "+00:00")
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)  # fromisoformat takes at most microseconds
    text = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", text)
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _service_started(snow: Snow, fqn: str) -> datetime | str:
    """When PBIP_STUDIO last (re)started: the latest of its creation, its resume and the
    creation of the package version it runs, since every deploy makes a new version."""
    database, schema = fqn.split(".")
    rows = snow.rows("SHOW APPLICATION SERVICES")
    if isinstance(rows, str):
        return rows
    here = [
        r
        for r in rows
        if str(r.get("database_name", database)).upper() == database
        and str(r.get("schema_name", schema)).upper() == schema
    ]
    if not here:
        return "no application service visible"
    service = here[0]
    times = [_when(service.get("created_on")), _when(service.get("resumed_on"))]
    try:
        source = json.loads(str(service.get("source") or "{}"))
    except json.JSONDecodeError:
        source = {}
    repo, package, version = (
        source.get("artifactRepository"),
        source.get("package"),
        source.get("version"),
    )
    if repo and package and version and _QUALIFIED.match(repo) and _IDENT.match(package):
        versions = snow.rows(f"SHOW VERSIONS IN ARTIFACT REPOSITORY {repo} FOR PACKAGE {package}")
        if not isinstance(versions, str):
            for row in versions:
                if str(row.get("version", row.get("name", ""))).upper() == str(version).upper():
                    times.append(_when(row.get("created_on")))
    known = [t for t in times if t is not None]
    return max(known) if known else "no start time on the service"


def check_secret_mounting(snow: Snow, fqn: str) -> Result:
    """Secrets mount only at service start, so one created after it is not seen by the app."""
    name, fix = "secret mounting", f"{_DOCS}#secret-changed-but-nothing-happened"
    started = _service_started(snow, fqn)
    if isinstance(started, str):
        return _skip(name, f"cannot tell ({started})")
    rows = snow.rows(f"SHOW SECRETS IN SCHEMA {fqn}")
    if isinstance(rows, str):
        return _skip(name, f"cannot tell ({rows})")
    newer = sorted(
        str(r.get("name", "")).upper()
        for r in rows
        if str(r.get("name", "")).upper() in _APP_SECRETS
        and (created := _when(r.get("created_on"))) is not None
        and created > started
    )
    if newer:
        return _fail(name, f"changed after the service started: {', '.join(newer)}; redeploy", fix)
    return _pass(name, "every app secret predates the running service")


def check_integration(snow: Snow) -> Result:
    rows = snow.rows("SHOW EXTERNAL ACCESS INTEGRATIONS LIKE 'PBIPGEN_FABRIC'")
    fix = f"{_DOCS}#pbigen132-could-not-reach-the-service"
    if isinstance(rows, str):
        return _fail("integration PBIPGEN_FABRIC", rows, fix)
    if not rows:
        return _fail("integration PBIPGEN_FABRIC", "missing or not visible", fix)
    enabled = rows[0].get("enabled")
    if str(enabled).lower() == "false":
        return _fail("integration PBIPGEN_FABRIC", "disabled", fix)
    return _pass("integration PBIPGEN_FABRIC", "present")


def check_tasks(snow: Snow, fqn: str) -> Result:
    rows = snow.rows(f"SHOW TASKS IN SCHEMA {fqn}")
    if isinstance(rows, str):
        return _fail("sync tasks", rows, f"{_DOCS}#a-sync-job-is-failing")
    if not rows:
        return _skip("sync tasks", "none yet; SAVE_SYNC_JOB creates one per scheduled job")
    states = ", ".join(f"{r.get('name')} {str(r.get('state', '?')).lower()}" for r in rows)
    return _pass("sync tasks", states)


# --- assembly ------------------------------------------------------------------------------


def local_checks(path: str, connected: bool) -> list[Result]:
    results = [check_python()]
    paths = {"cli", "sproc", "app", "sync"} if path == "all" else {path}
    if "cli" in paths:
        results.append(check_module("pbipgen", "pbipgen", required=True, why="pip install -e ."))
        results.append(
            check_module("sqlglot", "sqlglot", required=True, why="a pbipgen dependency")
        )
        results.append(
            check_module(
                "snowflake.snowpark",
                "snowflake-snowpark-python",
                required=connected,
                why="describe and generate need the snowflake extra",
            )
        )
    if "app" in paths:
        results.append(check_snow(minimum=_MIN_SNOW))
        results.append(check_tool("uv", "apps/snowsight-pbip/README.md#deploy"))
        results.append(check_tool("node", "apps/snowsight-pbip/README.md#develop"))
    elif paths & {"sproc", "sync"} or connected:
        results.append(check_snow(minimum=None))
    if "sync" in paths and "app" not in paths:
        results.append(check_tool("uv", f"{_DOCS}#sync-is-not-installed"))
    return results


def snowflake_checks(path: str, snow: Snow, database: str, schema: str) -> list[Result]:
    fqn = f"{database}.{schema}"
    paths = {"cli", "sproc", "app", "sync"} if path == "all" else {path}
    results = check_context(snow, needs_warehouse=bool(paths - {"cli"}))
    if results[0].status == "FAIL":
        return results
    results.append(check_semantic_views(snow))
    checks: list[Callable[[], Result | list[Result]]] = []
    if paths & {"sproc", "app"}:
        checks += [
            lambda: check_export_procedures(snow, fqn),
            lambda: check_named(
                snow,
                f"SHOW STAGES IN SCHEMA {fqn}",
                ("PBIPGEN_STAGE", "PBIPGEN_EXPORTS"),
                "stages",
                f"{_DOCS}#procedures-missing",
            ),
            lambda: check_named(
                snow,
                f"SHOW TABLES LIKE 'PBIPGEN_PUBLISH_RECORDS' IN SCHEMA {fqn}",
                ("PBIPGEN_PUBLISH_RECORDS",),
                "publish records table",
                f"{_DOCS}#publish-history-is-unavailable",
            ),
        ]
    if "app" in paths:
        checks += [
            lambda: check_procedures(
                snow, fqn, _APP_PROCS, "app procedures", f"{_DOCS}#procedures-missing"
            ),
            lambda: check_app_service(snow, database, schema),
            lambda: check_app_secrets(snow, fqn),
            lambda: check_named(
                snow,
                f"SHOW NETWORK RULES IN SCHEMA {fqn}",
                ("PBIPGEN_FABRIC_EGRESS",),
                "network rule (app)",
                f"{_DOCS}#pbigen132-could-not-reach-the-service",
            ),
            lambda: check_integration(snow),
        ]
    if "sync" in paths:
        fix = f"{_DOCS}#sync-is-not-installed"
        checks += [
            lambda: check_named(
                snow,
                f"SHOW TABLES LIKE 'PBIPGEN_SYNC_%' IN SCHEMA {fqn}",
                _SYNC_TABLES,
                "sync tables",
                fix,
            ),
            lambda: check_procedures(snow, fqn, _SYNC_PROCS, "sync procedures", fix),
            lambda: check_named(
                snow,
                f"SHOW SECRETS IN SCHEMA {fqn}",
                ("PBIPGEN_FABRIC_SP",),
                "secret PBIPGEN_FABRIC_SP",
                fix,
            ),
            lambda: check_any(
                snow,
                f"SHOW NETWORK RULES IN SCHEMA {fqn}",
                ("PBIPGEN_FABRIC_EGRESS", "PBIPGEN_FABRIC_RULE"),
                "network rule (sync)",
                fix,
            ),
            lambda: check_integration(snow),
            lambda: check_tasks(snow, fqn),
        ]
    seen: set[str] = {r.name for r in results}
    for check in checks:
        out = check()
        for result in out if isinstance(out, list) else [out]:
            if result.name not in seen:
                seen.add(result.name)
                results.append(result)
    return results


def _identifier(value: str) -> str:
    if not _IDENT.match(value):
        raise argparse.ArgumentTypeError(f"not a plain identifier: {value!r}")
    return value.upper()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--path", choices=("cli", "sproc", "app", "sync", "all"), default="all")
    parser.add_argument("--connection", default="", help="a `snow` connection name")
    parser.add_argument(
        "--role",
        type=_identifier,
        default=None,
        help="role to check as (default: the connection's)",
    )
    parser.add_argument("--database", type=_identifier, default="PBIPGEN")
    parser.add_argument("--schema", type=_identifier, default="EXPORTS")
    args = parser.parse_args(argv)

    results = local_checks(args.path, connected=bool(args.connection))
    if args.connection:
        results += snowflake_checks(
            args.path, Snow(args.connection, args.role or ""), args.database, args.schema
        )
    else:
        results.append(_skip("snowflake", "pass --connection <name> to check Snowflake objects"))

    for result in results:
        line = f"{result.status:<5} {result.name}"
        print(f"{line}: {result.detail}" if result.detail else line)
        if result.fix and result.status != "PASS":
            print(f"      see {result.fix}")
    failed = sum(r.status == "FAIL" for r in results)
    print(f"\n{failed} failed, {sum(r.status == 'PASS' for r in results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
