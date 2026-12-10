# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Deploy PBIP Studio with the right Snowflake CLI, from the right directory.

uv run scripts/deploy.py deploy --connection demo --role PBIPGEN_OWNER
uv run scripts/deploy.py logs --connection demo --since 30m

`deploy` runs `snow app deploy` as `--role` (default: the connection's role) and then the
read-only diagnose checks for the app, as `--diagnose-role` (default: the same role). Pass
`--no-diagnose` to skip them.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"
DIAGNOSE = WEB.parents[2] / "skills" / "pbipgen" / "scripts" / "diagnose.py"
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
MIN_SNOW = (3, 34)


def snow_version() -> tuple[int, ...]:
    exe = shutil.which("snow")
    if not exe:
        raise SystemExit("snow is not on PATH. Install the Snowflake CLI (3.34 or newer).")
    out = subprocess.run([exe, "--version"], capture_output=True, text=True, check=False).stdout  # noqa: S603
    match = re.search(r"(\d+)\.(\d+)", out)
    if not match:
        raise SystemExit(f"Could not read the snow version from {out!r}")
    return int(match.group(1)), int(match.group(2))


def require_snow() -> None:
    found = snow_version()
    if found < MIN_SNOW:
        have = ".".join(map(str, found))
        want = ".".join(map(str, MIN_SNOW))
        raise SystemExit(
            f"snow {have} is too old for `snow app`; need {want}+. "
            "Check `which -a snow` for a newer install."
        )


def _role(value: str) -> str:
    if not IDENT.match(value):
        raise argparse.ArgumentTypeError(f"not a plain identifier: {value!r}")
    return value


def diagnose(connection: str, role: str | None) -> int:
    """The skill's read-only app checks; they print PASS, FAIL or SKIP lines."""
    if not DIAGNOSE.is_file():
        print(f"(diagnose skipped: {DIAGNOSE} not found)")
        return 0
    cmd = [sys.executable, str(DIAGNOSE), "--path", "app", "--connection", connection]
    if role:
        cmd += ["--role", role]
    print("Checking the deployment (read-only):")
    return subprocess.run(cmd, check=False).returncode  # noqa: S603


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    deploy = sub.add_parser("deploy")
    deploy.add_argument("--connection", required=True)
    deploy.add_argument("--role", type=_role, help="role that owns the service")
    deploy.add_argument("--diagnose-role", type=_role, help="role for the checks afterwards")
    deploy.add_argument("--no-diagnose", action="store_true", help="skip the checks afterwards")
    logs = sub.add_parser("logs")
    logs.add_argument("--connection", required=True)
    logs.add_argument("--role", type=_role)
    logs.add_argument("--since", default="30m")
    args = parser.parse_args(argv)
    require_snow()
    role = ["--role", args.role] if args.role else []
    if args.command == "deploy":
        cmd = ["snow", "app", "deploy", "-c", args.connection, *role]
    else:
        cmd = ["snow", "app", "events", "-c", args.connection, *role, "--since", args.since]
    code = subprocess.run(cmd, cwd=WEB, check=False).returncode  # noqa: S603
    if args.command == "deploy" and code == 0:
        print(
            "Deployed. Secrets mount only at service start, "
            "so this redeploy applied any you changed."
        )
        if not args.no_diagnose:
            if diagnose(args.connection, args.diagnose_role or args.role):
                print("Some checks failed; each FAIL line names the troubleshooting section.")
                return 1
        print("Next: open the app and check /diagnostics.")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
