# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""The field IR: one flat, sorted map both sides are reduced to before they are compared.

The merge never looks at TMDL text or YAML. Each side is turned into `{FieldKey: value}` where a
missing key means "absent", and `merge3` works on three of those maps (base, Snowflake, Power BI).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum


class Attr(str, Enum):
    """The attributes of an object that sync compares."""

    EXISTS = "exists"
    NAME = "name"
    EXPRESSION = "expression"
    DESCRIPTION = "description"
    FORMAT_STRING = "format_string"
    DISPLAY_FOLDER = "display_folder"
    HIDDEN = "hidden"


@dataclass(frozen=True, order=True)
class FieldKey:
    """`(kind, identity, attr)`.

    `identity` is the uuid5 logical path from `GenerationContext.uuid_for` -- for example
    `model/table/Orders/measure/Revenue` -- so an object keeps its key when it is renamed in
    Power BI. An object created by hand in Power BI has no such path and is keyed `pbi/<tag>`.
    """

    kind: str
    identity: str
    attr: str

    def __str__(self) -> str:
        return f"{self.kind}:{self.identity}#{self.attr}"


Fields = Mapping[FieldKey, str]


def canonical(fields: Fields) -> str:
    """Canonical JSON of a field map: sorted keys, no whitespace, stable across runs."""
    rows = [[k.kind, k.identity, k.attr, v] for k, v in sorted(fields.items())]
    return json.dumps(rows, separators=(",", ":"), ensure_ascii=False)


def content_hash(fields: Fields) -> str:
    return hashlib.sha256(canonical(fields).encode("utf-8")).hexdigest()


def value_hash(value: str | None) -> str:
    """Hash of one field value, used to bind a review item to the state it was raised against."""
    return hashlib.sha256(("\x00" if value is None else "\x01" + value).encode("utf-8")).hexdigest()


def _top_level_operands(text: str) -> tuple[list[str], set[str]]:
    """Split on the arithmetic operators outside parentheses, quotes and brackets."""
    operands: list[str] = []
    ops: set[str] = set()
    depth, start, quote = 0, 0, ""
    close = {'"': '"', "'": "'", "[": "]"}
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = ""
        elif ch in close:
            quote = close[ch]
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0 and ch in "+-*/":
            operands.append(text[start:i].strip())
            ops.add(ch)
            start = i + 1
    operands.append(text[start:].strip())
    return operands, ops


def normalise_expression(text: str) -> str:
    """Whitespace-insensitive form of an expression, so reformatting is not a change.

    A top-level product or sum is put in a fixed operand order, because the DAX translator
    writes `SUM(x) * 2` as `2 * SUM(x)`. The stored expression is never rewritten.
    """
    flat = " ".join(text.split())
    operands, ops = _top_level_operands(flat)
    if len(ops) == 1 and ops <= {"*", "+"} and all(operands):
        return f" {next(iter(ops))} ".join(sorted(operands))
    return flat


def objects(fields: Fields) -> set[tuple[str, str]]:
    return {(k.kind, k.identity) for k in fields}


def from_canonical(text: str) -> dict[FieldKey, str]:
    """Inverse of `canonical`; used to load stored snapshots."""
    return {FieldKey(k, i, a): v for k, i, a, v in json.loads(text)}
