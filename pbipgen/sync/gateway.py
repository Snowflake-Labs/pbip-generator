# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: S608 -- only the quoted schema and constant table names are interpolated; values bind.
"""`SnowflakeGateway`: the concrete `runtime.Gateway` over a Snowpark session and Fabric."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any

from pbipgen.diagnostics import Code
from pbipgen.genctx import GenerationContext
from pbipgen.publish.fabric import FabricClient, PublishError
from pbipgen.sync.engine import EnginePlan
from pbipgen.sync.fields import FieldKey, Fields, canonical
from pbipgen.sync.impact import ReportUse, Usage, agent_uses_view, report_fields
from pbipgen.sync.merge3 import Approval
from pbipgen.sync.policy import Policy
from pbipgen.sync.reverse import cortex_complete
from pbipgen.sync.reverse.base import Proposal, Untranslatable
from pbipgen.sync.runtime import (
    AuthFailed,
    Job,
    ModelMissing,
    SyncError,
    ViewMissing,
    ViewState,
)

LOCK_MINUTES = 30
ViewLoader = Callable[[Any, str], Any]  # (session, view_fqn) -> Model


@dataclass(frozen=True)
class Channels:
    """Where notifications go besides the audit log; every field is optional.

    `webhook` names a notification integration of type WEBHOOK (Slack, Teams), `email_integration`
    one of type EMAIL, and `email_to` its comma-separated recipients.
    """

    webhook: str = ""
    email_integration: str = ""
    email_to: str = ""


def from_canonical(text: str) -> dict[FieldKey, str]:
    return {FieldKey(k, i, a): v for k, i, a, v in json.loads(text)}


def _quote_ident(part: str) -> str:
    return '"' + part.replace('"', '""') + '"'


class SnowflakeGateway:
    def __init__(
        self,
        session: Any,
        fabric: FabricClient,
        schema_fqn: str,
        load_model: ViewLoader,
        *,
        channels: Channels | None = None,
    ) -> None:
        self.session = session
        self.fabric = fabric
        self.schema = ".".join(_quote_ident(p.strip('"')) for p in schema_fqn.split("."))
        self.load_model = load_model
        self.channels = channels or Channels()

    # -- plumbing -----------------------------------------------------------

    def _t(self, name: str) -> str:
        return f"{self.schema}.PBIPGEN_SYNC_{name}"

    def _rows(self, sql: str, params: list[Any] | None = None) -> list[Any]:
        return list(self.session.sql(sql, params=params or []).collect())

    def _exec(self, sql: str, params: list[Any] | None = None) -> int:
        rows = self._rows(sql, params)
        # DML returns [Row(number of rows updated=n, ...)]
        return int(rows[0][0]) if rows and isinstance(rows[0][0], int) else 0

    # -- job state ----------------------------------------------------------

    def new_run_id(self) -> str:
        return str(self._rows("SELECT UUID_STRING()")[0][0])

    def global_paused(self) -> bool:
        rows = self._rows(f"SELECT GLOBAL_PAUSED FROM {self._t('SETTINGS')} LIMIT 1")
        return bool(rows and rows[0][0])

    def get_job(self, job_id: str) -> Job:
        rows = self._rows(
            "SELECT JOB_ID, VIEW_FQN, WORKSPACE_ID, MODEL_ID, IS_WRITER, TO_JSON(POLICY), "
            f"STATUS, CONSECUTIVE_FAILURES FROM {self._t('JOBS')} WHERE JOB_ID = ?",
            [job_id],
        )
        if not rows:
            raise SyncError(Code.SYNC_MODEL_MISSING, f"sync job {job_id} does not exist")
        r = rows[0]
        overrides = json.loads(r[5]) if r[5] else None
        policy = replace(Policy.from_overrides(overrides), is_writer=bool(r[4]))
        if policy.reverse_translator == cortex_complete.NAME:
            cortex_complete.bind(self.ai_complete, self._round_trip(r[1]))
        return Job(r[0], r[1], r[2], r[3], bool(r[4]), policy, r[6], int(r[7] or 0))

    def try_lock(self, job_id: str, run_id: str) -> bool:
        return (
            self._exec(
                f"UPDATE {self._t('JOBS')} SET LOCK_RUN_ID = ?, "
                f"LOCK_EXPIRES_AT = DATEADD(minute, {LOCK_MINUTES}, CURRENT_TIMESTAMP()) "
                "WHERE JOB_ID = ? AND (LOCK_RUN_ID IS NULL "
                "OR LOCK_EXPIRES_AT < CURRENT_TIMESTAMP())",
                [run_id, job_id],
            )
            > 0
        )

    def unlock(self, job_id: str, run_id: str) -> None:
        self._exec(
            f"UPDATE {self._t('JOBS')} SET LOCK_RUN_ID = NULL, LOCK_EXPIRES_AT = NULL "
            "WHERE JOB_ID = ? AND LOCK_RUN_ID = ?",
            [job_id, run_id],
        )

    def set_status(self, job_id: str, status: str, detail: str = "") -> None:
        self._exec(
            f"UPDATE {self._t('JOBS')} SET STATUS = ?, STATUS_DETAIL = ? WHERE JOB_ID = ?",
            [status, detail, job_id],
        )

    def record_failure(self, job_id: str) -> int:
        self._exec(
            f"UPDATE {self._t('JOBS')} SET CONSECUTIVE_FAILURES = CONSECUTIVE_FAILURES + 1 "
            "WHERE JOB_ID = ?",
            [job_id],
        )
        rows = self._rows(
            f"SELECT CONSECUTIVE_FAILURES FROM {self._t('JOBS')} WHERE JOB_ID = ?", [job_id]
        )
        return int(rows[0][0]) if rows else 0

    def clear_failures(self, job_id: str) -> None:
        self._exec(
            f"UPDATE {self._t('JOBS')} SET CONSECUTIVE_FAILURES = 0 WHERE JOB_ID = ?", [job_id]
        )

    def _round_trip(self, view_fqn: str) -> cortex_complete.RoundTrip:
        """Forward-translate a proposed SQL expression, to tell whether it round-trips exactly."""
        from pbipgen.translate.dax import TranslationContext, translate

        def forward(key: FieldKey, sql: str) -> str | None:
            model = self.load_model(self.session, view_fqn)
            table = model.table(key.identity.split("/")[2])
            if table is None:
                return None
            ctx = TranslationContext.build(
                {t.name: [c.name for c in t.columns] for t in model.tables},
                [m.name for t in model.tables for m in t.measures],
                home_table=table.name,
            )
            return translate(sql, ctx, name=cortex_complete.metric_name(key))

        return forward

    def ai_complete(self, model: str, prompt: str, response_format: Mapping[str, Any]) -> str:
        """One `AI_COMPLETE` call (public Cortex function); any failure is the caller's fallback."""
        rows = self._rows(
            "SELECT AI_COMPLETE(model => ?, prompt => ?, model_parameters => "
            "PARSE_JSON('{\"temperature\": 0}'), response_format => PARSE_JSON(?))",
            [model, prompt, json.dumps(response_format)],
        )
        return str(rows[0][0])

    # -- Snowflake side -----------------------------------------------------

    def _yaml(self, view_fqn: str) -> str:
        try:
            rows = self._rows("SELECT SYSTEM$READ_YAML_FROM_SEMANTIC_VIEW(?)", [view_fqn])
        except Exception as exc:
            raise ViewMissing(view_fqn) from exc
        if not rows or rows[0][0] is None:
            raise ViewMissing(view_fqn)
        return str(rows[0][0])

    def load_view(self, view_fqn: str) -> ViewState:
        yaml_text = self._yaml(view_fqn)
        try:
            model = self.load_model(self.session, view_fqn)
        except ValueError:
            raise
        except Exception as exc:
            raise ViewMissing(view_fqn) from exc
        return ViewState(model, GenerationContext(), yaml_text)

    def _target_schema(self, view_fqn: str) -> str:
        return ".".join(view_fqn.split(".")[:-1])

    def verify_yaml(self, view_fqn: str, yaml_text: str) -> None:
        self._rows(
            "CALL SYSTEM$CREATE_SEMANTIC_VIEW_FROM_YAML(?, ?, TRUE)",
            [self._target_schema(view_fqn), yaml_text],
        )

    def alter_view(self, view_fqn: str, yaml_text: str) -> None:
        # The only place that replaces a live view; isolated so its semantics can be adjusted.
        self._rows(
            "CALL SYSTEM$CREATE_SEMANTIC_VIEW_FROM_YAML(?, ?, FALSE)",
            [self._target_schema(view_fqn), yaml_text],
        )

    # -- Power BI side ------------------------------------------------------

    def _fabric(self, model_id: str, call: Callable[[], Any]) -> Any:
        try:
            return call()
        except PublishError as exc:
            if exc.diagnostic.code == Code.PUBLISH_AUTH_FAILED:
                raise AuthFailed(str(exc)) from exc
            text = str(exc)
            if "404" in text or "not found" in text.lower():
                raise ModelMissing(model_id) from exc
            raise SyncError(Code.SYNC_STALE_WRITE, text) from exc

    def get_pbi_parts(self, workspace_id: str, model_id: str) -> dict[str, bytes]:
        return dict(
            self._fabric(model_id, lambda: self.fabric.get_definition(workspace_id, model_id))
        )

    def put_pbi_parts(self, workspace_id: str, model_id: str, parts: Mapping[str, bytes]) -> None:
        self._fabric(
            model_id,
            lambda: self.fabric.update_definition(workspace_id, model_id, model_id, parts),
        )

    def refresh(self, workspace_id: str, model_id: str) -> None:
        self._fabric(model_id, lambda: self.fabric.refresh(workspace_id, model_id, model_id))

    def run_dax(self, workspace_id: str, model_id: str, dax: str) -> list[tuple[Any, ...]]:
        return list(
            self._fabric(
                model_id, lambda: self.fabric.execute_queries(workspace_id, model_id, dax)
            )
        )

    def run_sql(self, sql: str) -> list[tuple[Any, ...]]:
        return [tuple(r) for r in self._rows(sql)]

    @contextmanager
    def scratch_view(self, view_fqn: str, yaml_text: str) -> Iterator[str]:
        """A throwaway copy of the view in the scratch schema, dropped on exit."""
        parts = [p.strip('"') for p in view_fqn.split(".")]
        scratch_schema = f"{_quote_ident(parts[0])}.PBIPGEN_SYNC_SCRATCH"
        fqn = f"{scratch_schema}.{_quote_ident(parts[-1])}"
        self._rows(
            "CALL SYSTEM$CREATE_SEMANTIC_VIEW_FROM_YAML(?, ?, FALSE)", [scratch_schema, yaml_text]
        )
        try:
            yield fqn
        finally:
            try:
                self._rows(f"DROP SEMANTIC VIEW IF EXISTS {fqn}")
            except Exception:  # noqa: S110 - cleanup is best effort
                pass

    def usage(self, job: Job) -> Usage:
        """Reports bound to the model and Cortex agents using the view.

        Coarse by design: a report is matched to the model by its `definition.pbir` text, a report
        whose definition cannot be read is skipped and noted, and an agent is a whole-view
        dependency. A failed lookup is reported as `unknown`, which holds every destructive change.
        """
        reports: list[ReportUse] = []
        agents: list[str] = []
        notes: list[str] = []
        try:
            listed = list(self.fabric.reports(job.workspace_id))
        except Exception as exc:  # unknown, so conservative
            return Usage(unknown=f"report lookup failed: {type(exc).__name__}: {str(exc)[:200]}")
        for item in listed:
            rid, name = str(item.get("id", "")), str(item.get("displayName", ""))
            try:
                parts = {
                    path: data.decode("utf-8", "replace")
                    for path, data in self.fabric.report_definition(job.workspace_id, rid).items()
                }
            except Exception as exc:  # one unreadable report must not hide every other dependent
                notes.append(
                    f"report {name or rid} skipped: {type(exc).__name__}: {str(exc)[:120]}"
                )
                continue
            pbir = "".join(t for p, t in parts.items() if p.endswith("definition.pbir"))
            if job.model_id.casefold() in pbir.casefold():
                reports.append(ReportUse(name, report_fields(parts)))
        try:
            for row in self._rows("SHOW AGENTS IN ACCOUNT"):
                fqn = ".".join(f'"{c}"' for c in (row[2], row[3], row[1]))
                try:  # SHOW omits the spec; an agent that cannot be described is not counted
                    described = self._rows(f"DESCRIBE AGENT {fqn}")
                except Exception:  # noqa: S112 - an undescribable agent is skipped
                    continue
                spec = " ".join(str(c) for r in described for c in r)
                if agent_uses_view(spec, job.view_fqn):
                    agents.append(str(row[1]))
        except Exception as exc:
            return Usage(
                tuple(reports), tuple(agents), f"agent lookup failed: {type(exc).__name__}", notes
            )
        return Usage(tuple(reports), tuple(agents), "", notes)

    # -- snapshots, approvals, review, audit --------------------------------

    def load_base(self, job_id: str) -> Fields | None:
        rows = self._rows(
            f"SELECT TO_JSON(FIELDS) FROM {self._t('SNAPSHOTS')} "
            "WHERE JOB_ID = ? AND SIDE = 'BASE' ORDER BY VERSION DESC LIMIT 1",
            [job_id],
        )
        return from_canonical(rows[0][0]) if rows else None

    def save_snapshot(self, job_id: str, side: str, content_hash: str, fields: Fields) -> int:
        latest = self._rows(
            f"SELECT VERSION, CONTENT_HASH FROM {self._t('SNAPSHOTS')} "
            "WHERE JOB_ID = ? AND SIDE = ? ORDER BY VERSION DESC LIMIT 1",
            [job_id, side],
        )
        if latest and latest[0][1] == content_hash:
            return int(latest[0][0])
        version = int(latest[0][0]) + 1 if latest else 1
        self._exec(
            f"INSERT INTO {self._t('SNAPSHOTS')} (JOB_ID, SIDE, VERSION, CONTENT_HASH, FIELDS) "
            "SELECT ?, ?, ?, ?, PARSE_JSON(?)",
            [job_id, side, version, content_hash, canonical(fields)],
        )
        return version

    def approvals(self, job_id: str) -> dict[FieldKey, Approval]:
        rows = self._rows(
            "SELECT FIELD_KIND, FIELD_IDENTITY, FIELD_ATTR, BASE_HASH, NULLIF(TAKE, 'None'), "
            "NULLIF(NULLIF(PROPOSED, 'None'), ''), SV_VALUE, PBI_VALUE "
            f"FROM {self._t('REVIEW')} WHERE JOB_ID = ? AND STATE = 'APPROVED' "
            "AND NOT (KIND = 'CONFLICT' AND NULLIF(TAKE, 'None') IS NULL)",
            [job_id],
        )
        return {
            FieldKey(r[0], r[1], r[2]): Approval(
                r[3], r[4], r[5] if r[5] is not None else (r[6] if r[4] == "sv" else r[7])
            )
            for r in rows
        }

    def mark_applied(self, job_id: str, keys: Sequence[FieldKey]) -> None:
        for k in keys:
            self._exec(
                f"UPDATE {self._t('REVIEW')} SET STATE = 'APPLIED' WHERE JOB_ID = ? "
                "AND STATE = 'APPROVED' AND FIELD_KIND = ? AND FIELD_IDENTITY = ? "
                "AND FIELD_ATTR = ?",
                [job_id, k.kind, k.identity, k.attr],
            )

    def upsert_review(self, job_id: str, run_id: str, plan: EnginePlan) -> None:
        self._exec(
            f"UPDATE {self._t('REVIEW')} SET STATE = 'SUPERSEDED' "
            "WHERE JOB_ID = ? AND STATE = 'OPEN'",
            [job_id],
        )
        proposed = {p.key: p for p in plan.proposals}
        for item in plan.plan.review:
            self._insert_review(job_id, run_id, item.kind, item, proposed.get(item.key))
        for item in plan.plan.held:
            self._insert_review(job_id, run_id, item.kind, item, proposed.get(item.key))

    def _insert_review(
        self, job_id: str, run_id: str, kind: str, item: Any, proposal: Any = None
    ) -> None:
        k = item.key
        reason, sql = item.detail, None
        base, sv, pbi = (getattr(item, a, None) for a in ("base", "sv", "pbi"))
        take = "sv" if sv != base and pbi == base else "pbi" if pbi != base and sv == base else None
        if isinstance(proposal, Proposal):
            tag = " (round-trip exact)" if proposal.round_trip_exact else ""
            reason = f"{proposal.proposed_by}{tag}: {proposal.reason}"
            sql = proposal.sql
        elif isinstance(proposal, Untranslatable):
            reason = proposal.reason
        self._exec(
            f"INSERT INTO {self._t('REVIEW')} (JOB_ID, RUN_ID, KIND, FIELD_KIND, FIELD_IDENTITY, "
            "FIELD_ATTR, BASE_VALUE, SV_VALUE, PBI_VALUE, BASE_HASH, STATE, REASON, "
            "PROPOSED, TAKE) "
            "SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, NULLIF(?, 'None'), NULLIF(?, 'None')",
            [
                job_id,
                run_id,
                kind,
                k.kind,
                k.identity,
                k.attr,
                getattr(item, "base", None),
                getattr(item, "sv", None),
                getattr(item, "pbi", None),
                getattr(item, "state", ""),
                reason,
                sql,
                take,
            ],
        )

    def record_run(
        self, job_id: str, run_id: str, mode: str, status: str, summary: Mapping[str, object]
    ) -> None:
        """A RUNS row, plus the job's LAST_RUN_* columns so listing jobs never scans RUNS."""
        self._exec(
            f"INSERT INTO {self._t('RUNS')} (RUN_ID, JOB_ID, MODE, STATUS, PLAN) "
            "SELECT ?, ?, ?, ?, PARSE_JSON(?)",
            [run_id, job_id, mode, status, json.dumps(summary, default=str)],
        )
        self._exec(
            f"UPDATE {self._t('JOBS')} SET LAST_RUN_ID = ?, LAST_RUN_MODE = ?, "
            "LAST_RUN_STATUS = ?, LAST_RUN_AT = CURRENT_TIMESTAMP() WHERE JOB_ID = ?",
            [run_id, mode, status, job_id],
        )

    def audit(self, job_id: str, run_id: str, event: str, detail: Mapping[str, object]) -> None:
        self._exec(
            f"INSERT INTO {self._t('AUDIT')} (JOB_ID, RUN_ID, EVENT, DETAIL) "
            "SELECT ?, ?, ?, PARSE_JSON(?)",
            [job_id, run_id, event, json.dumps(detail, default=str)],
        )

    def notify(self, job_id: str, event: str, message: str) -> None:
        self._exec(
            f"INSERT INTO {self._t('AUDIT')} (JOB_ID, RUN_ID, EVENT, DETAIL) "
            "SELECT ?, NULL, 'NOTIFY', PARSE_JSON(?)",
            [job_id, json.dumps({"event": event, "message": message})],
        )
        text = f"[{event}] {job_id}: {message}"
        c = self.channels
        if c.webhook:
            self._send(
                job_id,
                "webhook",
                "CALL SYSTEM$SEND_SNOWFLAKE_NOTIFICATION("
                "SNOWFLAKE.NOTIFICATION.TEXT_PLAIN(?), SNOWFLAKE.NOTIFICATION.INTEGRATION(?))",
                [text, c.webhook],
            )
        if c.email_integration and c.email_to:
            self._send(
                job_id,
                "email",
                "CALL SYSTEM$SEND_EMAIL(?, ?, ?, ?)",
                [c.email_integration, c.email_to, f"pbipgen sync: {event} ({job_id})", text],
            )

    def _send(self, job_id: str, channel: str, sql: str, params: list[Any]) -> None:
        try:
            self._rows(sql, params)
        except Exception as exc:  # best effort: a broken channel must not fail the sync
            self.audit(job_id, "", "NOTIFY_FAILED", {"channel": channel, "error": str(exc)})
