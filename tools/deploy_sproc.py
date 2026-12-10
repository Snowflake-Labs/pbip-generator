# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Deploy pbipgen's export procedures from a checkout, through `sql/install.sql`.

    python tools/deploy_sproc.py --connection default --database MYDB --schema MYSCHEMA
    python tools/deploy_sproc.py --connection default --database MYDB --schema MYSCHEMA --kind all
    python tools/deploy_sproc.py --connection default --database MYDB --schema MYSCHEMA \
        --kind tmdl-zip-url

`sql/install.sql` is the one definition of the procedures: an install from the Git repository
(`EXECUTE IMMEDIATE FROM ... USING (source => 'git', ...)`) or from PyPI (`source => 'pypi'`)
runs the same file. This script renders it with `source => 'stage'`, uploads this checkout's
`pbipgen/` as `@<schema>.PBIPGEN_STAGE/pbipgen.zip`, and runs the statements for `--kind`:

- `tmdl` (default) and `pbip` return an `OBJECT` of path -> file text; `pbip` (deprecated, still
  supported) adds the report scaffolding.
- `tmdl-zip-url` and `pbip-zip-url` zip the same output into `PBIPGEN_EXPORTS` and return a
  presigned download URL (a `STRING`); see `pbipgen/sproc/handler.py` for why the export
  filename comes from SQL `UUID_STRING()` rather than Python's `uuid4()`.
- `preview` and `plan` back the Snowsight app: a dry-run preview, and the merge-aware Fabric
  publish plan (no egress). `all` creates every kind.

The procedures import only the stdlib, `sqlglot` and `yaml` (Anaconda channel `PACKAGES`), so
the closure is reviewed through `pyproject.toml`'s dependency list: there is no way to inspect an
Anaconda package's own imports from outside the sandbox.

Everything runs through the Snowflake CLI (`snow sql -c <connection> [--role ROLE]`), so any
connection `snow` accepts works here too, including key-pair auth with `private_key_path`.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Mapping
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TEMPLATE = REPO / "sql" / "install.sql"

KINDS = ("tmdl", "pbip", "tmdl-zip-url", "pbip-zip-url", "preview", "plan", "rehash")
_DEFAULT_PROCEDURE_NAMES = {
    "pbip": "EXPORT_PBIP_FROM_SEMANTIC_VIEW",
    "tmdl": "EXPORT_TMDL_FROM_SEMANTIC_VIEW",
    "pbip-zip-url": "EXPORT_PBIP_ZIP_URL_FROM_SEMANTIC_VIEW",
    "tmdl-zip-url": "EXPORT_TMDL_ZIP_URL_FROM_SEMANTIC_VIEW",
    "preview": "PREVIEW_PBIP_FROM_SEMANTIC_VIEW",
    "plan": "PLAN_FABRIC_PUBLISH",
    "rehash": "REHASH_FABRIC_RECORD",
}
_USAGE = {
    "tmdl": "CALL {name}('DB.SCHEMA.VIEW', 'directQuery');",
    "pbip": "CALL {name}('DB.SCHEMA.VIEW', 'directQuery');",
    "tmdl-zip-url": "CALL {name}('DB.SCHEMA.VIEW', 'directQuery', 3600);",
    "pbip-zip-url": "CALL {name}('DB.SCHEMA.VIEW', 'directQuery', 3600);",
    "preview": "CALL {name}('DB.SCHEMA.VIEW', 'directQuery');",
    "plan": "CALL {name}('DB.SCHEMA.VIEW', 'My Workspace');",
    "rehash": "CALL {name}(PARSE_JSON('{{}}'), PARSE_JSON('{{}}'), 'Model');",
}

# The Jinja subset install.sql keeps to, so this renders it exactly as EXECUTE IMMEDIATE FROM
# does: a variable, or an if/elif/else/endif comparing one variable with a quoted string.
_TAG = re.compile(
    r"\{\{\s*(\w+)\s*\}\}|\{%\s*(if|elif|else|endif)\s*(?:(\w+)\s*==\s*'([^']*)')?\s*%\}"
)
_PROCEDURE_MARKER = re.compile(r"^-- pbipgen:procedure (\S+)$", re.MULTILINE)


_IDENT = r"[A-Za-z_][A-Za-z0-9_$]*"
_VALID = {
    "database_name": re.compile(rf"{_IDENT}"),
    "schema_name": re.compile(rf"{_IDENT}"),
    "repo": re.compile(rf"{_IDENT}(\.{_IDENT}){{0,2}}"),
    "ref": re.compile(r"(tags|branches)/[A-Za-z0-9][A-Za-z0-9._/-]*"),
    "version": re.compile(r"\d+(\.\d+)*[A-Za-z0-9.+-]*"),
}


def render(template: str, variables: Mapping[str, str]) -> str:
    """Render `install.sql`. Anything outside the subset, or an unset variable that a taken
    branch uses, raises `ValueError`: a template this cannot render might not render live."""
    out: list[str] = []
    # One frame per open `if`: (this branch is taken, an earlier branch was taken).
    stack: list[tuple[bool, bool]] = []
    position = 0

    def emitting() -> bool:
        return all(taken for taken, _ in stack)

    for match in _TAG.finditer(template):
        if emitting():
            out.append(template[position : match.start()])
        position = match.end()
        variable, keyword, name, literal = match.groups()
        if variable:
            if emitting():
                if variable not in variables:
                    raise ValueError(f"install.sql uses {variable!r}, which is not set")
                pattern = _VALID.get(variable)
                if pattern and not pattern.fullmatch(variables[variable]):
                    raise ValueError(f"{variable!r} is not a valid value: {variables[variable]!r}")
                out.append(variables[variable])
        elif keyword == "if":
            stack.append((variables.get(name or "") == literal, False))
        elif not stack:
            raise ValueError(f"install.sql: {keyword} without if")
        elif keyword == "elif":
            taken, done = stack[-1]
            stack[-1] = (
                not (taken or done) and variables.get(name or "") == literal,
                taken or done,
            )
        elif keyword == "else":
            taken, done = stack[-1]
            stack[-1] = (not (taken or done), True)
        else:
            stack.pop()
    if stack:
        raise ValueError("install.sql: an if is never closed")
    out.append(template[position:])
    text = "".join(out)
    leftover = re.search(r"\{\{|\{%|\{#", text)
    if leftover:
        snippet = text[leftover.start() :][:40]
        raise ValueError(f"install.sql: template syntax this cannot render: {snippet!r}")
    return text


def statements(rendered: str) -> tuple[list[str], dict[str, str]]:
    """Split rendered SQL into the setup statements and one `CREATE PROCEDURE` per kind."""
    parts = _PROCEDURE_MARKER.split(rendered)
    setup = [_strip(s) for s in _without_comments(parts[0]).split(";") if _strip(s)]
    procedures = {kind: _strip(body) for kind, body in zip(parts[1::2], parts[2::2], strict=True)}
    return setup, procedures


def _without_comments(sql: str) -> str:
    return "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))


def _strip(sql: str) -> str:
    return sql.strip().removesuffix(";").strip()


def package_zip(destination: Path) -> Path:
    """`pbipgen/` as `pbipgen.zip`, with `pbipgen/` at the archive root so it imports."""
    archive = destination / "pbipgen.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as handle:
        for path in sorted((REPO / "pbipgen").rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                info = zipfile.ZipInfo(str(path.relative_to(REPO)), date_time=(2026, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                handle.writestr(info, path.read_bytes())
    return archive


def snow_command(connection: str, role: str | None = None) -> list[str]:
    """`snow sql` reading statements from stdin, with `&{...}` templating off so procedure
    bodies reach Snowflake unchanged."""
    cmd = ["snow", "sql", "-c", connection]
    if role:
        if not re.fullmatch(_IDENT, role):
            raise SystemExit(f"--role must be a plain Snowflake identifier, got {role!r}")
        cmd += ["--role", role]
    return [*cmd, "--enable-templating", "NONE", "-i"]


def run_snow(sqls: list[str], connection: str, role: str | None = None) -> int:
    """Run the statements in one `snow sql` session. `snow` echoes every statement, procedure
    bodies included, so its output is shown only when something fails."""
    if not shutil.which("snow"):
        raise SystemExit("snow is not on PATH; install the Snowflake CLI first")
    script = "".join(f"{sql};\n" for sql in sqls)
    proc = subprocess.run(  # noqa: S603
        snow_command(connection, role), input=script, text=True, capture_output=True, check=False
    )
    if proc.returncode:
        sys.stdout.write(proc.stdout)
        sys.stderr.write(proc.stderr)
        print(
            f"snow sql failed (exit {proc.returncode}); nothing after the error ran",
            file=sys.stderr,
        )
    return proc.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--connection", default="default", help="a `snow` connection name")
    parser.add_argument("--role", help="role to deploy as (default: the connection's role)")
    parser.add_argument("--database", required=True)
    parser.add_argument("--schema", required=True)
    parser.add_argument(
        "--kind",
        choices=[*KINDS, "all"],
        default="tmdl",
        help="which procedure to create: tmdl (default, recommended), pbip (deprecated), "
        "tmdl-zip-url or pbip-zip-url (return a presigned download URL), preview or plan "
        "(the Snowsight app's procedures), or all",
    )
    parser.add_argument(
        "--procedure-name", default=None, help="a name other than the default (one --kind only)"
    )
    args = parser.parse_args(argv)
    if args.procedure_name and args.kind == "all":
        parser.error("--procedure-name needs a single --kind")

    setup, procedures = statements(
        render(
            TEMPLATE.read_text(encoding="utf-8"),
            {
                "database_name": args.database,
                "schema_name": args.schema,
                "source": "stage",
            },
        )
    )
    kinds = list(KINDS) if args.kind == "all" else [args.kind]

    names = []
    bodies = []
    for kind in kinds:
        sql, name = procedures[kind], _DEFAULT_PROCEDURE_NAMES[kind]
        if args.procedure_name:
            sql = sql.replace(f".{name}(", f".{args.procedure_name}(", 1)
            name = args.procedure_name
        names.append((kind, name))
        bodies.append(sql)
    with tempfile.TemporaryDirectory() as scratch:
        archive = package_zip(Path(scratch))
        put = (
            f"PUT 'file://{archive.as_posix()}' @{args.database}.{args.schema}.PBIPGEN_STAGE "
            "AUTO_COMPRESS = FALSE OVERWRITE = TRUE"
        )
        code = run_snow([*setup, put, *bodies], args.connection, args.role)
    if code:
        return code
    for kind, name in names:
        print(
            f"Deployed {args.database}.{args.schema}.{name}. Call it as: "
            + _USAGE[kind].format(name=name)
        )
    print(
        "The second argument is the storage mode (import, directQuery, dual or composite); "
        "an optional last argument is the pbipgen.yml overlay as a VARIANT, e.g. "
        "PARSE_JSON('{\"version\": 1}')."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
