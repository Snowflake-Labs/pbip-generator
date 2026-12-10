# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Rename detection between the two sides of a sync."""

from __future__ import annotations

from dataclasses import dataclass

from pbipgen.sync.fields import Attr, FieldKey, Fields


@dataclass(frozen=True)
class Rename:
    old: str
    new: str
    definite: bool  # True when a kept lineage tag proves it (Power BI); else a heuristic match
    side: str  # "pbi" | "sv"


def _by_identity(fields: Fields) -> dict[tuple[str, str], dict[str, str]]:
    out: dict[tuple[str, str], dict[str, str]] = {}
    for k, v in fields.items():
        out.setdefault((k.kind, k.identity), {})[k.attr] = v
    return out


def _parent(identity: str) -> str:
    return identity.rsplit("/", 2)[0]


def detect_renames(base: Fields, sv: Fields, pbi: Fields) -> list[Rename]:
    """Renames since `base`.

    Power BI keeps an object's lineage tag, so its identity is unchanged and only its `name`
    differs: that is a definite rename. Snowflake has no stable id, so a rename shows up as one
    object gone and one added; it is only a candidate when exactly one removed and one added
    object in the same table share an expression and format.
    """
    found: list[Rename] = []
    b, p, s = _by_identity(base), _by_identity(pbi), _by_identity(sv)
    for (kind, ident), attrs in sorted(p.items()):
        was = b.get((kind, ident))
        if (
            was
            and attrs.get(Attr.NAME.value)
            and attrs[Attr.NAME.value] != was.get(Attr.NAME.value)
        ):
            found.append(Rename(ident, attrs[Attr.NAME.value], True, "pbi"))
    removed = [k for k in b if k not in s and k[0] != "table"]
    added = [k for k in s if k not in b and k[0] != "table"]
    for old in sorted(removed):
        twins = [
            new
            for new in sorted(added)
            if new[0] == old[0]
            and _parent(new[1]) == _parent(old[1])
            and all(
                b[old].get(a) == s[new].get(a)
                for a in (Attr.EXPRESSION.value, Attr.FORMAT_STRING.value)
            )
        ]
        if len(twins) == 1 and sum(1 for o in removed if _parent(o[1]) == _parent(old[1])) == 1:
            found.append(Rename(old[1], twins[0][1], False, "sv"))
    return found


def rename_identities(renames: list[Rename]) -> frozenset[str]:
    return frozenset(i for r in renames for i in (r.old, r.new))


def keys_of(fields: Fields, identity: str) -> list[FieldKey]:
    return sorted(k for k in fields if k.identity == identity)
