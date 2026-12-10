// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
"use client";

import { useMemo, useState, type KeyboardEvent } from "react";
import Combobox from "./Combobox";
import InfoTip, { TipLabel } from "./InfoTip";
import { HOUR_STEPS, MIN_INTERVAL_MINUTES, describeCron, fromCron, nextRuns, toCron, type Preset, type Schedule } from "@/lib/schedule";

type Kind = "m15" | "m30" | "hourly" | "daily" | "weekdays" | "weekly" | "cron";

const KINDS: [Kind, string][] = [
  ["m15", "15 min"], ["m30", "30 min"], ["hourly", "Hourly"], ["daily", "Daily"], ["weekdays", "Weekdays"], ["weekly", "Weekly"], ["cron", "Advanced"],
];
/** Monday first, as people read a week; values are cron day numbers. */
const WEEK: [number, string][] = [[1, "Mon"], [2, "Tue"], [3, "Wed"], [4, "Thu"], [5, "Fri"], [6, "Sat"], [0, "Sun"]];

const pad = (n: number) => String(n).padStart(2, "0");

function kindOf(spec: Preset): Kind {
  if (spec.kind === "minutes") return spec.every === 15 ? "m15" : "m30";
  return spec.kind;
}

function zones(): string[] {
  try {
    const list = (Intl as unknown as { supportedValuesOf(k: string): string[] }).supportedValuesOf("timeZone");
    // Some engines list only regional zones; UTC is the commonest choice for a schedule.
    return list.includes("UTC") ? list : ["UTC", ...list];
  } catch {
    return ["UTC"];
  }
}

function formatRun(d: Date, tz: string): string {
  try {
    return new Intl.DateTimeFormat(undefined, { timeZone: tz, weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }).format(d);
  } catch {
    return d.toISOString();
  }
}

interface Props {
  id: string;
  value: string;
  onChange: (schedule: string) => void;
  /** Seeds the minute for presets that need one, so jobs don't all start on :00. */
  defaultMinute: number;
  error?: string;
}

/** Presets for the common cases, an Advanced cron for the rest, a time zone, and a preview of the next runs. */
export default function SchedulePicker({ id, value, onChange, defaultMinute, error }: Props) {
  const [schedule, setSchedule] = useState<Schedule>(() => fromCron(value));
  const allZones = useMemo(() => {
    const list = zones();
    return (list.includes(schedule.tz) ? list : [schedule.tz, ...list]).map((z) => ({ value: z, label: z }));
  }, [schedule.tz]);

  const { spec, tz } = schedule;
  const kind = kindOf(spec);
  const minute = "minute" in spec ? spec.minute : defaultMinute;
  const hour = "hour" in spec ? spec.hour : 6;

  const update = (next: Schedule) => {
    setSchedule(next);
    onChange(toCron(next));
  };
  const setSpec = (s: Preset) => update({ spec: s, tz });

  const pick = (k: Kind) => {
    if (k === kind) return;
    if (k === "m15" || k === "m30") setSpec({ kind: "minutes", every: k === "m15" ? 15 : 30 });
    else if (k === "hourly") setSpec({ kind: "hourly", minute, everyHours: 1 });
    else if (k === "daily" || k === "weekdays") setSpec({ kind: k, hour, minute });
    else if (k === "weekly") setSpec({ kind: "weekly", days: [1], hour, minute });
    else setSpec({ kind: "cron", expr: toCron(schedule) });
  };

  const onRadioKey = (e: KeyboardEvent<HTMLDivElement>) => {
    const step = e.key === "ArrowRight" || e.key === "ArrowDown" ? 1 : e.key === "ArrowLeft" || e.key === "ArrowUp" ? -1 : 0;
    if (!step) return;
    e.preventDefault();
    const i = (KINDS.findIndex(([k]) => k === kind) + step + KINDS.length) % KINDS.length;
    pick(KINDS[i]![0]);
    e.currentTarget.querySelectorAll<HTMLButtonElement>("[role=radio]")[i]?.focus();
  };

  const setTime = (text: string) => {
    const m = /^(\d{1,2}):(\d{2})/.exec(text);
    if (!m || (spec.kind !== "daily" && spec.kind !== "weekdays" && spec.kind !== "weekly")) return;
    setSpec({ ...spec, hour: Math.min(23, Number(m[1])), minute: Math.min(59, Number(m[2])) });
  };

  const cron = toCron(schedule);
  const runs = error ? [] : nextRuns(cron, 3);
  const runZone = fromCron(cron).tz;

  return (
    <div className="schedule-picker">
      <InfoTip tip="sync.schedule.frequency">
        <div className="segmented" role="radiogroup" aria-label="How often" onKeyDown={onRadioKey}>
          {KINDS.map(([k, label]) => (
            <button key={k} type="button" role="radio" aria-checked={k === kind} tabIndex={k === kind ? 0 : -1} onClick={() => pick(k)}>
              {label}
            </button>
          ))}
        </div>
      </InfoTip>

      <div className="schedule-controls">
        {spec.kind === "hourly" && (
          <>
            <div className="field">
              <TipLabel htmlFor={id + "-every"} tip="sync.schedule.every">Every</TipLabel>
              <select id={id + "-every"} value={spec.everyHours} onChange={(e) => setSpec({ ...spec, everyHours: Number(e.target.value) })}>
                {HOUR_STEPS.map((h) => <option key={h} value={h}>{h === 1 ? "hour" : h + " hours"}</option>)}
              </select>
            </div>
            <div className="field">
              <TipLabel htmlFor={id + "-minute"} tip="sync.schedule.minute">At minute</TipLabel>
              <input
                id={id + "-minute"} type="number" min={0} max={59} value={spec.minute}
                onChange={(e) => setSpec({ ...spec, minute: Math.max(0, Math.min(59, Math.trunc(Number(e.target.value) || 0))) })}
              />
            </div>
          </>
        )}
        {(spec.kind === "daily" || spec.kind === "weekdays" || spec.kind === "weekly") && (
          <div className="field">
            <TipLabel htmlFor={id + "-time"} tip="sync.schedule.time">At</TipLabel>
            <input id={id + "-time"} type="time" required value={pad(spec.hour) + ":" + pad(spec.minute)} onChange={(e) => setTime(e.target.value)} />
          </div>
        )}
        {spec.kind === "weekly" && (
          <div className="field">
            <InfoTip tip="sync.schedule.days"><span className="field-label" id={id + "-days"}>On</span></InfoTip>
            <div className="day-chips" role="group" aria-labelledby={id + "-days"}>
              {WEEK.map(([d, name]) => {
                const on = spec.days.includes(d);
                return (
                  <button
                    key={d} type="button" aria-pressed={on}
                    disabled={on && spec.days.length === 1}
                    onClick={() => setSpec({ ...spec, days: on ? spec.days.filter((x) => x !== d) : [...spec.days, d] })}
                  >{name}</button>
                );
              })}
            </div>
          </div>
        )}
        {spec.kind === "cron" ? (
          <div className="field grow">
            <TipLabel htmlFor={id + "-cron"} tip="sync.schedule.cron">Task schedule</TipLabel>
            <input
              id={id + "-cron"} className="mono" value={spec.expr} aria-invalid={!!error || undefined}
              aria-describedby={id + "-cron-help"} onChange={(e) => setSpec({ kind: "cron", expr: e.target.value })}
            />
            <span className="help" id={id + "-cron-help"}>
              <code>USING CRON minute hour day-of-month month day-of-week time-zone</code>. At least {MIN_INTERVAL_MINUTES} minutes apart.
            </span>
          </div>
        ) : (
          <div className="field grow">
            <TipLabel htmlFor={id + "-tz"} tip="sync.schedule.tz">Time zone</TipLabel>
            <Combobox id={id + "-tz"} options={allZones} value={tz} onChange={(z) => update({ spec, tz: z })} placeholder="Search time zones" />
          </div>
        )}
      </div>

      <div className="schedule-summary" aria-live="polite">
        {error ? <p className="error" role="alert">{error}</p> : (
          <>
            <strong>{describeCron(cron)}</strong>
            {spec.kind !== "cron" && <code className="schedule-raw">{cron}</code>}
            {runs.length > 0 && (
              <InfoTip tip="sync.schedule.next"><span className="next-runs">Next: {runs.map((d) => formatRun(d, runZone)).join(" · ")}</span></InfoTip>
            )}
          </>
        )}
      </div>
    </div>
  );
}
