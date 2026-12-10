# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Regenerate committed PBIP examples with deterministic, non-sensitive connection placeholders."""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from pbipgen.adapters.ossie.reader import load_ossie_file  # noqa: E402
from pbipgen.passes.build import build  # noqa: E402
from pbipgen.serialize.pbip import create_pbip  # noqa: E402

EXAMPLES = REPO / "examples"
CASES = (("tpch_semantic_model", "TPCH_ORDER_REVENUE_MODEL"),)
DEFAULT_SERVER = "account.snowflakecomputing.com"
DEFAULT_WAREHOUSE = "XSMALL"


def _different_files(expected: Path, actual: Path) -> list[str]:
    expected_files = {
        path.relative_to(expected).as_posix(): path.read_bytes()
        for path in expected.rglob("*")
        if path.is_file()
    }
    actual_files = {
        path.relative_to(actual).as_posix(): path.read_bytes()
        for path in actual.rglob("*")
        if path.is_file()
    }
    return sorted(
        path
        for path in expected_files.keys() | actual_files.keys()
        if expected_files.get(path) != actual_files.get(path)
    )


def _generate(root: Path, *, server: str, warehouse: str) -> None:
    for stem, _model_name in CASES:
        model = build(load_ossie_file(str(EXAMPLES / f"{stem}.yaml")))
        create_pbip(
            model,
            output_dir=root / stem,
            server=server,
            warehouse=warehouse,
            overwrite=True,
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", default=DEFAULT_SERVER)
    parser.add_argument("--warehouse", default=DEFAULT_WAREHOUSE)
    parser.add_argument(
        "--check", action="store_true", help="compare generated output without modifying examples"
    )
    args = parser.parse_args(argv)

    if args.check:
        with tempfile.TemporaryDirectory(prefix="pbipgen-examples-") as directory:
            generated_root = Path(directory)
            _generate(generated_root, server=args.server, warehouse=args.warehouse)
            differences: list[str] = []
            for stem, _model_name in CASES:
                differences.extend(
                    f"{stem}/{path}"
                    for path in _different_files(EXAMPLES / stem, generated_root / stem)
                )
        if differences:
            for path in sorted(differences):
                print(path)
            return 1
        print("committed examples are reproducible")
        return 0

    _generate(EXAMPLES, server=args.server, warehouse=args.warehouse)
    print(f"regenerated examples with server={args.server!r}, warehouse={args.warehouse!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
