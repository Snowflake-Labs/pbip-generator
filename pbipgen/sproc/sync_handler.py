# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Entry points for the sync procedures in `sql/sync.sql`.

The scheduled and interactive procedures differ only in who runs them: the TASK calls
`RUN_SYNC_JOB`, a caller's-rights procedure (the run acts as the task's owner, because Snowflake
refuses `SYSTEM$CREATE_SEMANTIC_VIEW_FROM_YAML` in owner's rights), while the app calls
`PLAN_SYNC_JOB`, `SAVE_SYNC_JOB` and friends as the signed-in role and `APPLY_SV_REVIEW` as the
approver (caller's rights, so the approver's own privileges and identity are checked and
audited). The run algorithm itself lives in `pbipgen.sync.runtime` and is tested against a fake.

Fabric credentials come from the Snowflake SECRET `PBIPGEN_FABRIC_SP`, a JSON string holding
`tenant_id`, `client_id` and `client_secret`; it is read through `_snowflake`, which exists only
inside a procedure, so the reader is injectable.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from typing import Any

from pbipgen.diagnostics import Code
from pbipgen.publish.fabric import (
    FabricClient,
    Redactor,
    service_principal_tokens,
    urllib_transport,
)
from pbipgen.sproc.handler import build_model_and_target
from pbipgen.sync.gateway import Channels, SnowflakeGateway
from pbipgen.sync.policy import Policy, schedule_problems
from pbipgen.sync.runtime import Mode, RunResult, SyncError, run_sync_job

SECRET_ALIAS = "fabric_sp"  # noqa: S105 -- the SECRET alias, not a credential
_IDENT = re.compile(r"^[A-Za-z0-9_]{1,64}$")
_STATES = {"PAUSE": "PAUSED", "RESUME": "ACTIVE"}

SecretReader = Callable[[str], str]


def _default_secret(alias: str) -> str:
    import _snowflake  # type: ignore[import-not-found]  # only importable in a procedure

    return str(_snowflake.get_generic_secret_string(alias))


def fabric_env(secret_json: str) -> dict[str, str]:
    """The `PBIPGEN_PBI_*` mapping `service_principal_tokens` reads, from the secret's JSON."""
    try:
        data = json.loads(secret_json)
        return {
            "PBIPGEN_PBI_TENANT_ID": str(data["tenant_id"]),
            "PBIPGEN_PBI_CLIENT_ID": str(data["client_id"]),
            "PBIPGEN_PBI_CLIENT_SECRET": str(data["client_secret"]),
        }
    except (ValueError, KeyError, TypeError) as exc:
        raise SyncError(
            Code.SYNC_AUTH_FAILED,
            "the secret must be JSON with tenant_id, client_id and client_secret",
        ) from exc


def _load_model(session: Any, view_fqn: str) -> Any:
    model, _target = build_model_and_target(
        session,
        view_fqn,
        server="",
        warehouse="",
        mode="directQuery",
        role="",
        implementation="2.0",
    )
    return model


def build_fabric(read_secret: SecretReader = _default_secret) -> FabricClient:
    redactor = Redactor()
    tokens = service_principal_tokens(
        fabric_env(read_secret(SECRET_ALIAS)), urllib_transport, redactor
    )
    return FabricClient(tokens, transport=urllib_transport, redactor=redactor)


def read_channels(session: Any, schema_fqn: str) -> Channels:
    rows = session.sql(
        "SELECT NOTIFY_WEBHOOK_INTEGRATION, NOTIFY_EMAIL_INTEGRATION, NOTIFY_EMAIL_TO "  # noqa: S608
        f"FROM {schema_fqn}.PBIPGEN_SYNC_SETTINGS LIMIT 1"
    ).collect()
    if not rows:
        return Channels()
    return Channels(*(str(v or "") for v in rows[0][:3]))


def build_gateway(
    session: Any,
    schema_fqn: str,
    *,
    read_secret: SecretReader = _default_secret,
    channels: Channels | None = None,
) -> SnowflakeGateway:
    fabric = build_fabric(read_secret)
    return SnowflakeGateway(session, fabric, schema_fqn, _load_model, channels=channels)


def result_dict(result: RunResult) -> dict[str, Any]:
    plan = result.plan
    items: list[dict[str, Any]] = []
    if plan is not None:
        for kind, group in (("review", plan.plan.review), ("held", plan.plan.held)):
            items.extend(
                {
                    "group": kind,
                    "kind": i.kind,
                    "key": [i.key.kind, i.key.identity, i.key.attr],
                    "base": i.base,
                    "sv": i.sv,
                    "pbi": i.pbi,
                    "detail": i.detail,
                }
                for i in group
            )
    return {
        "run_id": result.run_id,
        "status": result.status,
        "code": result.code.value if result.code else None,
        "detail": result.detail,
        "to_pbi": result.to_pbi,
        "to_sv": result.to_sv,
        "review": result.review,
        "held": result.held,
        "skipped": list(result.skipped),
        "items": items,
    }


def run_job(
    session: Any,
    schema_fqn: str,
    job_id: str,
    mode: str = "RUN",
    *,
    read_secret: SecretReader = _default_secret,
    channels: Channels | None = None,
) -> dict[str, Any]:
    """`RUN_SYNC_JOB` (mode RUN or ADOPT), `PLAN_SYNC_JOB` (mode DRY_RUN)."""
    gw = build_gateway(
        session,
        schema_fqn,
        read_secret=read_secret,
        channels=channels if channels is not None else read_channels(session, schema_fqn),
    )
    return result_dict(run_sync_job(gw, job_id, Mode(mode.upper())))


def _task_name(schema_fqn: str, job_id: str) -> str:
    return f"{schema_fqn}.PBIPGEN_SYNC_{job_id}"


def _literal(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "''") + "'"


def save_job(session: Any, schema_fqn: str, job: Mapping[str, Any]) -> dict[str, Any]:
    """`SAVE_SYNC_JOB`: validate, enforce the single writer, upsert the row, (re)create the task."""
    job_id = str(job["job_id"])
    if not _IDENT.match(job_id):
        raise ValueError("job_id may only contain letters, digits and underscores")
    schedule = str(job.get("schedule") or "")
    problems = schedule_problems(schedule)
    if problems:
        raise ValueError("; ".join(problems))
    warehouse = str(job.get("warehouse") or "")
    if not warehouse:
        raise ValueError("a warehouse is required to run the task")
    policy = dict(job.get("policy") or {})
    Policy.from_overrides(policy)  # rejects unknown keys and owners

    view_fqn = str(job["view_fqn"])
    is_writer = bool(job.get("is_writer"))
    jobs = f"{schema_fqn}.PBIPGEN_SYNC_JOBS"
    session.sql("BEGIN").collect()
    try:
        if is_writer:
            clash = session.sql(
                f"SELECT JOB_ID FROM {jobs} WHERE VIEW_FQN = ? AND IS_WRITER AND JOB_ID <> ?",  # noqa: S608
                params=[view_fqn, job_id],
            ).collect()
            if clash:
                raise SyncError(
                    Code.SYNC_MULTIPLE_WRITERS,
                    f"{Code.SYNC_MULTIPLE_WRITERS.value}: {view_fqn} already has a writer job "
                    f"({clash[0][0]}); only one may write back",
                )
        session.sql(
            f"MERGE INTO {jobs} t USING (SELECT ? AS JOB_ID, ? AS VIEW_FQN, ? AS WORKSPACE_ID, "  # noqa: S608
            "? AS MODEL_ID, ? AS IS_WRITER, ? AS POLICY, ? AS SCHEDULE, ? AS WAREHOUSE) s "
            "ON t.JOB_ID = s.JOB_ID "
            "WHEN MATCHED THEN UPDATE SET VIEW_FQN = s.VIEW_FQN, WORKSPACE_ID = s.WORKSPACE_ID, "
            "MODEL_ID = s.MODEL_ID, IS_WRITER = s.IS_WRITER, POLICY = PARSE_JSON(s.POLICY), "
            "SCHEDULE = s.SCHEDULE, WAREHOUSE = s.WAREHOUSE, "
            "LOCK_RUN_ID = IFF(t.LOCK_EXPIRES_AT < CURRENT_TIMESTAMP(), NULL, t.LOCK_RUN_ID), "
            "LOCK_EXPIRES_AT = IFF(t.LOCK_EXPIRES_AT < CURRENT_TIMESTAMP(), NULL, "
            "t.LOCK_EXPIRES_AT), "
            "CONSECUTIVE_FAILURES = 0, STATUS = IFF(t.STATUS = 'FAILED', 'ACTIVE', t.STATUS) "
            "WHEN NOT MATCHED THEN INSERT (JOB_ID, VIEW_FQN, WORKSPACE_ID, MODEL_ID, IS_WRITER, "
            "POLICY, SCHEDULE, WAREHOUSE, STATUS) VALUES (s.JOB_ID, s.VIEW_FQN, s.WORKSPACE_ID, "
            "s.MODEL_ID, s.IS_WRITER, PARSE_JSON(s.POLICY), s.SCHEDULE, s.WAREHOUSE, 'ACTIVE')",
            params=[
                job_id,
                view_fqn,
                str(job["workspace_id"]),
                str(job["model_id"]),
                is_writer,
                json.dumps(policy),
                schedule,
                warehouse,
            ],
        ).collect()
        session.sql("COMMIT").collect()
    except Exception:
        session.sql("ROLLBACK").collect()
        raise

    task = _task_name(schema_fqn, job_id)
    session.sql(
        f"CREATE OR REPLACE TASK {task} WAREHOUSE = {_quote(warehouse)} "
        f"SCHEDULE = {_literal(schedule)} ALLOW_OVERLAPPING_EXECUTION = FALSE "
        "SUSPEND_TASK_AFTER_NUM_FAILURES = 5 "
        f"AS CALL {schema_fqn}.RUN_SYNC_JOB({_literal(job_id)}, 'RUN')"
    ).collect()
    session.sql(f"ALTER TASK {task} RESUME").collect()
    return {"job_id": job_id, "task": task}


def _quote(ident: str) -> str:
    return '"' + ident.strip('"').replace('"', '""') + '"'


def set_state(session: Any, schema_fqn: str, action: str, job_id: str = "") -> dict[str, Any]:
    """`SET_SYNC_STATE`: PAUSE / RESUME / UNLOCK one job, or PAUSE_ALL / RESUME_ALL (kill switch).

    UNLOCK clears a run lock left by a killed RUN so the next run is not SKIPPED until expiry.
    """
    action = action.upper()
    jobs = f"{schema_fqn}.PBIPGEN_SYNC_JOBS"
    if action in ("PAUSE_ALL", "RESUME_ALL"):
        paused = action == "PAUSE_ALL"
        session.sql(
            f"UPDATE {schema_fqn}.PBIPGEN_SYNC_SETTINGS SET GLOBAL_PAUSED = ?",  # noqa: S608
            params=[paused],
        ).collect()
        rows = session.sql(f"SELECT JOB_ID FROM {jobs}").collect()  # noqa: S608
        verb = "SUSPEND" if paused else "RESUME"
        for r in rows:
            if _IDENT.match(str(r[0])):
                session.sql(f"ALTER TASK IF EXISTS {_task_name(schema_fqn, r[0])} {verb}").collect()
        return {"paused": paused, "jobs": len(rows)}
    if action == "UNLOCK" and _IDENT.match(job_id):
        session.sql(
            f"UPDATE {jobs} SET LOCK_RUN_ID = NULL, LOCK_EXPIRES_AT = NULL WHERE JOB_ID = ?",  # noqa: S608
            params=[job_id],
        ).collect()
        session.sql(
            f"INSERT INTO {schema_fqn}.PBIPGEN_SYNC_AUDIT (JOB_ID, RUN_ID, EVENT, DETAIL) "
            "SELECT ?, NULL, 'UNLOCK', PARSE_JSON(?)",
            params=[job_id, json.dumps({"by": "SET_SYNC_STATE"})],
        ).collect()
        return {"job_id": job_id, "unlocked": True}
    if action not in _STATES or not _IDENT.match(job_id):
        raise ValueError(
            "action must be PAUSE, RESUME, UNLOCK, PAUSE_ALL or RESUME_ALL, with a job id"
        )
    session.sql(
        f"UPDATE {jobs} SET STATUS = ?, CONSECUTIVE_FAILURES = 0 WHERE JOB_ID = ?",  # noqa: S608
        params=[_STATES[action], job_id],
    ).collect()
    verb = "SUSPEND" if action == "PAUSE" else "RESUME"
    session.sql(f"ALTER TASK IF EXISTS {_task_name(schema_fqn, job_id)} {verb}").collect()
    return {"job_id": job_id, "status": _STATES[action]}


MAX_DECIDE_ITEMS = 100


def decide_review(
    session: Any,
    schema_fqn: str,
    item_ids: list[int],
    decision: str,
    reason: str = "",
    take: str | None = None,
) -> dict[str, Any]:
    """`APPLY_SV_REVIEW` (caller's rights): record the approver's decision on review items.

    The approver must hold `PBIPGEN_SYNC_ADMIN` and be able to DESCRIBE the item's view with their
    own role. The next scheduled run applies approved items through the same guarded write path.
    """
    decision = decision.upper()
    if decision not in ("APPROVED", "REJECTED"):
        raise ValueError("decision must be APPROVED or REJECTED")
    if not item_ids or len(item_ids) > MAX_DECIDE_ITEMS:
        raise ValueError(f"decide between 1 and {MAX_DECIDE_ITEMS} items at a time")
    take = (take or "").lower() or None
    if take not in (None, "sv", "pbi"):
        raise ValueError("take must be sv or pbi")
    admin = session.sql("SELECT IS_ROLE_IN_SESSION('PBIPGEN_SYNC_ADMIN')").collect()
    if not admin or not admin[0][0]:
        raise PermissionError("approving needs the PBIPGEN_SYNC_ADMIN role")
    review, jobs = f"{schema_fqn}.PBIPGEN_SYNC_REVIEW", f"{schema_fqn}.PBIPGEN_SYNC_JOBS"
    decided = 0
    for item_id in item_ids:
        rows = session.sql(
            f"SELECT j.VIEW_FQN, r.KIND, NULLIF(r.TAKE, 'None') FROM {review} r "  # noqa: S608
            f"JOIN {jobs} j ON j.JOB_ID = r.JOB_ID WHERE r.ITEM_ID = ? AND r.STATE = 'OPEN'",
            params=[item_id],
        ).collect()
        if not rows:
            continue
        session.sql("DESCRIBE SEMANTIC VIEW IDENTIFIER(?)", params=[rows[0][0]]).collect()
        if decision == "APPROVED" and rows[0][1] == "UNTRANSLATABLE" and not reason:
            raise ValueError("approving an untranslatable item needs the verified SQL and a reason")
        if decision == "APPROVED" and rows[0][1] == "CONFLICT" and not (take or rows[0][2]):
            raise ValueError("approving a conflict needs take=sv or take=pbi")
        session.sql(
            f"UPDATE {review} SET STATE = ?, DECIDED_BY = CURRENT_USER(), "  # noqa: S608
            "DECIDED_AT = CURRENT_TIMESTAMP(), DECISION_NOTE = ?, "
            "TAKE = COALESCE(NULLIF(?, 'None'), NULLIF(TAKE, 'None')) "
            "WHERE ITEM_ID = ?",
            params=[decision, reason, take, item_id],
        ).collect()
        decided += 1
    return {"decided": decided}


def rollback_job(session: Any, schema_fqn: str, job_id: str, version: int) -> dict[str, Any]:
    """`ROLLBACK_SYNC_JOB`: make a stored BASE snapshot current again, so the next run re-plans.

    Rolling back re-bases the job rather than rewriting either side: the differences that appear
    are then planned (and, where owners allow, applied) by the ordinary guarded write path.
    """
    snapshots = f"{schema_fqn}.PBIPGEN_SYNC_SNAPSHOTS"
    rows = session.sql(
        f"SELECT CONTENT_HASH, FIELDS FROM {snapshots} "  # noqa: S608
        "WHERE JOB_ID = ? AND SIDE = 'BASE' AND VERSION = ?",
        params=[job_id, version],
    ).collect()
    if not rows:
        raise ValueError(f"job {job_id} has no BASE snapshot v{version}")
    latest = session.sql(
        f"SELECT COALESCE(MAX(VERSION), 0) FROM {snapshots} WHERE JOB_ID = ? AND SIDE = 'BASE'",  # noqa: S608
        params=[job_id],
    ).collect()
    new_version = int(latest[0][0]) + 1
    session.sql(
        f"INSERT INTO {snapshots} (JOB_ID, SIDE, VERSION, CONTENT_HASH, FIELDS) "
        "SELECT ?, 'BASE', ?, ?, PARSE_JSON(?)",
        params=[job_id, new_version, rows[0][0], rows[0][1]],
    ).collect()
    session.sql(
        f"INSERT INTO {schema_fqn}.PBIPGEN_SYNC_AUDIT (JOB_ID, RUN_ID, EVENT, DETAIL) "
        "SELECT ?, NULL, 'ROLLBACK', PARSE_JSON(?)",
        params=[job_id, json.dumps({"to_version": version, "new_version": new_version})],
    ).collect()
    return {"job_id": job_id, "base_version": new_version}


def migrate_publish_records(
    session: Any,
    schema_fqn: str,
    views: Mapping[str, str],
    *,
    fabric: FabricClient | None = None,
    read_secret: SecretReader = _default_secret,
) -> dict[str, Any]:
    """`MIGRATE_PUBLISH_RECORDS`: key existing publish records by Fabric ids and link them to views.

    A record knows only workspace and item *names*; the semantic view it came from is not stored,
    so `views` maps `"<workspace>/<item name>"` to a view FQN. Each mapped record gets its
    WORKSPACE_ID, ITEM_ID and VIEW_FQN. A sync job already saved for the same workspace and model
    is linked (JOB_ID) and receives the record's manifest, so ownership carries over. Records
    that are unmapped or cannot be resolved are reported, never guessed.
    """
    records = f"{schema_fqn}.PBIPGEN_PUBLISH_RECORDS"
    jobs = f"{schema_fqn}.PBIPGEN_SYNC_JOBS"
    rows = session.sql(
        f"SELECT WORKSPACE, ITEM_NAME, TO_JSON(MANIFEST) FROM {records} "  # noqa: S608
        "WHERE ITEM_TYPE = 'SemanticModel' AND ITEM_ID IS NULL"
    ).collect()
    client = fabric or build_fabric(read_secret)
    migrated: list[str] = []
    skipped: dict[str, str] = {}
    for workspace, item, manifest in ((r[0], r[1], r[2]) for r in rows):
        key = f"{workspace}/{item}"
        view = views.get(key)
        if not view:
            skipped[key] = "no view was given for it"
            continue
        try:
            ws = client.workspace(workspace)
            model = client.semantic_model(str(ws["id"]), item)
        except Exception as exc:  # unresolved names are reported, the rest still migrate
            skipped[key] = str(exc)
            continue
        if model is None:
            skipped[key] = "the semantic model does not exist in the workspace"
            continue
        ws_id, model_id = str(ws["id"]), str(model["id"])
        linked = session.sql(
            f"SELECT JOB_ID FROM {jobs} WHERE WORKSPACE_ID = ? AND MODEL_ID = ?",  # noqa: S608
            params=[ws_id, model_id],
        ).collect()
        job_id = str(linked[0][0]) if linked else None
        session.sql(
            f"UPDATE {records} SET WORKSPACE_ID = ?, ITEM_ID = ?, VIEW_FQN = ?, JOB_ID = ? "  # noqa: S608
            "WHERE WORKSPACE = ? AND ITEM_NAME = ? AND ITEM_TYPE = 'SemanticModel'",
            params=[ws_id, model_id, view, job_id, workspace, item],
        ).collect()
        if job_id and manifest:
            session.sql(
                f"UPDATE {jobs} SET MANIFEST = PARSE_JSON(?) WHERE JOB_ID = ?",  # noqa: S608
                params=[manifest, job_id],
            ).collect()
        migrated.append(key)
    return {"migrated": migrated, "skipped": skipped}


def require_role(session: Any, role: str) -> None:
    """Interactive entry points of owner's-rights procedures check the caller's session roles."""
    if not _IDENT.match(role):
        raise ValueError("invalid role name")
    rows = session.sql(f"SELECT IS_ROLE_IN_SESSION('{role}')").collect()
    if not rows or not rows[0][0]:
        raise PermissionError(f"this needs the {role} role")
