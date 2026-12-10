# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""The `ReverseTranslator` protocol and the registry the job policy selects from.

A translator turns Power BI expression changes into proposed SQL. A proposal is never applied
on its own: it still has to pass `verify_only`, the numeric equivalence check and an approver.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from pbipgen.sync.fields import FieldKey


@dataclass(frozen=True)
class ReverseContext:
    """What a translator may look at. All of it is already-read data; translators do no I/O."""

    base: Mapping[FieldKey, str]
    sv: Mapping[FieldKey, str]
    pbi: Mapping[FieldKey, str]
    view_yaml: str = ""
    model: str = ""
    limit: int = 25


@dataclass(frozen=True)
class Proposal:
    key: FieldKey
    sql: str
    proposed_by: str
    round_trip_exact: bool = False
    reason: str = ""


@dataclass(frozen=True)
class Untranslatable:
    key: FieldKey
    dax: str
    reason: str
    power_bi_only: bool = False
    handoff: tuple[tuple[str, str], ...] = field(default=())


class ReverseTranslator(Protocol):
    name: str

    def translate(
        self, keys: Sequence[FieldKey], context: ReverseContext
    ) -> list[Proposal | Untranslatable]: ...


_REGISTRY: dict[str, Callable[[], ReverseTranslator]] = {}


def register(name: str, factory: Callable[[], ReverseTranslator]) -> None:
    _REGISTRY[name] = factory


def get_translator(name: str) -> ReverseTranslator:
    if name not in _REGISTRY:
        raise ValueError(f"unknown reverse translator {name!r}; known: {sorted(_REGISTRY)}")
    return _REGISTRY[name]()
