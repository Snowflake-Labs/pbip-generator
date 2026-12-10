# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Which OSSIE schema a document is written against, and how a 0.2 document becomes 0.3.

The reader lowers exactly one document shape, 0.3's. A 0.2 document is converted to that shape
here first, so there is one lowering path rather than two that drift. The conversion is
deliberately mechanical -- every 0.2 construct has a 0.3 spelling -- and whatever cannot be
converted is reported rather than guessed at:

| 0.2 | 0.3 |
|---|---|
| `semantic_model: [ {...}, ... ]` | the root object *is* the model |
| `custom_extensions[].data` (a JSON string) | `nonportable_extensions[].data` (an object) |
| `ANSI_SQL` dialect entries | kept as-is; `resolve_expression` reads `ANSI_SQL` only in 0.2 |

Each version is checked against *its own* vendored schema's properties (`ALLOWED_KEYS`), on the
document as written. A 0.3 key that turns up in a 0.2 document (say a dataset `metrics:` list)
is reported by the 0.2 table and dropped from the converted copy, so the 0.3 lowering never reads
a construct the document's declared version does not define.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from pbipgen.diagnostics import Code, Diagnostic, Severity

V02 = "0.2.0.dev0"
V03 = "0.3.0.dev0"

# Every `$defs` entry in both vendored schemas is `additionalProperties: false`, so a key that is
# not listed here is *invalid OSSIE*, not an extension point -- but `yaml.safe_load` will not tell
# you that, and the reader only ever asks for the keys it knows. A typo like `primary_keys:` on a
# dataset used to be perfectly invisible: the key was never read, the real key defaulted to empty,
# and the model came out with an inferred cardinality nobody asked for. Copied from the vendored
# `schema/ossie-schema-<version>.json` files rather than remembered;
# `test_ossie_schema_conformance.py` pins each table to its schema.
ALLOWED_KEYS: dict[str, dict[str, frozenset[str]]] = {
    V02: {
        "document": frozenset({"dialects", "semantic_model", "vendors", "version"}),
        "semantic_model": frozenset(
            {
                "ai_context",
                "custom_extensions",
                "datasets",
                "description",
                "metrics",
                "name",
                "relationships",
            }
        ),
        "dataset": frozenset(
            {
                "ai_context",
                "custom_extensions",
                "description",
                "fields",
                "name",
                "primary_key",
                "source",
                "unique_keys",
            }
        ),
        "field": frozenset(
            {
                "ai_context",
                "custom_extensions",
                "datatype",
                "description",
                "dimension",
                "expression",
                "label",
                "name",
            }
        ),
        "metric": frozenset(
            {"ai_context", "custom_extensions", "datatype", "description", "expression", "name"}
        ),
        "relationship": frozenset(
            {"ai_context", "custom_extensions", "from", "from_columns", "name", "to", "to_columns"}
        ),
    },
    V03: {
        "semantic_model": frozenset(
            {
                "ai_context",
                "datasets",
                "description",
                "metrics",
                "name",
                "nonportable_extensions",
                "relationships",
                "version",
            }
        ),
        "dataset": frozenset(
            {
                "ai_context",
                "description",
                "fields",
                "metrics",
                "name",
                "nonportable_extensions",
                "primary_key",
                "source",
                "unique_keys",
            }
        ),
        "field": frozenset(
            {
                "ai_context",
                "datatype",
                "description",
                "dimension",
                "expression",
                "label",
                "name",
                "nonportable_extensions",
            }
        ),
        "metric": frozenset(
            {
                "ai_context",
                "datatype",
                "description",
                "expression",
                "name",
                "nonportable_extensions",
            }
        ),
        "relationship": frozenset(
            {
                "ai_context",
                "from",
                "from_columns",
                "name",
                "nonportable_extensions",
                "to",
                "to_columns",
            }
        ),
    },
}


def detect_version(document: Mapping[str, Any]) -> str:
    """`V03`, `V02`, or `""` for a version label this reader does not read at all.

    A label in the same minor series (`0.3.1`, `0.2.0`) maps to that series' pinned schema; the
    caller reports the mismatch, since reading it is a judgement worth surfacing.
    """
    label = str(document.get("version", ""))
    if label.startswith("0.3."):
        return V03
    if label.startswith("0.2."):
        return V02
    return ""


def check_properties(
    raw: Mapping[str, Any],
    kind: str,
    subject: str,
    diagnostics: list[Diagnostic],
    *,
    version: str,
) -> None:
    """Report keys `version`'s schema does not define on this object kind.

    A WARNING, not an ERROR: the object *is* still emitted, using the keys that are valid. That is
    the honest severity -- an unknown key means something the author wrote had no effect, which is
    not the same as refusing to emit.
    """
    allowed = ALLOWED_KEYS[version][kind]
    unknown = sorted(str(k) for k in raw if str(k) not in allowed)
    if not unknown:
        return
    diagnostics.append(
        Diagnostic(
            code=Code.UNKNOWN_PROPERTY,
            severity=Severity.WARNING,
            subject=subject,
            message=(
                f"{kind} declares {unknown}, which the OSSIE {version} schema does not define "
                f"on a {kind}; the value was ignored"
            ),
            remedy=(
                f"check the spelling against schema/ossie-schema-{version}.json -- the schema is "
                f"additionalProperties: false, so a {kind} key outside {sorted(allowed)} is "
                "invalid, not an extension"
            ),
        )
    )


def _known(raw: Mapping[str, Any], kind: str) -> dict[str, Any]:
    allowed = ALLOWED_KEYS[V02][kind]
    return {str(k): v for k, v in raw.items() if str(k) in allowed}


def _convert_extensions(
    raw: Mapping[str, Any], subject: str, diagnostics: list[Diagnostic]
) -> list[dict[str, Any]]:
    """0.2 `custom_extensions` as 0.3 `nonportable_extensions`, with `data` parsed from JSON.

    A `data` string that is not JSON is kept as the raw string and reported: the sidecar still
    carries exactly what the author wrote, and nothing reads `data` as an object except the
    POWER_BI vendor handler, which reports a non-object itself.
    """
    converted: list[dict[str, Any]] = []
    for entry in raw.get("custom_extensions") or []:
        if not isinstance(entry, Mapping):
            continue
        data: Any = entry.get("data")
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except ValueError as exc:
                diagnostics.append(
                    Diagnostic(
                        code=Code.MALFORMED_OSSIE_DOCUMENT,
                        severity=Severity.WARNING,
                        subject=subject,
                        message=(
                            f"custom_extensions data for vendor {entry.get('vendor_name')!r} "
                            f"is not a JSON string ({exc}); it is kept verbatim as a string"
                        ),
                        remedy="make custom_extensions[].data a JSON-encoded object",
                    )
                )
        converted.append({"vendor_name": entry.get("vendor_name"), "data": data})
    return converted


def _convert(
    raw: Any, kind: str, subject: str, diagnostics: list[Diagnostic]
) -> dict[str, Any] | None:
    """One 0.2 object in 0.3 shape: unknown keys reported and dropped, extensions renamed."""
    if not isinstance(raw, Mapping):
        return None
    check_properties(raw, kind, subject, diagnostics, version=V02)
    converted = _known(raw, kind)
    converted.pop("custom_extensions", None)
    if raw.get("custom_extensions"):
        converted["nonportable_extensions"] = _convert_extensions(raw, subject, diagnostics)
    return converted


def normalize_v02(
    document: Mapping[str, Any], *, model_index: int = 0, source_path: str = ""
) -> tuple[dict[str, Any] | None, list[Diagnostic]]:
    """`document`'s `semantic_model[model_index]` rewritten as a 0.3 root object.

    Returns `(None, diagnostics)` when there is no such model. The converted object carries the
    document's `version` unchanged, so the reader can still report which schema it was read
    against.
    """
    diagnostics: list[Diagnostic] = []
    where = source_path or "<document>"
    check_properties(document, "document", where, diagnostics, version=V02)

    models = list(document.get("semantic_model") or [])
    if (
        model_index < 0
        or model_index >= len(models)
        or not isinstance(models[model_index], Mapping)
    ):
        diagnostics.append(
            Diagnostic(
                code=Code.MALFORMED_OSSIE_DOCUMENT,
                severity=Severity.ERROR,
                subject=where,
                message=(
                    f"has no semantic_model[{model_index}]; the document declares {len(models)}"
                ),
                remedy=f"select a model_index below {len(models)}",
            )
        )
        return None, diagnostics

    raw_model = models[model_index]
    model_name = str(raw_model.get("name", "SemanticModel"))
    if len(models) > 1:
        # A PBIP project holds exactly one semantic model, so there is nowhere for the others to
        # go. Reporting it is the point: `model_index` defaults to 0, and a document whose second
        # model is the interesting one used to convert the first with no hint anything was left.
        ignored = [
            str(m.get("name", f"<semantic_model[{i}]>"))
            for i, m in enumerate(models)
            if i != model_index and isinstance(m, Mapping)
        ]
        diagnostics.append(
            Diagnostic(
                code=Code.EXTRA_SEMANTIC_MODEL_IGNORED,
                severity=Severity.WARNING,
                subject=where,
                message=(
                    f"declares {len(models)} semantic models and only {model_name!r} "
                    f"(index {model_index}) was converted; ignored: {ignored}"
                ),
                remedy=(
                    "run the generator once per semantic model, selecting each with "
                    "model_index, or split the document"
                ),
            )
        )

    model = _convert(raw_model, "semantic_model", model_name, diagnostics) or {}
    datasets: list[dict[str, Any]] = []
    for raw_dataset in raw_model.get("datasets") or []:
        dataset_name = str(raw_dataset.get("name", "")) if isinstance(raw_dataset, Mapping) else ""
        dataset = _convert(raw_dataset, "dataset", dataset_name, diagnostics)
        if dataset is None:
            continue
        if "fields" in dataset:
            dataset["fields"] = [
                f
                for f in (
                    _convert(
                        raw_field,
                        "field",
                        f"{dataset_name}.{raw_field.get('name', '')}"
                        if isinstance(raw_field, Mapping)
                        else dataset_name,
                        diagnostics,
                    )
                    for raw_field in dataset["fields"] or []
                )
                if f is not None
            ]
        datasets.append(dataset)
    if "datasets" in model:
        model["datasets"] = datasets
    for key, kind in (("relationships", "relationship"), ("metrics", "metric")):
        if key in model:
            model[key] = [
                c
                for c in (
                    _convert(
                        raw,
                        kind,
                        str(raw.get("name", "")) if isinstance(raw, Mapping) else "",
                        diagnostics,
                    )
                    for raw in model[key] or []
                )
                if c is not None
            ]
    model["version"] = str(document.get("version", ""))
    return model, diagnostics


__all__ = ["ALLOWED_KEYS", "V02", "V03", "check_properties", "detect_version", "normalize_v02"]
