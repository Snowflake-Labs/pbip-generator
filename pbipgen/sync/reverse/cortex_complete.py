# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Opt-in preview: ask Snowflake Cortex (`AI_COMPLETE`) to propose the SQL for an edited measure.

This module is pure. It builds a deterministic prompt, parses and validates the answer, and
tags a proposal "round-trip exact" when forward-translating the proposed SQL reproduces the Power
BI DAX. The model call itself is injected (`Complete`), so the sync run owns the I/O. A proposal
is never applied on its own: it still passes `verify_only`, the numeric equivalence gate and an
approver. Any failure falls back to the review-only behaviour, with diagnostic PBIGEN153.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from importlib import resources
from typing import Any

import yaml

from pbipgen.diagnostics import Code
from pbipgen.sync.fields import FieldKey
from pbipgen.sync.reverse.base import Proposal, ReverseContext, Untranslatable, register
from pbipgen.sync.reverse.review_only import HANDOFF

NAME = "cortex_complete"
DEFAULT_MODEL = "claude-sonnet-5-5"
KINDS = ("metric", "derived_metric", "power_bi_only")
FEW_SHOT = 6

RESPONSE_FORMAT: dict[str, Any] = {
    "type": "json",
    "schema": {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": list(KINDS)},
            "sql": {"type": "string"},
            "reason": {"type": "string"},
        },
        "required": ["kind", "sql", "reason"],
        "additionalProperties": False,
    },
}

RULES = (
    "You convert a Power BI DAX measure into one Snowflake semantic view metric expression.",
    "A metric is an aggregate over columns of one table, written TABLE.COLUMN.",
    "A derived metric has no table and combines other metrics by name.",
    "Use only the tables, columns and metrics listed below; never invent a name.",
    "If the DAX needs Power BI behaviour SQL cannot express, answer kind power_bi_only.",
    "Answer with JSON only: kind, sql and reason (sql is empty for power_bi_only).",
)

# (model, prompt, response_format) -> the raw model answer
Complete = Callable[[str, str, Mapping[str, Any]], str]
# (key, sql) -> the DAX that forward translation gives, or None when it cannot say
RoundTrip = Callable[[FieldKey, str], str | None]


def examples_from_corpus(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """The few-shot pool: every positive corpus row, reduced to what a prompt needs."""
    return [
        {"id": str(r["id"]), "kind": str(r["kind"]), "sql": str(r["sql"]), "dax": str(r["dax"])}
        for r in sorted(rows, key=lambda r: str(r["id"]))
    ]


def load_examples() -> list[dict[str, str]]:
    text = resources.files("pbipgen.sync.reverse").joinpath("examples.json").read_text("utf-8")
    return list(json.loads(text))


def _tokens(dax: str) -> set[str]:
    out, word = set(), ""
    for ch in dax.upper() + " ":
        if ch.isalnum() or ch == "_":
            word += ch
        else:
            if word and ch == "(":
                out.add(word)
            word = ""
    return out


def pick_examples(dax: str, pool: Sequence[Mapping[str, str]]) -> list[Mapping[str, str]]:
    """The pool rows sharing the most DAX functions with `dax`; ties break on id."""
    wanted = _tokens(dax)
    ranked = sorted(pool, key=lambda e: (-len(wanted & _tokens(e["dax"])), e["id"]))
    return ranked[:FEW_SHOT]


def metric_name(key: FieldKey) -> str:
    return key.identity.rsplit("/", 1)[-1]


def base_sql(view_yaml: str, name: str) -> str:
    """The metric's SQL expression in the view's YAML, matched case-insensitively by name."""
    try:
        doc = yaml.safe_load(view_yaml) or {}
    except yaml.YAMLError:
        return ""
    pools = [doc.get("metrics") or []]
    pools += [t.get("metrics") or [] for t in doc.get("tables") or [] if isinstance(t, dict)]
    for pool in pools:
        for m in pool:
            if isinstance(m, dict) and str(m.get("name", "")).casefold() == name.casefold():
                return str(m.get("expr") or m.get("expression") or "")
    return ""


def schema_summary(view_yaml: str) -> str:
    try:
        doc = yaml.safe_load(view_yaml) or {}
    except yaml.YAMLError:
        return ""
    lines: list[str] = []
    for t in doc.get("tables") or []:
        if not isinstance(t, dict):
            continue
        cols = [
            str(c.get("name"))
            for k in ("dimensions", "time_dimensions", "facts")
            for c in t.get(k) or []
            if isinstance(c, dict)
        ]
        lines.append(f"table {t.get('name')}: columns {', '.join(sorted(cols))}")
        lines += [
            f"  metric {m.get('name')}" for m in t.get("metrics") or [] if isinstance(m, dict)
        ]
    lines += [f"metric {m.get('name')}" for m in doc.get("metrics") or [] if isinstance(m, dict)]
    return "\n".join(lines)


def build_prompt(
    key: FieldKey,
    new_dax: str,
    context: ReverseContext,
    pool: Sequence[Mapping[str, str]],
) -> str:
    name = metric_name(key)
    shots = "\n".join(
        f"DAX: {e['dax']}\nANSWER: "
        + json.dumps(
            {
                "kind": "derived_metric" if e["kind"] == "derived" else "metric",
                "sql": e["sql"],
                "reason": "",
            },
            sort_keys=True,
        )
        for e in pick_examples(new_dax, pool)
    )
    return "\n".join(
        [
            *RULES,
            "",
            "View:",
            schema_summary(context.view_yaml),
            "",
            "Examples:",
            shots,
            "",
            f"Measure: {name}",
            f"Previous DAX: {context.base.get(key, '')}",
            f"Previous SQL: {base_sql(context.view_yaml, name)}",
            f"New DAX: {new_dax}",
            "ANSWER:",
        ]
    )


def prompt_hash(prompt: str) -> str:
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16]


class BadAnswer(ValueError):
    pass


def parse_answer(raw: str) -> tuple[str, str, str]:
    """(kind, sql, reason) from a model answer, or `BadAnswer` when it breaks the schema."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise BadAnswer("the answer is not JSON") from exc
    if not isinstance(data, dict) or set(data) != {"kind", "sql", "reason"}:
        raise BadAnswer("the answer does not have exactly kind, sql and reason")
    kind, sql, reason = data["kind"], data["sql"], data["reason"]
    if kind not in KINDS or not isinstance(sql, str) or not isinstance(reason, str):
        raise BadAnswer("the answer has an invalid kind or field type")
    if kind != "power_bi_only" and not sql.strip():
        raise BadAnswer("the answer has no SQL")
    return kind, sql.strip(), reason


def _same_dax(a: str, b: str) -> bool:
    from pbipgen.translate.dax import mask_literals

    def norm(text: str) -> str:
        return "".join(mask_literals(text).split()).casefold()

    return norm(a) == norm(b)


class CortexComplete:
    name = NAME

    def __init__(
        self,
        complete: Complete | None = None,
        round_trip: RoundTrip | None = None,
        pool: Sequence[Mapping[str, str]] | None = None,
    ) -> None:
        self.complete = complete
        self.round_trip = round_trip
        self._pool = pool

    def translate(
        self, keys: Sequence[FieldKey], context: ReverseContext
    ) -> list[Proposal | Untranslatable]:
        pool = self._pool if self._pool is not None else load_examples()
        model = context.model or DEFAULT_MODEL
        out: list[Proposal | Untranslatable] = []
        for index, key in enumerate(keys):
            dax = context.pbi.get(key, "")
            if index >= context.limit:
                out.append(self._fallback(key, dax, "over this run's AI budget"))
            elif self.complete is None:
                out.append(self._fallback(key, dax, "no model is available to this run"))
            else:
                out.append(self._one(key, dax, model, context, pool, self.complete))
        return out

    def _one(
        self,
        key: FieldKey,
        dax: str,
        model: str,
        context: ReverseContext,
        pool: Sequence[Mapping[str, str]],
        complete: Complete,
    ) -> Proposal | Untranslatable:
        prompt = build_prompt(key, dax, context, pool)
        try:
            kind, sql, reason = parse_answer(complete(model, prompt, RESPONSE_FORMAT))
        except BadAnswer as exc:
            return self._fallback(key, dax, str(exc))
        except Exception as exc:  # an error or a timeout must not fail the run
            return self._fallback(key, dax, f"the model call failed ({type(exc).__name__})")
        if kind == "power_bi_only":
            return Untranslatable(
                key, dax, reason or "this needs Power BI behaviour SQL cannot express", True
            )
        exact = False
        if self.round_trip is not None:
            try:
                forward = self.round_trip(key, sql)
            except Exception:  # a failed check only loses the confidence tag
                forward = None
            exact = forward is not None and _same_dax(forward, dax)
        return Proposal(key, sql, f"{NAME}:{model}:{prompt_hash(prompt)}", exact, reason)

    @staticmethod
    def _fallback(key: FieldKey, dax: str, why: str) -> Untranslatable:
        return Untranslatable(
            key,
            dax,
            f"{Code.SYNC_ADAPTER_FELL_BACK.value}: {why}; enter the equivalent SQL to approve.",
            handoff=HANDOFF,
        )


def bind(complete: Complete | None, round_trip: RoundTrip | None = None) -> None:
    """Register the translator with the run's model call; without one it only falls back."""
    register(NAME, lambda: CortexComplete(complete, round_trip))


register(NAME, CortexComplete)
