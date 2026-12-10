# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""A user hierarchy: an ordered drill path over columns already on the same table."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Hierarchy:
    """One user hierarchy, e.g. Calendar Year -> Quarter -> Month -> Day.

    `levels` names columns on `home_table`, top of the drill path first. The old effort had no
    equivalent; semantic views do not expose a hierarchy concept directly, so only
    `passes/metadata.py` populates this: a date hierarchy from declared date-part columns, or
    an explicit one from the `pbipgen.yml` overlay.
    """

    name: str
    home_table: str
    levels: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("Hierarchy.name must not be empty")
        if not self.home_table:
            raise ValueError(f"Hierarchy {self.name!r} must declare a home_table")
        if len(self.levels) < 2:
            raise ValueError(
                f"Hierarchy {self.name!r} has {len(self.levels)} level(s); "
                "a hierarchy needs at least 2 to be worth drilling"
            )
        if len(set(self.levels)) != len(self.levels):
            raise ValueError(f"Hierarchy {self.name!r} repeats a level column: {self.levels!r}")
