# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Render the PBIP Studio setup SQL for review, and apply it only with --apply.

    uv run scripts/setup.py all --env-file .env.deploy           # print every stage
    uv run scripts/setup.py all --env-file .env.deploy --apply   # run them, each as its role
    uv run scripts/setup.py bootstrap --warehouse WH --grant-to-user ME
    uv run scripts/setup.py grants --service-owner OWNER --model-role MODELER \\
        --semantic-view-db MY_DB
    uv run scripts/setup.py egress --service-owner OWNER
    uv run scripts/setup.py secrets --env-file .env.deploy
    uv run scripts/setup.py sync --source stage --admin-role PBIPGEN_USER
    uv run scripts/setup.py grants ... --connection demo --role ACCOUNTADMIN --apply

Printing is the default so the SQL can be reviewed first. Applying runs `snow sql` on an
existing connection, switching role with `--role`; no connection file is ever written. Secret
values are read from the env file only by `secrets` (and `all`), are never printed, and reach
`snow` on stdin only.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import secrets as _random
import shutil
import subprocess
import sys
from pathlib import Path

SQL_DIR = Path(__file__).resolve().parent.parent / "sql"
WEB = SQL_DIR.parent / "web"
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
HOST = re.compile(r"^[A-Za-z0-9.*-]+(:\d+)?$")
EGRESS_HOSTS = ("login.microsoftonline.com", "api.fabric.microsoft.com", "api.powerbi.com")

# Secret name -> the env file keys it is read from, first non-empty wins. The PBIPGEN_PBI_* names
# are the ones `pbipgen publish` reads, so one env file can serve both.
SECRET_KEYS = {
    "FABRIC_TENANT_ID": ("FABRIC_TENANT_ID", "PBIPGEN_PBI_TENANT_ID"),
    "FABRIC_CLIENT_ID": ("FABRIC_CLIENT_ID", "PBIPGEN_PBI_CLIENT_ID"),
    "FABRIC_SP": ("FABRIC_SP", "PBIPGEN_PBI_CLIENT_SECRET"),
}
# Option -> env file key, for the non-secret settings `bootstrap`, `secrets` and `all` accept.
# A flag on the command line wins over the file, the file over the default.
SETTING_KEYS = {
    "connection": "PBIPGEN_CONNECTION",
    "database": "PBIPGEN_DATABASE",
    "schema": "PBIPGEN_SCHEMA",
    "warehouse": "PBIPGEN_WAREHOUSE",
    "admin_role": "PBIPGEN_ADMIN_ROLE",
    "service_owner": "PBIPGEN_SERVICE_OWNER_ROLE",
    "model_role": "PBIPGEN_USER_ROLE",
    "refresh_role": "PBIPGEN_REFRESH_ROLE",
    "semantic_view_db": "PBIPGEN_SEMANTIC_VIEW_DBS",
    "grant_to_user": "PBIPGEN_GRANT_TO_USERS",
    "extra_host": "PBIPGEN_EXTRA_HOSTS",
}
DEFAULTS = {
    "database": "PBIPGEN",
    "schema": "EXPORTS",
    "admin_role": "ACCOUNTADMIN",
    "service_owner": "PBIPGEN_OWNER",
    "model_role": "PBIPGEN_USER",
}
# The sync procedures read one JSON secret holding all three values, from the same env keys.
SYNC_SECRET = "PBIPGEN_FABRIC_SP"  # noqa: S105 -- the secret object's name, not a value
SYNC_SECRET_FIELDS = {
    "tenant_id": "FABRIC_TENANT_ID",
    "client_id": "FABRIC_CLIENT_ID",
    "client_secret": "FABRIC_SP",
}
STAGES = (
    "bootstrap",
    "procedures",
    "network-rule",
    "integration",
    "grants",
    "secrets",
    "sync-roles",
    "sync",
)


def _ident(value: str, flag: str) -> str:
    if not IDENT.match(value):
        raise SystemExit(f"{flag} must be a plain Snowflake identifier, got {value!r}")
    return value


def _block(text: str, name: str) -> tuple[str, str, str]:
    begin = re.search(rf"^-- begin {name}.*\n", text, re.M)
    end = re.search(rf"^-- end {name}\n", text, re.M)
    if not begin or not end:
        raise SystemExit(f"sql template is missing the {name!r} block")
    return text[: begin.start()], text[begin.end() : end.start()], text[end.end() :]


def _fill(text: str, values: dict[str, str]) -> str:
    return re.sub(r"\{\{ (\w+) \}\}", lambda m: values[m.group(1)], text)


def render_bootstrap(
    database: str,
    schema: str,
    service_owner: str,
    model_role: str,
    warehouse: str,
    users: list[str],
    refresh_role: str | None = None,
) -> str:
    base = {
        "database": _ident(database, "--database"),
        "schema": _ident(schema, "--schema"),
        "service_owner": _ident(service_owner, "--service-owner"),
        "model_role": _ident(model_role, "--model-role"),
        "warehouse": _ident(warehouse, "--warehouse"),
    }
    text = (SQL_DIR / "bootstrap.sql").read_text(encoding="utf-8")
    head, refresh, rest = _block(text, "refresh role")
    _, per_user, tail = _block(rest, "per user")
    parts = [_fill(head, base)]
    if refresh_role:
        parts.append(
            _fill(refresh, {**base, "refresh_role": _ident(refresh_role, "--refresh-role")})
        )
    parts += [_fill(per_user, {**base, "user": _ident(u, "--grant-to-user")}) for u in users]
    parts.append(_fill(tail, base))
    return "".join(parts)


def render_grants(
    database: str,
    schema: str,
    service_owner: str,
    model_role: str,
    semantic_dbs: list[str],
    refresh_role: str | None = None,
) -> str:
    base = {
        "database": _ident(database, "--database"),
        "schema": _ident(schema, "--schema"),
        "service_owner": _ident(service_owner, "--service-owner"),
        "model_role": _ident(model_role, "--model-role"),
    }
    dbs = [_ident(d, "--semantic-view-db") for d in semantic_dbs]
    text = (SQL_DIR / "grants.sql").read_text(encoding="utf-8")
    head, per_db, rest = _block(text, "per semantic view database")
    _, refresh, tail = _block(rest, "refresh role")
    parts = [_fill(head, base)]
    parts += [_fill(per_db, {**base, "semantic_db": d}) for d in dbs]
    if refresh_role:
        role = _ident(refresh_role, "--refresh-role")
        parts += [_fill(refresh, {**base, "semantic_db": d, "refresh_role": role}) for d in dbs]
    parts.append(_fill(tail, base))
    return "".join(parts)


def render_egress_parts(
    database: str, schema: str, extra_hosts: list[str], service_owner: str | None = None
) -> tuple[str, str]:
    """(network rule, integration): the schema owner runs the first, an admin the second."""
    for host in extra_hosts:
        if not HOST.match(host):
            raise SystemExit(f"--extra-host must be a host name, got {host!r}")
    listed = (*EGRESS_HOSTS, *extra_hosts)
    hosts = ", ".join(f"'{h}'" for h in listed)
    values = {
        "database": _ident(database, "--database"),
        "schema": _ident(schema, "--schema"),
        "hosts": hosts,
    }
    text = (SQL_DIR / "egress.sql").read_text(encoding="utf-8")
    rule, integration, rest = _block(text, "integration")
    _, owner, tail = _block(rest, "service owner")
    admin = _fill(integration, values)
    if service_owner:
        admin += _fill(owner, {"service_owner": _ident(service_owner, "--service-owner")})
    note = f"-- egress hosts ({len(listed)}): {', '.join(listed)}\n"
    return note + _fill(rule, values), admin + _fill(tail, values)


def render_egress(
    database: str, schema: str, extra_hosts: list[str], service_owner: str | None = None
) -> str:
    return "".join(render_egress_parts(database, schema, extra_hosts, service_owner))


def read_env_file(path: Path) -> dict[str, str]:
    """KEY=VALUE lines (optional `export `, optional quotes). Values never leave this process
    except through `_apply`'s stdin."""
    if not path.is_file():
        raise SystemExit(f"--env-file {path} does not exist")
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def _quote(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def render_secrets(
    database: str,
    schema: str,
    env: dict[str, str],
    source: str,
    *,
    rotate: bool = False,
) -> tuple[str, str, list[str]]:
    """(SQL to run, SQL to show, values to redact). The shown SQL holds no value at all."""
    fqn = f"{_ident(database, '--database')}.{_ident(schema, '--schema')}"
    run: list[str] = []
    shown: list[str] = []
    values: list[str] = []
    for name, keys in SECRET_KEYS.items():
        key = next((k for k in keys if env.get(k)), None)
        if key is None:
            shown.append(f"-- {name}: skipped, none of {', '.join(keys)} is set in {source}")
            continue
        stmt = f"CREATE OR REPLACE SECRET {fqn}.{name} TYPE = GENERIC_STRING SECRET_STRING = "
        run.append(stmt + _quote(env[key]) + ";")
        shown.append(stmt + f"'<{key} from {source}>';")
        values.append(env[key])
    found = {
        field: next((env[k] for k in SECRET_KEYS[name] if env.get(k)), None)
        for field, name in SYNC_SECRET_FIELDS.items()
    }
    stmt = f"CREATE OR REPLACE SECRET {fqn}.{SYNC_SECRET} TYPE = GENERIC_STRING SECRET_STRING = "
    if all(found.values()):
        blob = json.dumps(found)
        run.append(stmt + _quote(blob) + ";")
        shown.append(stmt + "'<JSON of tenant_id, client_id, client_secret from the keys above>';")
        values.append(blob)
    else:
        shown.append(f"-- {SYNC_SECRET}: skipped, sync needs all three FABRIC_* values")
    session_key = _random.token_urlsafe(48)
    verb = "CREATE OR REPLACE SECRET" if rotate else "CREATE SECRET IF NOT EXISTS"
    stmt = f"{verb} {fqn}.SESSION_KEY TYPE = GENERIC_STRING SECRET_STRING = "
    run.append(stmt + _quote(session_key) + ";")
    shown.append(stmt + "'<random, generated now>';" + ("" if rotate else "  -- kept if present"))
    values.append(session_key)
    shown.append("-- Secrets mount only when the service starts: redeploy after changing one.")
    return "\n".join(run) + "\n", "\n".join(shown) + "\n", values


def _deploy_tool() -> object:
    path = Path(__file__).resolve().parents[3] / "tools" / "deploy_sproc.py"
    spec = importlib.util.spec_from_file_location("deploy_sproc", path)
    if not spec or not spec.loader:
        raise SystemExit(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def render_sync(
    database: str,
    schema: str,
    source: str,
    version: str,
    repo: str,
    ref: str,
    viewer_roles: list[str],
    admin_roles: list[str],
) -> str:
    """sql/sync.sql rendered by the deploy tool's template subset, plus the role grants."""
    values = {
        "database_name": _ident(database, "--database"),
        "schema_name": _ident(schema, "--schema"),
        "source": source,
        "version": version,
        "repo": repo,
        "ref": ref,
    }
    template = (SQL_DIR.parents[2] / "sql" / "sync.sql").read_text(encoding="utf-8")
    text = _deploy_tool().render(template, values)  # type: ignore[attr-defined]
    for flag, role_name, roles in (
        ("--viewer-role", "PBIPGEN_SYNC_VIEWER", viewer_roles),
        ("--admin-role", "PBIPGEN_SYNC_ADMIN", admin_roles),
    ):
        for role in roles:
            text += f"GRANT ROLE {role_name} TO ROLE {_ident(role, flag)};\n"
    return text


def render_sync_parts(
    database: str,
    schema: str,
    service_owner: str,
    warehouse: str,
    admin_roles: list[str],
    source: str = "stage",
) -> tuple[str, str]:
    """(admin SQL, owner SQL) for installing sync next to the app, sharing its objects.

    The admin creates the sync roles, lets the app's PBIPGEN_FABRIC integration use the
    PBIPGEN_FABRIC_SP secret (the sync procedures name both), and grants the account-level
    privileges. The service owner then creates the sync tables and procedures in the app schema it
    owns, so nothing there is owned by the admin role.
    """
    db, sch = _ident(database, "--database"), _ident(schema, "--schema")
    owner, wh = _ident(service_owner, "--service-owner"), _ident(warehouse, "--warehouse")
    rendered = render_sync(db, sch, source, "", "", "", [], [])
    split = rendered.find(f"CREATE SCHEMA IF NOT EXISTS {db}.PBIPGEN_SYNC_SCRATCH;")
    if split < 0:
        raise SystemExit("sql/sync.sql no longer starts its objects with the scratch schema")
    roles = rendered[:split]
    roles = roles[roles.index("CREATE ROLE IF NOT EXISTS PBIPGEN_SYNC_VIEWER;") :]
    admin = [
        roles.rstrip(),
        f"ALTER EXTERNAL ACCESS INTEGRATION PBIPGEN_FABRIC SET ALLOWED_AUTHENTICATION_SECRETS"
        f" = ({db}.{sch}.{SYNC_SECRET});",
        "GRANT USAGE ON INTEGRATION PBIPGEN_FABRIC TO ROLE PBIPGEN_SYNC_OWNER;",
        "GRANT EXECUTE TASK ON ACCOUNT TO ROLE PBIPGEN_SYNC_OWNER;",
        # SAVE_SYNC_JOB runs with owner's rights, so the service owner owns and resumes each task.
        f"GRANT EXECUTE TASK ON ACCOUNT TO ROLE {owner};",
        f"GRANT USAGE ON WAREHOUSE {wh} TO ROLE PBIPGEN_SYNC_OWNER;",
    ]
    for role in dict.fromkeys([owner, *admin_roles]):
        admin.append(f"GRANT ROLE PBIPGEN_SYNC_ADMIN TO ROLE {_ident(role, '--admin-role')};")
    owned = [
        f"GRANT USAGE ON DATABASE {db} TO ROLE PBIPGEN_SYNC_VIEWER;",
        f"GRANT USAGE ON DATABASE {db} TO ROLE PBIPGEN_SYNC_OWNER;",
        f"GRANT READ ON SECRET {db}.{sch}.{SYNC_SECRET} TO ROLE PBIPGEN_SYNC_OWNER;",
        rendered[split:].rstrip(),
    ]
    return "\n".join(admin) + "\n", "\n".join(owned) + "\n"


def _apply(
    sql: str, connection: str, role: str | None = None, redact: list[str] | None = None
) -> int:
    """Run `sql` through `snow sql` on stdin. `snow` echoes each statement, so with `redact` its
    output is captured and every listed value replaced before it is shown."""
    if not shutil.which("snow"):
        raise SystemExit("snow is not on PATH; install the Snowflake CLI first")
    cmd = ["snow", "sql", "-c", connection, "--enable-templating", "NONE", "-i"]
    if role:
        cmd[4:4] = ["--role", _ident(role, "--role")]
    if not redact:
        return subprocess.run(cmd, input=sql, text=True, check=False).returncode  # noqa: S603
    proc = subprocess.run(cmd, input=sql, text=True, capture_output=True, check=False)  # noqa: S603
    for stream, text in ((sys.stdout, proc.stdout), (sys.stderr, proc.stderr)):
        for value in sorted(redact, key=len, reverse=True):
            text = text.replace(value, "****")
        stream.write(text)
    return proc.returncode


def _settings(args: argparse.Namespace) -> argparse.Namespace:
    """Fill unset options from --env-file, then from DEFAULTS. Lists come comma-separated."""
    env = read_env_file(Path(args.env_file)) if getattr(args, "env_file", None) else {}
    for dest, key in SETTING_KEYS.items():
        if not hasattr(args, dest) or getattr(args, dest) not in (None, []):
            continue
        value = env.get(key, "")
        if isinstance(getattr(args, dest), list):
            setattr(args, dest, [v.strip() for v in value.split(",") if v.strip()])
        else:
            setattr(args, dest, value or DEFAULTS.get(dest))
    args.env = env
    return args


def _app_yml_mismatch(database: str, schema: str, warehouse: str | None) -> list[str]:
    """web/app.yml names the database, schema and warehouse too; say if they differ."""
    path = WEB / "app.yml"
    if not path.is_file():
        return []
    text = path.read_text(encoding="utf-8")
    notes = []
    for key, want in (("database", database), ("schema", schema), ("query_warehouse", warehouse)):
        match = re.search(rf"^{key}:\s*(\S+)", text, re.M)
        if want and match and match.group(1).upper() != want.upper():
            notes.append(f"web/app.yml has {key}: {match.group(1)}, not {want}; edit it to match")
    return notes


def _procedures_stage(args: argparse.Namespace) -> tuple[list[str], str]:
    argv = ["--connection", args.connection or "<connection>", "--role", args.service_owner]
    argv += ["--database", args.database, "--schema", args.schema, "--kind", "all"]
    shown = (
        "-- runs: uv run tools/deploy_sproc.py " + " ".join(argv) + "\n"
        "-- (renders sql/install.sql with source => 'stage', uploads this checkout's pbipgen/ to\n"
        f"-- @{args.database}.{args.schema}.PBIPGEN_STAGE and creates every procedure)\n"
    )
    return argv, shown


def run_all(args: argparse.Namespace) -> int:
    if not args.semantic_view_db:
        raise SystemExit(
            "all needs --semantic-view-db (or PBIPGEN_SEMANTIC_VIEW_DBS in the env file)"
        )
    if not args.warehouse:
        raise SystemExit("all needs --warehouse (or PBIPGEN_WAREHOUSE in --env-file)")
    wanted = args.stage or list(STAGES)
    rule, integration = render_egress_parts(
        args.database, args.schema, args.extra_host, args.service_owner
    )
    sproc_argv, sproc_shown = _procedures_stage(args)
    source = Path(args.env_file).name if args.env_file else ""
    secrets_sql, secrets_shown, redact = (
        render_secrets(args.database, args.schema, args.env, source, rotate=args.rotate)
        if args.env_file
        else ("", "-- skipped: pass --env-file with the FABRIC_* keys\n", [])
    )
    owner, admin = args.service_owner, args.admin_role
    sync_admin, sync_owned = render_sync_parts(
        args.database, args.schema, owner, args.warehouse, [args.model_role]
    )
    plan = {
        "bootstrap": (
            admin,
            render_bootstrap(
                args.database,
                args.schema,
                owner,
                args.model_role,
                args.warehouse,
                args.grant_to_user,
                args.refresh_role,
            ),
        ),
        "procedures": (owner, sproc_shown),
        "network-rule": (owner, rule),
        "integration": (admin, integration),
        "grants": (
            admin,
            render_grants(
                args.database,
                args.schema,
                owner,
                args.model_role,
                args.semantic_view_db,
                args.refresh_role,
            ),
        ),
        "secrets": (owner, secrets_shown),
        "sync-roles": (admin, sync_admin),
        "sync": (owner, sync_owned),
    }
    for note in _app_yml_mismatch(args.database, args.schema, args.warehouse):
        print(f"-- WARNING: {note}", file=sys.stderr)
    if not args.grant_to_user:
        print(
            "-- note: no --grant-to-user, so bootstrap grants the new roles to nobody; "
            "the later stages need them on your user",
            file=sys.stderr,
        )
    for number, stage in enumerate(wanted, 1):
        role, shown = plan[stage]
        print(f"-- ===== stage {number}/{len(wanted)}: {stage} (as role {role}) =====")
        print(shown)
        if not args.apply:
            continue
        if stage == "procedures":
            code = _deploy_tool().main(sproc_argv)  # type: ignore[attr-defined]
        elif stage == "secrets":
            code = _apply(secrets_sql, args.connection, role, redact) if secrets_sql else 0
        else:
            code = _apply(shown, args.connection, role)
        if code:
            print(
                f"-- stage {stage} failed (exit {code}); later stages were not run", file=sys.stderr
            )
            return code
    if not args.apply:
        print(
            "-- Printed only. Review it, then re-run with --connection <name> --apply.",
            file=sys.stderr,
        )
    else:
        print(
            "-- Done. Next: uv run apps/snowsight-pbip/scripts/deploy.py deploy "
            f"--connection {args.connection} --role {owner}"
        )
    return 0


def _common(p: argparse.ArgumentParser, *, settings: bool = False) -> None:
    default = None if settings else "PBIPGEN"
    p.add_argument("--database", default=default)
    p.add_argument("--schema", default=None if settings else "EXPORTS")
    p.add_argument("--connection", help="snow connection name (needed with --apply)")
    p.add_argument("--role", help="role to run as (default: the connection's role)")
    p.add_argument("--apply", action="store_true", help="run the SQL instead of only printing it")
    if settings:
        p.add_argument(
            "--env-file",
            help="KEY=VALUE file for unset options (see .env.example); `secrets` and `all` "
            "also read the FABRIC_* values from it, without printing them",
        )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)

    grants = sub.add_parser("grants", help="the app's grants and CALLER grants (sql/grants.sql)")
    _common(grants)
    grants.add_argument(
        "--service-owner", required=True, help="role that owns the PBIP_STUDIO service"
    )
    grants.add_argument("--model-role", required=True, help="role that may use the app")
    grants.add_argument("--semantic-view-db", action="append", default=[], required=True)
    grants.add_argument("--refresh-role", help="Fabric dataset refresh role (publish --refresh)")

    egress = sub.add_parser("egress", help="the Fabric network rule and integration")
    _common(egress)
    egress.add_argument(
        "--extra-host",
        action="append",
        default=[],
        help="e.g. wabi-<region>-redirect.analysis.windows.net:443",
    )
    egress.add_argument("--service-owner", help="also grant it USAGE on the integration")

    bootstrap = sub.add_parser("bootstrap", help="roles, database and schema (sql/bootstrap.sql)")
    secrets = sub.add_parser("secrets", help="the app's secrets, from --env-file")
    every = sub.add_parser("all", help="every stage in order, each as its own role")
    for p in (bootstrap, secrets, every):
        _common(p, settings=True)
    for p in (bootstrap, every):
        p.add_argument("--warehouse", help="warehouse the roles may use (match web/app.yml)")
        p.add_argument("--service-owner", help="default PBIPGEN_OWNER")
        p.add_argument("--model-role", help="default PBIPGEN_USER")
        p.add_argument("--refresh-role", help="also create a Fabric dataset refresh role")
        p.add_argument("--grant-to-user", action="append", default=[], help="user given both roles")
    for p in (secrets, every):
        p.add_argument(
            "--rotate", action="store_true", help="replace SESSION_KEY too (signs everyone out)"
        )
    every.add_argument("--admin-role", help="role for bootstrap, integration and grants")
    every.add_argument("--semantic-view-db", action="append", default=[])
    every.add_argument("--extra-host", action="append", default=[])
    every.add_argument(
        "--stage", action="append", choices=STAGES, help="run only these stages (repeatable)"
    )

    sync = sub.add_parser("sync", help="install the bidirectional sync objects (sql/sync.sql)")
    _common(sync)
    sync.add_argument("--source", choices=("git", "pypi", "stage"), default="stage")
    sync.add_argument("--version", default="", help="pbipgen version (source pypi)")
    sync.add_argument("--repo", default="", help="git repository stage (source git)")
    sync.add_argument("--ref", default="", help="git ref (source git)")
    sync.add_argument("--viewer-role", action="append", default=[])
    sync.add_argument("--admin-role", action="append", default=[])
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command in ("bootstrap", "secrets", "all"):
        args = _settings(args)
    if args.apply and not args.connection:
        raise SystemExit("--apply needs --connection")
    if args.command == "all":
        return run_all(args)
    redact: list[str] = []
    if args.command == "grants":
        sql = render_grants(
            args.database,
            args.schema,
            args.service_owner,
            args.model_role,
            args.semantic_view_db,
            args.refresh_role,
        )
    elif args.command == "bootstrap":
        if not args.warehouse:
            raise SystemExit("bootstrap needs --warehouse (or PBIPGEN_WAREHOUSE in --env-file)")
        sql = render_bootstrap(
            args.database,
            args.schema,
            args.service_owner,
            args.model_role,
            args.warehouse,
            args.grant_to_user,
            args.refresh_role,
        )
    elif args.command == "secrets":
        if not args.env_file:
            raise SystemExit("secrets needs --env-file")
        run, sql, redact = render_secrets(
            args.database, args.schema, args.env, Path(args.env_file).name, rotate=args.rotate
        )
    elif args.command == "sync":
        sql = render_sync(
            args.database,
            args.schema,
            args.source,
            args.version,
            args.repo,
            args.ref,
            args.viewer_role,
            args.admin_role,
        )
    else:
        sql = render_egress(args.database, args.schema, args.extra_host, args.service_owner)
    print(sql)
    if not args.apply:
        print(
            "-- Printed only. Review it, then re-run with --connection <name> --apply.",
            file=sys.stderr,
        )
        return 0
    if args.command == "secrets":
        return _apply(run, args.connection, args.role, redact)
    return _apply(sql, args.connection, args.role)


if __name__ == "__main__":
    raise SystemExit(main())
