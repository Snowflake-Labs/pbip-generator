# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Three-way merge of the field IR: base snapshot vs Snowflake vs Power BI.

For each key: if the sides agree there is nothing to do; if only one side moved from the base,
that change propagates to the other side; if both moved to different values, the attribute's
owner (see `policy`) decides, or the item goes to review. Pure: no I/O, no clock.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field

from pbipgen.diagnostics import Code
from pbipgen.sync.fields import Attr, FieldKey, Fields, value_hash
from pbipgen.sync.policy import Drift, Owner, Policy

_DESTRUCTIVE = {Attr.EXISTS.value, Attr.NAME.value}

CONFLICT = "CONFLICT"
UNTRANSLATABLE = "UNTRANSLATABLE"
DESTRUCTIVE = "DESTRUCTIVE"
RENAME = "RENAME"
APPROVAL = "APPROVAL"


@dataclass(frozen=True)
class Approval:
    """An approver's decision, bound to the exact state it was made against."""

    state: str
    take: str  # "sv" | "pbi"
    value: str | None = None  # proposed value when it differs from either side (e.g. SQL)


@dataclass(frozen=True)
class Change:
    key: FieldKey
    value: str | None  # None removes the field
    reason: str


@dataclass(frozen=True)
class ReviewItem:
    kind: str
    key: FieldKey
    base: str | None
    sv: str | None
    pbi: str | None
    state: str
    code: Code | None = None
    detail: str = ""


@dataclass(frozen=True)
class SyncPlan:
    to_pbi: tuple[Change, ...] = ()
    to_sv: tuple[Change, ...] = ()
    review: tuple[ReviewItem, ...] = ()
    held: tuple[ReviewItem, ...] = ()
    drift: tuple[Change, ...] = ()
    disowned: tuple[FieldKey, ...] = ()
    notes: tuple[str, ...] = field(default=())

    @property
    def is_noop(self) -> bool:
        return not (self.to_pbi or self.to_sv or self.review or self.held or self.drift)


@dataclass(frozen=True)
class _Ctx:
    key: FieldKey
    b: str | None
    s: str | None
    p: str | None

    @property
    def st(self) -> str:
        return state_hash(self.b, self.s, self.p)

    def item(self, kind: str, code: Code | None, detail: str = "") -> ReviewItem:
        return ReviewItem(kind, self.key, self.b, self.s, self.p, self.st, code, detail)


@dataclass
class _Out:
    to_pbi: list[Change] = field(default_factory=list)
    to_sv: list[Change] = field(default_factory=list)
    review: list[ReviewItem] = field(default_factory=list)
    held: list[ReviewItem] = field(default_factory=list)
    drift: list[Change] = field(default_factory=list)
    skipped: list[FieldKey] = field(default_factory=list)


def state_hash(base: str | None, sv: str | None, pbi: str | None) -> str:
    return ":".join(value_hash(v) for v in (base, sv, pbi))


def three_way(
    base: Fields,
    sv: Fields,
    pbi: Fields,
    policy: Policy,
    *,
    approved: Mapping[FieldKey, Approval] | None = None,
    dependents: Mapping[str, Collection[str]] | None = None,
    disowned: Collection[str] = (),
    renames: Collection[str] = (),
) -> SyncPlan:
    """Plan the writes for one job.

    `dependents` maps an object identity to the reports/agents that use it, `disowned` is the
    set of identities whose Power BI edits are respected untouched, and `renames` the identities
    flagged as rename candidates.
    """
    approved = approved or {}
    dependents = {} if dependents is None else dependents
    out = _Out()

    for key in sorted(set(base) | set(sv) | set(pbi)):
        c = _Ctx(key, base.get(key), sv.get(key), pbi.get(key))
        if c.s == c.p:
            continue
        if key.identity in disowned:
            out.skipped.append(key)
            continue
        pbi_moved, sv_moved = c.p != c.b, c.s != c.b
        ok = approved.get(key)
        if ok is not None and ok.state != c.st:
            ok = None  # the world moved since it was approved

        # Destructive and rename changes with dependents are held, even on auto jobs.
        if key.attr in _DESTRUCTIVE:
            deps = sorted(dependents.get(key.identity, ()))
            if key.identity in renames:
                out.held.append(c.item(RENAME, Code.SYNC_RENAME_CANDIDATE, ", ".join(deps)))
                continue
            if deps and ok is None:
                out.held.append(c.item(DESTRUCTIVE, Code.SYNC_HELD_DESTRUCTIVE, ", ".join(deps)))
                continue

        if ok is not None:
            _apply_approval(ok, c, policy, out)
        elif pbi_moved and not sv_moved:
            _from_pbi(c, policy, out)
        elif sv_moved and not pbi_moved:
            _from_sv(c, policy, out)
        else:
            owner = policy.owner(key.attr)
            if owner is Owner.SNOWFLAKE:
                out.to_pbi.append(Change(key, c.s, "conflict: Snowflake owns this attribute"))
            elif owner is Owner.POWERBI and key.attr != Attr.EXPRESSION.value:
                _from_pbi(c, policy, out)
            else:
                out.review.append(c.item(CONFLICT, Code.SYNC_CONFLICT))

    return SyncPlan(
        tuple(out.to_pbi),
        tuple(out.to_sv),
        tuple(out.review),
        tuple(out.held),
        tuple(out.drift),
        tuple(out.skipped),
    )


def _apply_approval(ok: Approval, c: _Ctx, policy: Policy, out: _Out) -> None:
    if ok.take == "sv":
        out.to_pbi.append(Change(c.key, ok.value if ok.value is not None else c.s, "approved"))
    elif policy.is_writer:
        out.to_sv.append(Change(c.key, ok.value if ok.value is not None else c.p, "approved"))


def _from_pbi(c: _Ctx, policy: Policy, out: _Out) -> None:
    if not policy.is_writer:
        out.drift.append(Change(c.key, c.p, "drift on a non-writer job"))
        if policy.non_writer_drift is Drift.REVERT:
            out.to_pbi.append(Change(c.key, c.s, "revert drift"))
        elif policy.non_writer_drift is Drift.HOLD:
            out.review.append(c.item(APPROVAL, Code.SYNC_CONFLICT, "drift held"))
        return
    if c.key.attr == Attr.EXPRESSION.value:
        out.review.append(c.item(UNTRANSLATABLE, Code.SYNC_UNTRANSLATABLE))
    elif policy.auto_apply_sv:
        out.to_sv.append(Change(c.key, c.p, "Power BI edit"))
    else:
        out.review.append(c.item(APPROVAL, None, "write to Snowflake needs approval"))


def _from_sv(c: _Ctx, policy: Policy, out: _Out) -> None:
    if policy.auto_apply_pbi:
        out.to_pbi.append(Change(c.key, c.s, "Snowflake edit"))
    else:
        out.review.append(c.item(APPROVAL, None, "write to Power BI needs approval"))
