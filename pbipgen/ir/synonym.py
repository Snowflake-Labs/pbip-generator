# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Linguistic metadata for Power BI Q&A.

Semantic views carry a `SYNONYMS` property on tables, dimensions, facts, and metrics; the old
effort read it and dropped it on the floor. It has nowhere to live in TMDL except a
`cultures/<culture>.tmdl` linguistic-metadata part, which is why it survives as its own IR
object rather than a bare string list on the owning object.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Synonym:
    """One alternate term for a table, column, or measure, in a given culture."""

    term: str
    weight: float = 1.0

    def __post_init__(self) -> None:
        if not self.term:
            raise ValueError("Synonym.term must not be empty")
        if not (0.0 <= self.weight <= 1.0):
            raise ValueError(f"Synonym {self.term!r} weight {self.weight!r} must be in [0, 1]")
