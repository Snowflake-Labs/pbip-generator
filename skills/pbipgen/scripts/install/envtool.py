# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Env-file helpers for the install scripts. Standard library only.

    envtool.py keys FILE                          # key names, never values
    envtool.py get FILE KEY                       # one non-secret PBIPGEN_* value
    envtool.py map --src FILE --dst FILE [--force] [--set K=V] PAIR...
                                                  # PAIR is SRC=DST or KEY (same name both sides)
    envtool.py set FILE KEY VALUE [--append]      # non-secret keys only
    envtool.py discover-dbs                       # stdin: `snow sql --format json` rows
    envtool.py find-hosts                         # stdin: log text -> Fabric redirect hosts
    envtool.py check-appyml --env FILE --app-yml PATH

Secret values are copied between files without ever being printed, and the written file is mode
600. `get` and `set` refuse anything that is not a plain PBIPGEN_* setting.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
REDIRECT_HOST = re.compile(r"wabi-[a-z0-9-]+-redirect\.analysis\.windows\.net")
SECRET_HINTS = ("SECRET", "CLIENT", "TENANT", "PASSWORD", "TOKEN", "KEY", "PBIPGEN_PBI_")
DEFAULTS = {"PBIPGEN_DATABASE": "PBIPGEN", "PBIPGEN_SCHEMA": "EXPORTS"}


def read_env(path: Path) -> dict[str, str]:
    if not path.is_file():
        raise SystemExit(f"{path} does not exist")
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


def is_plain_setting(key: str) -> bool:
    return key.startswith("PBIPGEN_") and not any(h in key for h in SECRET_HINTS)


def _fmt(key: str, value: str) -> str:
    if re.search(r"[\s#'\"]", value):
        quote = "'" if '"' in value else '"'
        value = f"{quote}{value}{quote}"
    return f"{key}={value}"


def write_env(path: Path, values: dict[str, str], *, force: bool = False) -> None:
    if path.exists() and not force:
        raise SystemExit(f"{path} exists; pass --force to overwrite it")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write("".join(_fmt(k, v) + "\n" for k, v in values.items()))
    os.chmod(path, 0o600)


def cmd_map(args: argparse.Namespace) -> int:
    src = read_env(Path(args.src))
    out: dict[str, str] = {}
    for pair in args.pairs:
        from_key, _, to_key = pair.partition("=")
        to_key = to_key or from_key
        if not KEY.match(from_key) or not KEY.match(to_key):
            raise SystemExit(f"not a key name: {pair!r}")
        if not src.get(from_key):
            raise SystemExit(f"{from_key} is not set in {args.src}")
        out[to_key] = src[from_key]
    for item in args.set:
        key, sep, value = item.partition("=")
        if not sep or not KEY.match(key):
            raise SystemExit(f"--set needs KEY=VALUE, got {key!r}")
        if not is_plain_setting(key):
            raise SystemExit(f"--set only takes plain PBIPGEN_* settings, not {key}")
        out[key] = value
    write_env(Path(args.dst), out, force=args.force)
    print(f"wrote {args.dst} (mode 600) with keys: {', '.join(out)}")
    return 0


def cmd_set(args: argparse.Namespace) -> int:
    if not is_plain_setting(args.key):
        raise SystemExit(f"{args.key} is not a plain PBIPGEN_* setting")
    path = Path(args.file)
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    current = read_env(path) if path.is_file() else {}
    value = args.value
    if args.append and current.get(args.key):
        have = [v for v in current[args.key].split(",") if v]
        if value not in have:
            value = ",".join([*have, value])
        else:
            value = current[args.key]
    new = _fmt(args.key, value)
    pattern = re.compile(rf"^(export\s+)?{re.escape(args.key)}\s*=")
    for i, line in enumerate(lines):
        if pattern.match(line.strip()):
            lines[i] = new
            break
    else:
        lines.append(new)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    print(f"set {args.key} in {path}")
    return 0


def discover_dbs(text: str) -> list[str]:
    """Database names from `SHOW SEMANTIC VIEWS` JSON rows (key case does not matter)."""
    start = text.find("[")
    rows = json.loads(text[start:]) if start >= 0 else []
    names = set()
    for row in rows:
        lowered = {str(k).lower(): v for k, v in row.items()}
        name = lowered.get("database_name")
        if name:
            names.add(str(name))
    return sorted(names)


def find_hosts(text: str) -> list[str]:
    return sorted(set(REDIRECT_HOST.findall(text)))


def appyml_mismatches(env: dict[str, str], app_yml: str) -> list[str]:
    wanted = {
        "database": env.get("PBIPGEN_DATABASE") or DEFAULTS["PBIPGEN_DATABASE"],
        "schema": env.get("PBIPGEN_SCHEMA") or DEFAULTS["PBIPGEN_SCHEMA"],
        "query_warehouse": env.get("PBIPGEN_WAREHOUSE", ""),
    }
    notes = []
    for key, want in wanted.items():
        match = re.search(rf"^{key}:\s*(\S+)", app_yml, re.M)
        if want and match and match.group(1).upper() != want.upper():
            notes.append(f"app.yml has {key}: {match.group(1)}, the env file says {want}")
    return notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    keys = sub.add_parser("keys")
    keys.add_argument("file")
    get = sub.add_parser("get")
    get.add_argument("file")
    get.add_argument("key")
    mapper = sub.add_parser("map")
    mapper.add_argument("--src", required=True)
    mapper.add_argument("--dst", required=True)
    mapper.add_argument("--force", action="store_true")
    mapper.add_argument("--set", action="append", default=[])
    mapper.add_argument("pairs", nargs="*")
    setter = sub.add_parser("set")
    setter.add_argument("file")
    setter.add_argument("key")
    setter.add_argument("value")
    setter.add_argument("--append", action="store_true")
    sub.add_parser("discover-dbs")
    sub.add_parser("find-hosts")
    check = sub.add_parser("check-appyml")
    check.add_argument("--env", required=True)
    check.add_argument("--app-yml", required=True)
    args = parser.parse_args(argv)

    if args.command == "keys":
        print("\n".join(read_env(Path(args.file))))
    elif args.command == "get":
        if not is_plain_setting(args.key):
            raise SystemExit(f"{args.key} is not a plain PBIPGEN_* setting")
        print(read_env(Path(args.file)).get(args.key, ""))
    elif args.command == "map":
        return cmd_map(args)
    elif args.command == "set":
        return cmd_set(args)
    elif args.command == "discover-dbs":
        print(",".join(discover_dbs(sys.stdin.read())))
    elif args.command == "find-hosts":
        print("\n".join(find_hosts(sys.stdin.read())))
    else:
        notes = appyml_mismatches(
            read_env(Path(args.env)), Path(args.app_yml).read_text(encoding="utf-8")
        )
        print("\n".join(notes))
        return 1 if notes else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
