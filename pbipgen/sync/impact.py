# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Who depends on a model's objects: reports bound to it and Cortex agents that use the view.

`merge3` holds a destructive or rename change when `dependents[identity]` is non-empty. This
module only turns what was read from the two services into that map; the reads live in the
gateway. Dependence is deliberately over-approximated: a report whose definition cannot be read
depends on every object, and so does an agent (its spec names a view, not fields).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field

# PBIR / report.json field references: {"Expression": {"SourceRef": {"Entity": T}}, "Property": P}
_REF = re.compile(
    r'"Entity"\s*:\s*"((?:[^"\\]|\\.)*)"\s*\}\s*\}\s*,\s*"Property"\s*:\s*"((?:[^"\\]|\\.)*)"'
)
_OBJECT = re.compile(r"/table/([^/]+)/(?:measure|column)/([^/]+)$")


@dataclass(frozen=True)
class ReportUse:
    """A report's name and the `(table, field)` pairs it references; `None` means unknown."""

    name: str
    fields: frozenset[tuple[str, str]] | None


@dataclass(frozen=True)
class Usage:
    reports: tuple[ReportUse, ...] = ()
    agents: tuple[str, ...] = ()
    unknown: str = ""  # why a lookup failed; makes every object count as depended on
    notes: list[str] = field(default_factory=list, compare=False)


def _unescape(text: str) -> str:
    try:
        return str(json.loads(f'"{text}"'))
    except ValueError:
        return text


def report_fields(parts: Mapping[str, str]) -> frozenset[tuple[str, str]]:
    """Every `(table, field)` a report's definition parts reference."""
    found: set[tuple[str, str]] = set()
    for text in parts.values():
        for entity, prop in _REF.findall(text):
            found.add((_unescape(entity), _unescape(prop)))
    return frozenset(found)


def agent_uses_view(spec: str, view_fqn: str) -> bool:
    """Whether an agent spec names the view (case-insensitively, quoted or not)."""
    wanted = view_fqn.replace('"', "").casefold()
    return wanted in spec.replace('"', "").casefold()


def _table_and_name(identity: str) -> tuple[str, str] | None:
    match = _OBJECT.search(identity)
    return (match.group(1), match.group(2)) if match else None


def build_dependents(identities: Iterable[str], usage: Usage) -> dict[str, list[str]]:
    """`{identity: sorted dependents}` for the identities something depends on."""
    out: dict[str, list[str]] = {}
    everywhere = sorted({f"agent {a}" for a in usage.agents})
    if usage.unknown:
        everywhere = sorted({*everywhere, f"unknown ({usage.unknown})"})
    for identity in sorted(set(identities)):
        names = set(everywhere)
        ref = _table_and_name(identity)
        for report in usage.reports:
            if report.fields is None or (ref is not None and ref in report.fields):
                names.add(f"report {report.name}")
        if names:
            out[identity] = sorted(names)
    return out


def merge_dependents(
    *maps: Mapping[str, Collection[str]],
) -> dict[str, list[str]]:
    merged: dict[str, set[str]] = {}
    for m in maps:
        for identity, names in m.items():
            merged.setdefault(identity, set()).update(names)
    return {k: sorted(v) for k, v in merged.items()}


class LazyDependents(Mapping[str, list[str]]):
    """`build_dependents` that reads `usage` on first access, so a run with no removal or rename
    never calls Fabric or Snowflake for it."""

    def __init__(self, identities: Iterable[str], read_usage: Callable[[], Usage]) -> None:
        self._identities = set(identities)
        self._read = read_usage
        self._map: dict[str, list[str]] | None = None
        self.usage: Usage | None = None

    @property
    def loaded(self) -> bool:
        return self._map is not None

    def _load(self) -> dict[str, list[str]]:
        if self._map is None:
            self.usage = self._read()
            self._map = build_dependents(self._identities, self.usage)
        return self._map

    def __getitem__(self, key: str) -> list[str]:
        return self._load()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._load())

    def __len__(self) -> int:
        return len(self._load())
