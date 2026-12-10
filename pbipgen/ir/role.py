# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""A row-level-security role.

Semantic views do not expose RLS today, so nothing in `adapters/` populates this yet -- it is
here so the IR and `serialize/tmdl.py` have a settled shape for it rather than retrofitting one
later, per the plan's IR-additions list. `Model.roles` defaults to empty and every existing
fixture round-trips with no `roles.tmdl` part at all.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RoleTableFilter:
    """A single-table row filter belonging to a `Role`.

    `dax_filter` is a table-expression DAX predicate (e.g. `[Region] = "EMEA"`), already
    translated and validated the same way a measure's DAX is -- never synthesised inline by
    the serializer.
    """

    table: str
    dax_filter: str

    def __post_init__(self) -> None:
        if not self.table:
            raise ValueError("RoleTableFilter.table must not be empty")
        if not self.dax_filter:
            raise ValueError(f"RoleTableFilter on {self.table!r} must have a dax_filter")


@dataclass(frozen=True)
class Role:
    """One RLS role: a name plus zero or more per-table filters."""

    name: str
    table_filters: tuple[RoleTableFilter, ...] = ()
    description: str = ""

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("Role.name must not be empty")
