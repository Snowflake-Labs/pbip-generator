# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""`plan_sync`: the pure planner shared by dry runs and real runs."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass

from pbipgen.genctx import GenerationContext
from pbipgen.ir import Model
from pbipgen.sync.fields import Attr, FieldKey, Fields, content_hash
from pbipgen.sync.from_sv import fields_from_model
from pbipgen.sync.from_tmdl import fields_from_parts
from pbipgen.sync.identity import Rename, detect_renames, rename_identities
from pbipgen.sync.merge3 import UNTRANSLATABLE, Approval, SyncPlan, three_way
from pbipgen.sync.policy import Policy
from pbipgen.sync.reverse import ReverseContext, get_translator
from pbipgen.sync.reverse.base import Proposal, Untranslatable


@dataclass(frozen=True)
class EnginePlan:
    plan: SyncPlan
    sv: Fields
    pbi: Fields
    sv_hash: str
    pbi_hash: str
    renames: tuple[Rename, ...]
    proposals: tuple[Proposal | Untranslatable, ...]
    needs_adoption: bool


def plan_sync(
    base: Fields | None,
    model: Model,
    ctx: GenerationContext,
    pbi_parts: Mapping[str, str],
    policy: Policy,
    *,
    approvals: Mapping[FieldKey, Approval] | None = None,
    dependents: Mapping[str, Collection[str]] | None = None,
    disowned: Collection[str] = (),
    view_yaml: str = "",
) -> EnginePlan:
    """Plan one sync. With no `base` nothing is planned: the job must be adopted first."""
    sv_side = fields_from_model(model, ctx)
    tags = dict(sv_side.tags)
    for identity in {k.identity for k in base or ()}:
        # an object the view dropped keeps its identity
        tags.setdefault(ctx.uuid_for(identity), identity)
    pbi = fields_from_parts(pbi_parts, tags)
    sv_hash, pbi_hash = content_hash(sv_side.fields), content_hash(pbi)
    if base is None:
        return EnginePlan(SyncPlan(), sv_side.fields, pbi, sv_hash, pbi_hash, (), (), True)

    renames = detect_renames(base, sv_side.fields, pbi)
    plan = three_way(
        base,
        sv_side.fields,
        pbi,
        policy,
        approved=approvals,
        dependents=dependents,
        disowned=disowned,
        renames=rename_identities(renames),
    )
    keys = [i.key for i in plan.review if i.kind == UNTRANSLATABLE]
    proposals: list[Proposal | Untranslatable] = []
    if keys:
        translator = get_translator(policy.reverse_translator)
        proposals = translator.translate(
            keys,
            ReverseContext(
                base,
                sv_side.fields,
                pbi,
                view_yaml,
                policy.reverse_model,
                policy.max_measures_per_run,
            ),
        )
    return EnginePlan(
        plan, sv_side.fields, pbi, sv_hash, pbi_hash, tuple(renames), tuple(proposals), False
    )


def adopt_baseline(model: Model, ctx: GenerationContext) -> Fields:
    """The default adoption baseline: what the generator produces from the current view."""
    return fields_from_model(model, ctx).fields


__all__ = ["Attr", "EnginePlan", "adopt_baseline", "plan_sync"]
