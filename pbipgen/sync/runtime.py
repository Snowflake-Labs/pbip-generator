# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""`run_sync_job`: the only sync module that performs I/O, and only through a `Gateway`.

The gateway is injected, so the whole run algorithm (pause check, lock, read both sides, plan,
guarded writes, snapshot, audit, notify, unlock) is tested against an in-memory fake. Run ids and
timestamps come from the gateway (SQL `UUID_STRING()` / `CURRENT_TIMESTAMP()`), never from here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Protocol

from pbipgen.diagnostics import Code
from pbipgen.genctx import GenerationContext
from pbipgen.ir import Model
from pbipgen.sync import apply_pbi, apply_sv, equivalence
from pbipgen.sync.engine import EnginePlan, adopt_baseline, plan_sync
from pbipgen.sync.fields import FieldKey, Fields, content_hash
from pbipgen.sync.impact import LazyDependents, Usage
from pbipgen.sync.merge3 import Approval, Change
from pbipgen.sync.policy import Policy
from pbipgen.sync.reverse.base import Proposal, Untranslatable


class Mode(str, Enum):
    RUN = "RUN"
    DRY_RUN = "DRY_RUN"
    ADOPT = "ADOPT"


class SyncError(Exception):
    def __init__(self, code: Code, message: str) -> None:
        super().__init__(message)
        self.code = code


class ViewMissing(SyncError):
    def __init__(self, view: str) -> None:
        super().__init__(Code.SYNC_VIEW_DROPPED, f"semantic view {view} no longer exists")


class ModelMissing(SyncError):
    def __init__(self, model: str) -> None:
        super().__init__(Code.SYNC_MODEL_MISSING, f"Power BI model {model} no longer exists")


class AuthFailed(SyncError):
    def __init__(self, detail: str) -> None:
        super().__init__(Code.SYNC_AUTH_FAILED, f"Fabric authentication failed: {detail}")


class StaleWrite(SyncError):
    def __init__(self, side: str) -> None:
        super().__init__(Code.SYNC_STALE_WRITE, f"{side} changed while the sync was running")


class YamlRejected(SyncError):
    def __init__(self, detail: str) -> None:
        super().__init__(Code.SYNC_YAML_VERIFY_FAILED, f"view YAML failed verification: {detail}")


@dataclass(frozen=True)
class Job:
    job_id: str
    view_fqn: str
    workspace_id: str
    model_id: str
    is_writer: bool
    policy: Policy
    status: str = "ACTIVE"
    failures: int = 0


@dataclass(frozen=True)
class ViewState:
    model: Model
    ctx: GenerationContext
    yaml_text: str


class Gateway(Protocol):
    """Everything the run touches outside this process."""

    def new_run_id(self) -> str: ...
    def global_paused(self) -> bool: ...
    def get_job(self, job_id: str) -> Job: ...
    def try_lock(self, job_id: str, run_id: str) -> bool: ...
    def unlock(self, job_id: str, run_id: str) -> None: ...
    def set_status(self, job_id: str, status: str, detail: str = "") -> None: ...
    def record_failure(self, job_id: str) -> int: ...
    def clear_failures(self, job_id: str) -> None: ...

    def load_view(self, view_fqn: str) -> ViewState: ...
    def get_pbi_parts(self, workspace_id: str, model_id: str) -> dict[str, bytes]: ...
    def put_pbi_parts(
        self, workspace_id: str, model_id: str, parts: Mapping[str, bytes]
    ) -> None: ...
    def refresh(self, workspace_id: str, model_id: str) -> None: ...
    def run_dax(self, workspace_id: str, model_id: str, dax: str) -> list[tuple[Any, ...]]: ...
    def run_sql(self, sql: str) -> list[tuple[Any, ...]]: ...
    def scratch_view(self, view_fqn: str, yaml_text: str) -> AbstractContextManager[str]: ...
    def verify_yaml(self, view_fqn: str, yaml_text: str) -> None: ...
    def alter_view(self, view_fqn: str, yaml_text: str) -> None: ...

    def load_base(self, job_id: str) -> Fields | None: ...
    def save_snapshot(self, job_id: str, side: str, content_hash: str, fields: Fields) -> int: ...
    def approvals(self, job_id: str) -> dict[FieldKey, Approval]: ...
    def upsert_review(self, job_id: str, run_id: str, plan: EnginePlan) -> None: ...
    def mark_applied(self, job_id: str, keys: Sequence[FieldKey]) -> None: ...
    def audit(self, job_id: str, run_id: str, event: str, detail: Mapping[str, object]) -> None: ...
    def record_run(
        self, job_id: str, run_id: str, mode: str, status: str, summary: Mapping[str, object]
    ) -> None: ...
    def notify(self, job_id: str, event: str, message: str) -> None: ...
    def usage(self, job: Job) -> Usage: ...


@dataclass
class RunResult:
    run_id: str
    status: str  # OK | SKIPPED | NOOP | DRY_RUN | NEEDS_ADOPTION | FAILED | ORPHANED | BLOCKED
    code: Code | None = None
    detail: str = ""
    to_pbi: int = 0
    to_sv: int = 0
    review: int = 0
    held: int = 0
    plan: EnginePlan | None = None
    skipped: list[str] = field(default_factory=list)
    approved_applied: list[FieldKey] = field(default_factory=list)


MAX_FAILURES = 3


def _text(parts: Mapping[str, bytes]) -> dict[str, str]:
    return {k: v.decode("utf-8") for k, v in parts.items()}


def _parts_hash(parts: Mapping[str, bytes]) -> str:
    return content_hash({FieldKey("part", k, "bytes"): v.hex() for k, v in parts.items()})


def _new_base(base: Fields, sv: Fields, pbi: Fields) -> dict[FieldKey, str]:
    """Agreed values advance the base; unresolved differences keep their old base value."""
    out: dict[FieldKey, str] = {}
    for k in set(base) | set(sv) | set(pbi):
        if sv.get(k) == pbi.get(k):
            if k in sv:
                out[k] = sv[k]
        elif k in base:
            out[k] = base[k]
    return out


def _guard(gw: Gateway, job: Job, run_id: str, exc: SyncError) -> RunResult:
    detail = str(exc)
    if isinstance(exc, ViewMissing | ModelMissing):
        gw.set_status(job.job_id, "ORPHANED", detail)
        gw.notify(job.job_id, "ORPHANED", detail)
        status = "ORPHANED"
    elif isinstance(exc, AuthFailed):
        gw.set_status(job.job_id, "FAILED", detail)
        gw.notify(job.job_id, "FAILED", detail)
        status = "FAILED"
    else:
        n = gw.record_failure(job.job_id)
        if n >= MAX_FAILURES:
            gw.set_status(job.job_id, "FAILED", detail)
            gw.notify(job.job_id, "FAILED", detail)
        status = "FAILED" if n >= MAX_FAILURES else "RETRY"
    gw.audit(job.job_id, run_id, "ERROR", {"code": exc.code.value, "detail": detail})
    return RunResult(run_id, status, exc.code, detail)


def _record(gw: Gateway, job_id: str, mode: Mode, result: RunResult) -> RunResult:
    """Best effort: a run that did its work is not failed by an unwritable history row."""
    summary = {
        "code": result.code.value if result.code else None,
        "detail": result.detail,
        "to_pbi": result.to_pbi,
        "to_sv": result.to_sv,
        "review": result.review,
        "held": result.held,
    }
    try:
        gw.record_run(job_id, result.run_id, mode.value, result.status, summary)
    except Exception:  # noqa: S110 - history must never fail the run
        pass
    return result


def run_sync_job(gw: Gateway, job_id: str, mode: Mode = Mode.RUN) -> RunResult:
    return _record(gw, job_id, mode, _run_sync_job(gw, job_id, mode))


def _run_sync_job(gw: Gateway, job_id: str, mode: Mode) -> RunResult:
    run_id = gw.new_run_id()
    job = gw.get_job(job_id)
    if gw.global_paused() or job.status in ("PAUSED", "BLOCKED"):
        gw.audit(job_id, run_id, "SKIPPED", {"code": Code.SYNC_PAUSED.value})
        return RunResult(run_id, "SKIPPED", Code.SYNC_PAUSED, "sync is paused")
    if not gw.try_lock(job_id, run_id):
        gw.audit(job_id, run_id, "SKIPPED", {"code": Code.SYNC_LOCK_BUSY.value})
        return RunResult(run_id, "SKIPPED", Code.SYNC_LOCK_BUSY, "another run holds the lock")
    try:
        result = _run(gw, job, run_id, mode)
        if result.status in ("OK", "NOOP", "DRY_RUN", "NEEDS_ADOPTION"):
            gw.clear_failures(job_id)
        return result
    except SyncError as exc:
        return _guard(gw, job, run_id, exc)
    finally:
        gw.unlock(job_id, run_id)


def _run(gw: Gateway, job: Job, run_id: str, mode: Mode) -> RunResult:
    view = gw.load_view(job.view_fqn)
    raw = gw.get_pbi_parts(job.workspace_id, job.model_id)
    parts = _text(raw)

    if mode is Mode.ADOPT:
        adopted = adopt_baseline(view.model, view.ctx)
        gw.save_snapshot(job.job_id, "BASE", content_hash(adopted), adopted)
        gw.audit(job.job_id, run_id, "ADOPT", {"fields": len(adopted)})
        return RunResult(run_id, "OK", detail="baseline adopted")

    base = gw.load_base(job.job_id)
    dependents = LazyDependents({k.identity for k in base or ()}, lambda: gw.usage(job))
    ep = plan_sync(
        base,
        view.model,
        view.ctx,
        parts,
        job.policy,
        approvals=gw.approvals(job.job_id),
        view_yaml=view.yaml_text,
        dependents=dependents,
    )
    gw.save_snapshot(job.job_id, "SV", ep.sv_hash, ep.sv)
    gw.save_snapshot(job.job_id, "PBI", ep.pbi_hash, ep.pbi)
    if ep.needs_adoption or base is None:
        gw.audit(job.job_id, run_id, "NEEDS_ADOPTION", {"code": Code.SYNC_BASE_MISSING.value})
        return RunResult(
            run_id, "NEEDS_ADOPTION", Code.SYNC_BASE_MISSING, "no baseline; adopt first", plan=ep
        )

    plan = ep.plan
    result = RunResult(
        run_id,
        "DRY_RUN" if mode is Mode.DRY_RUN else "OK",
        to_pbi=len(plan.to_pbi),
        to_sv=len(plan.to_sv) if job.is_writer else 0,
        review=len(plan.review),
        held=len(plan.held),
        plan=ep,
    )
    if dependents.usage is not None:
        result.skipped.extend(dependents.usage.notes)
    ep = _probe(gw, job, view, ep, run_id)
    result.plan = ep
    gw.upsert_review(job.job_id, run_id, ep)
    if mode is Mode.DRY_RUN:
        return result

    to_sv: tuple[Change, ...] = plan.to_sv if job.is_writer else ()
    if not (plan.to_pbi or to_sv or plan.review or plan.held):
        result.status = "NOOP"
        return result

    to_pbi = tuple(
        c for c in plan.to_pbi if job.policy.auto_apply_pbi or c.reason == "approved"
    )
    if to_pbi:
        _write_pbi(gw, job, view, parts, raw, to_pbi, ep, result, run_id)
    if to_sv:
        _write_sv(gw, job, view, to_sv, result)

    if result.approved_applied:
        gw.mark_applied(job.job_id, result.approved_applied)

    after_view = gw.load_view(job.view_fqn)
    after_parts = _text(gw.get_pbi_parts(job.workspace_id, job.model_id))
    after = plan_sync(None, after_view.model, after_view.ctx, after_parts, job.policy)
    new_base = _new_base(base, after.sv, after.pbi)
    gw.save_snapshot(job.job_id, "BASE", content_hash(new_base), new_base)
    gw.audit(
        job.job_id,
        run_id,
        "RUN",
        {
            "to_pbi": result.to_pbi,
            "to_sv": result.to_sv,
            "review": result.review,
            "held": result.held,
            "skipped": result.skipped,
        },
    )
    if plan.review or plan.held:
        gw.notify(job.job_id, "REVIEW", f"{len(plan.review)} to review, {len(plan.held)} held")
    return result


def _probe(gw: Gateway, job: Job, view: ViewState, ep: EnginePlan, run_id: str) -> EnginePlan:
    """Check each proposed translation against Power BI; a failed check is a verdict."""
    if not any(isinstance(p, Proposal) for p in ep.proposals):
        return ep
    out: list[Proposal | Untranslatable] = []
    for p in ep.proposals:
        if not isinstance(p, Proposal):
            out.append(p)
            continue
        try:
            res = _check(gw, job, view, p)
        except Exception as exc:
            res = equivalence.inconclusive(f"the check could not run ({type(exc).__name__}: {exc})")
        gw.audit(
            job.job_id,
            run_id,
            "EQUIVALENCE",
            {"key": str(p.key), "verdict": res.verdict.value, "reason": res.reason},
        )
        out.append(_with_verdict(p, res))
    return replace(ep, proposals=tuple(out))


def _with_verdict(p: Proposal, res: equivalence.Result) -> Proposal:
    V = equivalence.Verdict
    if res.verdict is V.MATCH:
        return replace(p, round_trip_exact=True)
    if res.verdict is V.MISMATCH:
        shown = "; ".join(f"{k}: DAX {a} vs SQL {b}" for k, a, b in res.differences[:3])
        note = f"{Code.SYNC_EQUIVALENCE_MISMATCH.value}: results differ ({res.reason}) {shown}"
        return replace(p, round_trip_exact=False, reason=f"{p.reason} {note}".strip())
    note = f"equivalence not checked: {res.reason}"
    return replace(p, reason=f"{p.reason} {note}".strip())


def _check(gw: Gateway, job: Job, view: ViewState, p: Proposal) -> equivalence.Result:
    parts = p.key.identity.split("/")
    table_name, metric = parts[2], parts[-1]
    table = view.model.table(table_name)
    if table is None:
        return equivalence.inconclusive(f"table {table_name} is not in the view")
    patched = apply_sv.apply_changes(
        view.yaml_text, [Change(replace(p.key, attr="expression"), p.sql, "probe")]
    )
    if not patched.applied:
        return equivalence.inconclusive("the metric is not in the view, so there is nothing to run")
    results: dict[str, equivalence.Result] = {}
    with gw.scratch_view(job.view_fqn, patched.yaml_text) as scratch:
        for probe in equivalence.plan_probes([c.name for c in table.columns]):
            dax = gw.run_dax(
                job.workspace_id,
                job.model_id,
                equivalence.dax_query(table_name, metric, probe),
            )
            sql = gw.run_sql(equivalence.sql_query(scratch, table_name, metric, probe))
            results[",".join(probe.dimensions) or "total"] = equivalence.compare(
                dax, sql, job.policy.rel_tol
            )
    return equivalence.overall(results)


def _write_pbi(
    gw: Gateway,
    job: Job,
    view: ViewState,
    parts: dict[str, str],
    raw: Mapping[str, bytes],
    changes: tuple[Change, ...],
    ep: EnginePlan,
    result: RunResult,
    run_id: str = "",
) -> None:
    applied = apply_pbi.apply_changes(
        parts, changes, model=view.model, ctx=view.ctx, tags=_tags(view)
    )
    result.skipped.extend(f"{c.key}: {why}" for c, why in applied.skipped)
    result.to_pbi = len(applied.applied)
    result.approved_applied.extend(c.key for c in applied.applied if c.reason == "approved")
    if not applied.applied:
        return
    if _parts_hash(gw.get_pbi_parts(job.workspace_id, job.model_id)) != _parts_hash(raw):
        raise StaleWrite("the Power BI model")
    patched = {k: v.encode("utf-8") for k, v in applied.parts.items()}
    gw.put_pbi_parts(job.workspace_id, job.model_id, {**raw, **patched})
    if job.policy.refresh_after_write:
        try:
            gw.refresh(job.workspace_id, job.model_id)
        except Exception as exc:  # the write succeeded; a failed refresh is reported, not fatal
            detail = f"{type(exc).__name__}: {exc}"
            gw.audit(job.job_id, run_id, "REFRESH_FAILED", {"detail": detail})
            result.skipped.append(f"refresh after write failed: {detail}")


def _write_sv(
    gw: Gateway, job: Job, view: ViewState, changes: tuple[Change, ...], result: RunResult
) -> None:
    applied = apply_sv.apply_changes(view.yaml_text, changes)
    result.skipped.extend(f"{c.key}: {why}" for c, why in applied.skipped)
    result.to_sv = len(applied.applied)
    result.approved_applied.extend(c.key for c in applied.applied if c.reason == "approved")
    if not applied.applied:
        return
    if gw.load_view(job.view_fqn).yaml_text != view.yaml_text:
        raise StaleWrite("the semantic view")
    try:
        gw.verify_yaml(job.view_fqn, applied.yaml_text)
    except SyncError:
        raise
    except Exception as exc:
        raise YamlRejected(str(exc)) from exc
    gw.alter_view(job.view_fqn, applied.yaml_text)


def _tags(view: ViewState) -> dict[str, str]:
    from pbipgen.sync.from_sv import fields_from_model

    return dict(fields_from_model(view.model, view.ctx).tags)
