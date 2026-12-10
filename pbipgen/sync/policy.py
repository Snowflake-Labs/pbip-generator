# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Per-job sync policy: who owns each attribute, and what happens without a person."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from itertools import pairwise
from typing import Any

from pbipgen.sync.fields import Attr

MIN_INTERVAL_MINUTES = 15
DEFAULT_SCHEDULE = "USING CRON 7 * * * * UTC"


class Owner(str, Enum):
    SNOWFLAKE = "SNOWFLAKE"
    POWERBI = "POWERBI"
    REVIEW = "REVIEW"


class Drift(str, Enum):
    """What a non-writer job does with an edit made in Power BI."""

    REVERT = "revert"
    KEEP = "keep"
    HOLD = "hold"


DEFAULT_OWNERS: dict[str, Owner] = {
    Attr.EXPRESSION.value: Owner.SNOWFLAKE,
    Attr.FORMAT_STRING.value: Owner.POWERBI,
    Attr.DISPLAY_FOLDER.value: Owner.POWERBI,
    Attr.HIDDEN.value: Owner.POWERBI,
    Attr.DESCRIPTION.value: Owner.REVIEW,
    Attr.NAME.value: Owner.REVIEW,
    Attr.EXISTS.value: Owner.REVIEW,
}


@dataclass(frozen=True)
class Policy:
    owners: Mapping[str, Owner] = field(default_factory=lambda: dict(DEFAULT_OWNERS))
    is_writer: bool = True
    auto_apply_pbi: bool = True
    auto_apply_sv: bool = False
    non_writer_drift: Drift = Drift.REVERT
    rel_tol: float = 1e-6
    reverse_translator: str = "review_only"
    reverse_model: str = "claude-sonnet-5-5"
    max_measures_per_run: int = 25
    refresh_after_write: bool = False

    def owner(self, attr: str) -> Owner:
        return self.owners.get(attr, Owner.REVIEW)

    @classmethod
    def from_overrides(cls, overrides: Mapping[str, Any] | None = None) -> Policy:
        """The defaults with a job's stored JSON overrides merged on top."""
        o = dict(overrides or {})
        owners = dict(DEFAULT_OWNERS)
        for attr, who in (o.pop("owners", None) or {}).items():
            if attr not in {a.value for a in Attr}:
                raise ValueError(f"unknown attribute {attr!r} in policy.owners")
            owners[attr] = Owner(str(who).upper())
        if "non_writer_drift" in o:
            o["non_writer_drift"] = Drift(o["non_writer_drift"])
        known = {f for f in cls.__dataclass_fields__ if f != "owners"}
        unknown = set(o) - known
        if unknown:
            raise ValueError(f"unknown policy keys: {sorted(unknown)}")
        return cls(owners=owners, **o)


def _minute_values(field_text: str) -> list[int] | None:
    """The minutes a cron minute field fires on, or None if it can't be read."""
    out: set[int] = set()
    for part in field_text.split(","):
        step = 1
        if "/" in part:
            part, _, s = part.partition("/")
            if not s.isdigit() or int(s) == 0:
                return None
            step = int(s)
        if part == "*":
            lo, hi = 0, 59
        elif "-" in part:
            a, _, b = part.partition("-")
            if not (a.isdigit() and b.isdigit()):
                return None
            lo, hi = int(a), int(b)
        elif part.isdigit():
            lo = int(part)
            hi = 59 if step > 1 else lo
        else:
            return None
        if not (0 <= lo <= hi <= 59):
            return None
        out.update(range(lo, hi + 1, step))
    return sorted(out)


def schedule_problems(schedule: str) -> list[str]:
    """Why `schedule` is not allowed, or an empty list. `USING CRON m h dom mon dow [tz]` only."""
    parts = schedule.split()
    if len(parts) < 7 or [p.upper() for p in parts[:2]] != ["USING", "CRON"]:
        return ["schedule must be 'USING CRON <minute> <hour> <dom> <month> <dow> [timezone]'"]
    minutes = _minute_values(parts[2])
    if minutes is None:
        return [f"cannot read the minute field {parts[2]!r}"]
    gaps = [b - a for a, b in pairwise(minutes)]
    if len(minutes) > 1:
        gaps.append(minutes[0] + 60 - minutes[-1])
    if gaps and min(gaps) < MIN_INTERVAL_MINUTES:
        return [f"runs more often than every {MIN_INTERVAL_MINUTES} minutes"]
    return []
