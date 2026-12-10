# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Patch a semantic view's YAML (as read by `SYSTEM$READ_YAML_FROM_SEMANTIC_VIEW`).

Only the changed keys are touched. Everything else -- verified queries, custom instructions,
extensions, relationships, unknown keys and their order -- stays as parsed, and with no
applicable change the original text is returned unchanged. The patched text is what a caller
passes to `SYSTEM$CREATE_SEMANTIC_VIEW_FROM_YAML` (first with `verify_only`).

Objects are matched by name, case-insensitively, within the table the identity names.
Format string, display folder and hidden have no Snowflake counterpart; they are skipped.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import yaml

from pbipgen.sync.fields import Attr
from pbipgen.sync.merge3 import Change

_SECTIONS = ("dimensions", "time_dimensions", "facts", "metrics")
_KEY = {
    Attr.DESCRIPTION.value: "description",
    Attr.EXPRESSION.value: "expr",
    Attr.NAME.value: "name",
}


@dataclass(frozen=True)
class AppliedSv:
    yaml_text: str
    applied: tuple[Change, ...]
    skipped: tuple[tuple[Change, str], ...]


def _split(identity: str) -> tuple[str, str | None, str | None]:
    parts = identity.split("/")
    table = parts[2] if len(parts) > 2 else ""
    if len(parts) >= 5:
        return table, parts[3], "/".join(parts[4:])
    return table, None, None


def _same(a: Any, b: str) -> bool:
    return isinstance(a, str) and a.casefold() == b.casefold()


def _find_table(doc: dict[str, Any], name: str) -> dict[str, Any] | None:
    for t in doc.get("tables") or []:
        if _same(t.get("name"), name):
            return t  # type: ignore[no-any-return]
    return None


def _find_item(
    doc: dict[str, Any], table: dict[str, Any] | None, kind: str, name: str
) -> tuple[list[Any], dict[str, Any]] | None:
    sections = ([(s, table.get(s)) for s in _SECTIONS] if table is not None else []) + [
        ("metrics", doc.get("metrics"))
    ]
    for sec, items in sections:
        if kind == "measure" and sec != "metrics":
            continue
        if kind == "column" and sec == "metrics":
            continue
        for it in items or []:
            if isinstance(it, dict) and _same(it.get("name"), name):
                return items, it  # type: ignore[return-value]
    return None


def apply_changes(yaml_text: str, changes: Iterable[Change]) -> AppliedSv:
    doc = yaml.safe_load(yaml_text)
    if not isinstance(doc, dict):
        raise ValueError("semantic view YAML is not a mapping")
    applied: list[Change] = []
    skipped: list[tuple[Change, str]] = []

    for ch in changes:
        table_name, kind, name = _split(ch.key.identity)
        table = _find_table(doc, table_name)
        attr = ch.key.attr
        if ch.key.kind == "table":
            if table is None:
                skipped.append((ch, f"table {table_name!r} not in the view"))
            elif attr == Attr.DESCRIPTION.value:
                _set(table, "description", ch.value)
                applied.append(ch)
            else:
                skipped.append((ch, f"table {attr} cannot be changed in place"))
            continue
        if kind is None or name is None:
            skipped.append((ch, "unrecognised identity"))
            continue
        found = _find_item(doc, table, kind, name)
        if attr == Attr.EXISTS.value:
            if ch.value is None and found:
                found[0].remove(found[1])
                applied.append(ch)
            elif ch.value is None:
                applied.append(ch)  # already gone
            else:
                skipped.append((ch, "a new object needs SQL, which only a person can supply"))
            continue
        if found is None:
            skipped.append((ch, f"{kind} {name!r} not in the view"))
        elif attr in _KEY:
            if ch.value is None and attr != Attr.DESCRIPTION.value:
                skipped.append((ch, f"cannot remove {attr}"))
            else:
                _set(found[1], _KEY[attr], ch.value)
                applied.append(ch)
        else:
            skipped.append((ch, f"{attr} has no Snowflake counterpart"))

    if not applied:
        return AppliedSv(yaml_text, (), tuple(skipped))
    text = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=10_000)
    return AppliedSv(text, tuple(applied), tuple(skipped))


def _set(obj: dict[str, Any], key: str, value: str | None) -> None:
    if value is None or value == "":
        obj.pop(key, None)
    else:
        obj[key] = value


__all__ = ["AppliedSv", "apply_changes"]
