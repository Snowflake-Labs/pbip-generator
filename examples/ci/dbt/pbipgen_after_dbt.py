#!/usr/bin/env python3
# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Regenerate a Power BI project for every semantic view the last `dbt build` materialized.

Run after `dbt build` (or `dbt run`), from the dbt project directory:

    dbt build && python pbipgen_after_dbt.py --warehouse REPORTING_WH --output-dir ../pbip

Semantic views are the models with `materialized='semantic_view'` (the `dbt_semantic_view`
package). By default only those that succeeded in this run are regenerated, read from
`target/run_results.json`; `--all` takes every one in `target/manifest.json`. Each goes through
`pbipgen generate --merge-into` when its project exists, so your own measures and pages survive.
Standard library only; needs `pbipgen[snowflake]` on PATH and a `connections.toml` connection.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def semantic_views(target: Path, *, everything: bool) -> list[str]:
    """`DB.SCHEMA.NAME` of the semantic-view models, sorted, from dbt's target/ artifacts."""
    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    nodes = {
        uid: node
        for uid, node in manifest["nodes"].items()
        if node.get("resource_type") == "model"
        and node.get("config", {}).get("materialized") == "semantic_view"
    }
    if not everything:
        results = json.loads((target / "run_results.json").read_text(encoding="utf-8"))
        built = {r["unique_id"] for r in results["results"] if r.get("status") == "success"}
        nodes = {uid: node for uid, node in nodes.items() if uid in built}
    return sorted(
        f"{n['database']}.{n['schema']}.{n.get('alias') or n['name']}".upper()
        for n in nodes.values()
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--target", default="target", help="dbt's target/ directory")
    parser.add_argument("--all", action="store_true", help="every semantic view, not just built")
    parser.add_argument("--output-dir", default="pbip", help="one project per view under here")
    parser.add_argument("--warehouse", required=True)
    parser.add_argument("--connection", default="default")
    parser.add_argument("--config", default="", help="a pbipgen.yml overlay")
    parser.add_argument("--mode", default="directQuery")
    parser.add_argument("--fail-on", default="error", choices=["error", "warning", ""])
    args = parser.parse_args(argv)

    status = 0
    for view in semantic_views(Path(args.target), everything=args.all):
        project = Path(args.output_dir) / view.rsplit(".", 1)[-1]
        destination = ["--merge-into" if project.is_dir() else "--output-dir", str(project)]
        command = [
            "pbipgen",
            "generate",
            view,
            "--connection",
            args.connection,
            "--warehouse",
            args.warehouse,
            "--mode",
            args.mode,
            *destination,
        ]
        if args.config:
            command += ["--config", args.config]
        if args.fail_on:
            command += ["--fail-on", args.fail_on]
        print(f"pbipgen: {view} -> {project}", file=sys.stderr)
        status = max(status, subprocess.run(command, check=False).returncode)  # noqa: S603
    return status


if __name__ == "__main__":
    raise SystemExit(main())
