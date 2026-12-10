# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""An OSSIE object's non-portable state: `nonportable_extensions` and `ai_context`.

Neither changes what a model *means* -- the spec is explicit that portable behaviour never depends
on an extension -- so nothing here can make an object emit or refuse. What each does instead:

**`nonportable_extensions`** are kept, every vendor's, verbatim, in the `.pbipgen/extensions.json`
sidecar (`Model.extensions`): this is a one-way converter, and the sidecar is the only place a
reverse converter could recover them from. A TMDL `annotation` is not used because Fabric's AMO
server rejects annotations on any object (`pbipgen/serialize/pbip.py`). The `POWER_BI` vendor's
entry (registered upstream in `extensions/vendors.md`; `POWERBI` is accepted too, any case) is
*also applied*, because its keys are presentation properties the Power BI model has a home for:

| Key | Field | Metric | TMDL |
|---|---|---|---|
| `format_string` | yes | yes | `formatString` |
| `display_folder` | yes | yes | `displayFolder` |
| `is_hidden` | yes | -- | `isHidden` |
| `sort_by_column` | yes | -- | `sortByColumn` (a field of the same dataset) |

A key outside the table, or a value of the wrong type, is `PBIGEN064` and has no effect.
`PBIGEN074` names the vendors whose entries were kept but not applied.

**`ai_context`** is a string (instructions) or an object `{instructions, synonyms, examples, ...}`.
Synonyms become the IR's `Synonym`s, which the culture part (`serialize/culture.py`) writes as Q&A
linguistic metadata; instructions stand in for a missing `description`; the whole value as written
also goes to the sidecar, since examples and any vendor keys have no Power BI home.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from pbipgen.diagnostics import Code, Diagnostic, Severity
from pbipgen.ir.synonym import Synonym

_POWER_BI_VENDORS = frozenset({"POWER_BI", "POWERBI"})

# The keys applied per object kind, with the Python type each value must have.
_POWER_BI_KEYS: dict[str, dict[str, type]] = {
    "field": {
        "format_string": str,
        "display_folder": str,
        "is_hidden": bool,
        "sort_by_column": str,
    },
    "metric": {"format_string": str, "display_folder": str},
}


@dataclass(frozen=True)
class Presentation:
    """The POWER_BI keys that applied to one object; empty strings / `None` when not set."""

    format_string: str = ""
    display_folder: str = ""
    is_hidden: bool | None = None
    sort_by_column: str = ""


@dataclass(frozen=True)
class AiContext:
    instructions: str = ""
    synonyms: tuple[Synonym, ...] = ()


@dataclass(frozen=True)
class Annotations:
    """What `read_annotations` made of one object."""

    presentation: Presentation = field(default_factory=Presentation)
    ai_context: AiContext = field(default_factory=AiContext)

    def description_or_instructions(self, description: str) -> str:
        """`description`, or the ai_context instructions when the description is empty."""
        return description if description.strip() else self.ai_context.instructions


def _is_power_bi(vendor: str) -> bool:
    return vendor.upper() in _POWER_BI_VENDORS


def _apply_power_bi(
    data: Any,
    *,
    kind: str,
    subject: str,
    field_names: Mapping[str, str],
    diagnostics: list[Diagnostic],
) -> Presentation:
    allowed = _POWER_BI_KEYS[kind]
    if not isinstance(data, Mapping):
        diagnostics.append(
            Diagnostic(
                code=Code.UNKNOWN_PROPERTY,
                severity=Severity.WARNING,
                subject=subject,
                message=(
                    f"POWER_BI extension data is {type(data).__name__}, not an object; it was "
                    "kept in the sidecar but not applied"
                ),
                remedy=f"make the POWER_BI data an object with keys from {sorted(allowed)}",
            )
        )
        return Presentation()

    values: dict[str, Any] = {}
    for key, value in data.items():
        expected = allowed.get(str(key))
        if expected is None:
            diagnostics.append(
                Diagnostic(
                    code=Code.UNKNOWN_PROPERTY,
                    severity=Severity.WARNING,
                    subject=subject,
                    message=(
                        f"POWER_BI extension key {key!r} is not applied to a {kind}; it was kept "
                        "in the sidecar but has no effect"
                    ),
                    remedy=f"a {kind}'s POWER_BI keys are {sorted(allowed)}",
                )
            )
            continue
        # `bool` is an `int` subclass and `str` is not, so `isinstance` is exact for both types.
        if not isinstance(value, expected):
            diagnostics.append(
                Diagnostic(
                    code=Code.UNKNOWN_PROPERTY,
                    severity=Severity.WARNING,
                    subject=subject,
                    message=(
                        f"POWER_BI extension key {key!r} is {type(value).__name__}, not "
                        f"{expected.__name__}; it was not applied"
                    ),
                    remedy=f"give {key!r} a {expected.__name__} value",
                )
            )
            continue
        values[str(key)] = value

    sort_by = str(values.pop("sort_by_column", ""))
    if sort_by:
        canonical = field_names.get(sort_by.casefold())
        if canonical is None:
            diagnostics.append(
                Diagnostic(
                    code=Code.UNKNOWN_PROPERTY,
                    severity=Severity.WARNING,
                    subject=subject,
                    message=(
                        f"POWER_BI sort_by_column {sort_by!r} is not a field of this dataset; it "
                        "was not applied"
                    ),
                    remedy="name a field declared on the same dataset",
                )
            )
            sort_by = ""
        elif subject.rsplit(".", 1)[-1].casefold() == canonical.casefold():
            # TMDL rejects a column sorted by itself; it also means nothing.
            sort_by = ""
        else:
            sort_by = canonical
    return Presentation(
        format_string=str(values.get("format_string", "")),
        display_folder=str(values.get("display_folder", "")),
        is_hidden=values.get("is_hidden"),
        sort_by_column=sort_by,
    )


def _read_ai_context(raw: Any, *, subject: str, diagnostics: list[Diagnostic]) -> AiContext:
    if isinstance(raw, str):
        return AiContext(instructions=raw.strip())
    if not isinstance(raw, Mapping):
        return AiContext()
    instructions = raw.get("instructions")
    synonyms: list[Synonym] = []
    seen: set[str] = set()
    raw_synonyms = raw.get("synonyms") or []
    if not isinstance(raw_synonyms, list):
        raw_synonyms = []
        diagnostics.append(
            Diagnostic(
                code=Code.UNKNOWN_PROPERTY,
                severity=Severity.WARNING,
                subject=subject,
                message="ai_context.synonyms is not a list of strings; it was ignored",
                remedy="write ai_context.synonyms as a list of strings",
            )
        )
    for term in raw_synonyms:
        text = str(term).strip() if isinstance(term, (str, int, float)) else ""
        if text and text.casefold() not in seen:
            seen.add(text.casefold())
            synonyms.append(Synonym(text))
    return AiContext(
        instructions=instructions.strip() if isinstance(instructions, str) else "",
        synonyms=tuple(synonyms),
    )


def read_annotations(
    raw: Mapping[str, Any],
    *,
    kind: str,
    subject: str,
    diagnostics: list[Diagnostic],
    kept: list[tuple[str, str]],
    field_names: Mapping[str, str] | None = None,
) -> Annotations:
    """Read `raw`'s extensions and ai_context, recording the sidecar entry in `kept`.

    `kind` is the OSSIE object kind (`semantic_model`, `dataset`, `field`, `metric`,
    `relationship`); only `field` and `metric` apply POWER_BI keys. `field_names` maps case-folded
    field names of the owning dataset to their declared spelling, for `sort_by_column`.
    """
    entry: dict[str, Any] = {}
    presentation = Presentation()
    not_applied: set[str] = set()

    extensions = [e for e in raw.get("nonportable_extensions") or [] if isinstance(e, Mapping)]
    applied = False
    for extension in extensions:
        vendor = str(extension.get("vendor_name") or "<unnamed>")
        if kind in _POWER_BI_KEYS and _is_power_bi(vendor) and not applied:
            presentation = _apply_power_bi(
                extension.get("data"),
                kind=kind,
                subject=subject,
                field_names=field_names or {},
                diagnostics=diagnostics,
            )
            applied = True
        else:
            not_applied.add(vendor)
    if extensions:
        entry["nonportable_extensions"] = [dict(e) for e in extensions]

    ai_context = AiContext()
    raw_ai = raw.get("ai_context")
    if raw_ai is not None:
        ai_context = _read_ai_context(raw_ai, subject=subject, diagnostics=diagnostics)
        if raw_ai != "" and raw_ai != {}:
            entry["ai_context"] = raw_ai

    if entry:
        kept.append((subject, json.dumps(entry, sort_keys=True, default=str)))
    if not_applied:
        vendors = sorted(not_applied)
        diagnostics.append(
            Diagnostic(
                code=Code.CUSTOM_EXTENSIONS_DROPPED,
                severity=Severity.INFO,
                subject=subject,
                message=(
                    f"carries nonportable_extensions from {vendors}; they have no Power BI "
                    "equivalent and are kept in .pbipgen/extensions.json"
                ),
                remedy=(
                    "nothing to do -- the sidecar keeps the data for a reverse converter; a TMDL "
                    "annotation is not used because Fabric's AMO server rejects annotations"
                ),
            )
        )
    return Annotations(presentation=presentation, ai_context=ai_context)


__all__ = ["AiContext", "Annotations", "Presentation", "read_annotations"]
