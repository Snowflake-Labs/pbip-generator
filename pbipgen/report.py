# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Diagnostics as text, JSON or SARIF 2.1.0 -- the CLI's `--diagnostics-format`.

`text` is `Diagnostic.format()`, unchanged. `json` is one object per diagnostic, for scripts.
`sarif` is what GitHub code scanning (and Azure DevOps' SARIF viewer) ingest, so a refused metric
shows up as an annotation on the pull request that introduced it.

A diagnostic's `subject` is a semantic-view object, not a file, so every SARIF result is anchored
to one caller-chosen artifact (`anchor`: the DDL or overlay file the view comes from, or the
fixture `validate` read) and carries the subject as a logical location. Rules are the whole `Code`
catalogue, not just the codes that fired, so the rule set is the same on every run. Output is
sorted and has no timestamp: the same diagnostics give the same bytes.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from pbipgen import __version__
from pbipgen.diagnostics import Code, Diagnostic, Severity

FORMATS = ("text", "json", "sarif")

_SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
_DOCS = "https://github.com/Snowflake-Labs/pbip-generator/blob/main/docs/diagnostics.md"
_LEVEL = {Severity.ERROR: "error", Severity.WARNING: "warning", Severity.INFO: "note"}


def _as_dict(diagnostic: Diagnostic) -> dict[str, str]:
    return {
        "code": diagnostic.code.value,
        "name": diagnostic.code.name,
        "severity": diagnostic.severity.value,
        "subject": diagnostic.subject,
        "message": diagnostic.message,
        "detail": diagnostic.detail,
        "remedy": diagnostic.remedy,
    }


def _sort_key(diagnostic: Diagnostic) -> tuple[str, str, str]:
    return diagnostic.code.value, diagnostic.subject, diagnostic.message


def _result(diagnostic: Diagnostic, anchor: str) -> dict[str, Any]:
    text = diagnostic.message
    if diagnostic.detail:
        text += f" Offending source: {diagnostic.detail}"
    if diagnostic.remedy:
        text += f" Workaround: {diagnostic.remedy}"
    return {
        "ruleId": diagnostic.code.value,
        "level": _LEVEL[diagnostic.severity],
        "message": {"text": f"{diagnostic.subject}: {text}"},
        "locations": [
            {
                "physicalLocation": {
                    "artifactLocation": {"uri": anchor},
                    "region": {"startLine": 1},
                },
                "logicalLocations": [{"fullyQualifiedName": diagnostic.subject}],
            }
        ],
        # Stable across runs, so code scanning tracks one alert per (code, object) rather than
        # opening a new one each time the message wording improves.
        "partialFingerprints": {"pbipgen/v1": f"{diagnostic.code.value}:{diagnostic.subject}"},
    }


def to_sarif(diagnostics: Iterable[Diagnostic], *, anchor: str) -> dict[str, Any]:
    rules = [
        {
            "id": code.value,
            "name": code.name,
            "shortDescription": {"text": code.name.replace("_", " ").lower()},
            "helpUri": _DOCS,
        }
        for code in sorted(Code, key=lambda c: c.value)
    ]
    results = [_result(d, anchor) for d in sorted(diagnostics, key=_sort_key)]
    return {
        "$schema": _SARIF_SCHEMA,
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "pbipgen",
                        "version": __version__,
                        "informationUri": "https://github.com/Snowflake-Labs/pbip-generator",
                        "rules": rules,
                    }
                },
                "results": results,
            }
        ],
    }


def render(diagnostics: Iterable[Diagnostic], fmt: str, *, anchor: str = "") -> str:
    """The diagnostics in `fmt` (one of `FORMATS`), ending in a newline unless there are none."""
    items = list(diagnostics)
    if fmt == "text":
        return "".join(f"{d.format()}\n" for d in items)
    if fmt == "json":
        payload: Any = [_as_dict(d) for d in sorted(items, key=_sort_key)]
    elif fmt == "sarif":
        payload = to_sarif(items, anchor=anchor or "pbipgen.yml")
    else:
        raise ValueError(f"unknown diagnostics format {fmt!r}; expected one of {FORMATS}")
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


__all__ = ["FORMATS", "render", "to_sarif"]
