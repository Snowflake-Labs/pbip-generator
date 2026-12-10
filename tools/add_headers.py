# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Add (or, with --check, verify) the SPDX licence header on every tracked source file.

    uv run tools/add_headers.py          # insert missing headers in place
    uv run tools/add_headers.py --check  # exit 1 and list files missing one (pre-commit, CI)

A header is the two lines in `HEADER_LINES`, in the file's comment syntax, at the very top --
after a shebang line if there is one. Files that already carry the SPDX identifier anywhere in
their first five lines are left alone, so the tool is idempotent.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

HEADER_LINES = ("Copyright 2026 Snowflake Inc.", "SPDX-License-Identifier: Apache-2.0")
SPDX_MARKER = "SPDX-License-Identifier:"

# Suffix -> line-comment prefix. Only hand-written source and config; generated output, JSON
# (no comment syntax) and vendored third-party files are out of scope.
COMMENT_PREFIX: dict[str, str] = {
    ".py": "# ",
    ".ps1": "# ",
    ".sh": "# ",
    ".yml": "# ",
    ".yaml": "# ",
    ".sql": "-- ",
    ".toml": "# ",
    ".ts": "// ",
    ".tsx": "// ",
    ".mjs": "// ",
}

# Paths that keep their upstream form (third-party, or not ours to relicense).
EXCLUDED_PREFIXES: tuple[str, ...] = ("tests/data/schemas/", "pbipgen/adapters/ossie/schema/")
EXCLUDED_FILES: frozenset[str] = frozenset({"uv.lock"})


def tracked_files(root: Path = REPO_ROOT) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],  # noqa: S607
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return sorted(p for p in out.split("\0") if p)


def in_scope(relpath: str) -> bool:
    if relpath in EXCLUDED_FILES or relpath.startswith(EXCLUDED_PREFIXES):
        return False
    return Path(relpath).suffix in COMMENT_PREFIX


def has_header(text: str) -> bool:
    return any(SPDX_MARKER in line for line in text.splitlines()[:5])


def with_header(text: str, suffix: str) -> str:
    prefix = COMMENT_PREFIX[suffix]
    header = "".join(f"{prefix}{line}\n" for line in HEADER_LINES)
    if text.startswith("#!"):
        first, _, rest = text.partition("\n")
        return f"{first}\n{header}{rest}"
    return header + text


def missing_headers(root: Path = REPO_ROOT) -> list[str]:
    missing = []
    for relpath in tracked_files(root):
        path = root / relpath
        if not in_scope(relpath) or not path.is_file():
            continue
        if not has_header(path.read_text(encoding="utf-8")):
            missing.append(relpath)
    return missing


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="verify only; exit 1 on any miss")
    args = parser.parse_args(argv)

    missing = missing_headers()
    if args.check:
        for relpath in missing:
            print(f"missing SPDX header: {relpath}")
        return 1 if missing else 0
    for relpath in missing:
        path = REPO_ROOT / relpath
        text = path.read_text(encoding="utf-8")
        path.write_text(with_header(text, path.suffix), encoding="utf-8", newline="\n")
        print(f"added header: {relpath}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
