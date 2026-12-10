// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

/** The shortest gap the backend allows between runs; mirrors MIN_INTERVAL_MINUTES in pbipgen/sync/policy.py. */
export const MIN_INTERVAL_MINUTES = 15;
export const HOUR_STEPS = [1, 2, 3, 4, 6, 12] as const;
export const DAY_NAMES = ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"] as const;

export type Preset =
  | { kind: "minutes"; every: 15 | 30 }
  | { kind: "hourly"; minute: number; everyHours: number }
  | { kind: "daily" | "weekdays"; hour: number; minute: number }
  | { kind: "weekly"; days: number[]; hour: number; minute: number }
  | { kind: "cron"; expr: string };

export interface Schedule {
  spec: Preset;
  tz: string;
}

const pad = (n: number) => String(n).padStart(2, "0");

/** The browser's IANA time zone, or UTC when it cannot be read. */
export function browserZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

/** A minute past the hour, 1-59, derived from `seed` so jobs don't all fire on :00. */
export function staggerMinute(seed: string): number {
  let h = 0;
  for (const c of seed) h = (h * 31 + c.charCodeAt(0)) >>> 0;
  return (h % 59) + 1;
}

/** The Snowflake task schedule for a preset; an advanced cron is passed through as typed. */
export function toCron({ spec, tz }: Schedule): string {
  const at = (fields: string) => "USING CRON " + fields + " " + (tz || "UTC");
  switch (spec.kind) {
    case "minutes": return at("*/" + spec.every + " * * * *");
    case "hourly": return at(spec.minute + " " + (spec.everyHours > 1 ? "*/" + spec.everyHours : "*") + " * * *");
    case "daily": return at(spec.minute + " " + spec.hour + " * * *");
    case "weekdays": return at(spec.minute + " " + spec.hour + " * * MON-FRI");
    case "weekly": return at(spec.minute + " " + spec.hour + " * * " + [...spec.days].sort((a, b) => a - b).map((d) => DAY_NAMES[d]).join(","));
    case "cron": return spec.expr.trim();
  }
}

const isNum = (s: string | undefined): s is string => !!s && /^\d+$/.test(s);

function dayList(dow: string): number[] | null {
  const out: number[] = [];
  for (const part of dow.split(",")) {
    const name = DAY_NAMES.indexOf(part.toUpperCase() as (typeof DAY_NAMES)[number]);
    const n = name >= 0 ? name : isNum(part) ? Number(part) % 7 : -1;
    if (n < 0 || n > 6) return null;
    out.push(n);
  }
  return [...new Set(out)].sort((a, b) => a - b);
}

/** A schedule read back into the preset that produces it, or `{kind:"cron"}` when no preset fits. */
export function fromCron(schedule: string, fallbackTz = "UTC"): Schedule {
  const raw = schedule.trim();
  const p = raw.split(/\s+/);
  const asCron: Schedule = { spec: { kind: "cron", expr: raw }, tz: fallbackTz };
  if (p.length < 7 || p.length > 8 || p[0]!.toUpperCase() !== "USING" || p[1]!.toUpperCase() !== "CRON") return asCron;
  const [min, hour, dom, mon, dow] = p.slice(2, 7) as [string, string, string, string, string];
  const tz = p[7] ?? "UTC";
  if (dom !== "*" || mon !== "*") return { ...asCron, tz };
  const minutes = /^(?:\*|0)\/(15|30)$/.exec(min);
  if (minutes && hour === "*" && dow === "*") return { spec: { kind: "minutes", every: Number(minutes[1]) as 15 | 30 }, tz };
  if (!isNum(min) || Number(min) > 59) return { ...asCron, tz };
  const minute = Number(min);
  const step = /^(?:\*|0)\/(\d+)$/.exec(hour);
  if ((hour === "*" || step) && dow === "*") {
    const everyHours = step ? Number(step[1]) : 1;
    if ((HOUR_STEPS as readonly number[]).includes(everyHours)) return { spec: { kind: "hourly", minute, everyHours }, tz };
  }
  if (!isNum(hour) || Number(hour) > 23) return { ...asCron, tz };
  const h = Number(hour);
  if (dow === "*") return { spec: { kind: "daily", hour: h, minute }, tz };
  if (/^(1-5|MON-FRI)$/i.test(dow)) return { spec: { kind: "weekdays", hour: h, minute }, tz };
  const days = dayList(dow);
  if (days?.length) return { spec: { kind: "weekly", days, hour: h, minute }, tz };
  return { ...asCron, tz };
}

/** A schedule in plain words; the raw text when it is not one of the presets. */
export function describeCron(schedule: string): string {
  const { spec, tz } = fromCron(schedule);
  const zone = " (" + tz + ")";
  switch (spec.kind) {
    case "minutes": return "Every " + spec.every + " minutes" + zone;
    case "hourly": return (spec.everyHours > 1 ? "Every " + spec.everyHours + " hours at :" : "Hourly at :") + pad(spec.minute) + zone;
    case "daily": return "Daily at " + pad(spec.hour) + ":" + pad(spec.minute) + zone;
    case "weekdays": return "Weekdays at " + pad(spec.hour) + ":" + pad(spec.minute) + zone;
    case "weekly": {
      const names = spec.days.map((d) => DAY_NAMES[d]!.charAt(0) + DAY_NAMES[d]!.slice(1).toLowerCase());
      return names.join(", ") + " at " + pad(spec.hour) + ":" + pad(spec.minute) + zone;
    }
    case "cron": return schedule.trim();
  }
}

/** The values a cron field fires on within lo..hi, or null if it can't be read. Mirrors `_minute_values`. */
function fieldValues(text: string, lo0: number, hi0: number, names?: readonly string[]): number[] | null {
  const out = new Set<number>();
  const num = (s: string): number | null => {
    if (/^\d+$/.test(s)) return Number(s);
    const i = names ? names.indexOf(s.toUpperCase()) : -1;
    return i >= 0 ? i : null;
  };
  for (let part of text.split(",")) {
    let step = 1;
    if (part.includes("/")) {
      const [base, s] = [part.slice(0, part.indexOf("/")), part.slice(part.indexOf("/") + 1)];
      if (!/^\d+$/.test(s) || Number(s) === 0) return null;
      step = Number(s);
      part = base;
    }
    let lo: number;
    let hi: number;
    if (part === "*") {
      lo = lo0;
      hi = hi0;
    } else if (part.includes("-")) {
      const a = num(part.slice(0, part.indexOf("-")));
      const b = num(part.slice(part.indexOf("-") + 1));
      if (a === null || b === null) return null;
      lo = a;
      hi = b;
    } else {
      const a = num(part);
      if (a === null) return null;
      lo = a;
      hi = step > 1 ? hi0 : a;
    }
    if (!(lo0 <= lo && lo <= hi && hi <= hi0)) return null;
    for (let v = lo; v <= hi; v += step) out.add(v);
  }
  return [...out].sort((a, b) => a - b);
}

/** Why `schedule` is not allowed, or an empty list. A port of `schedule_problems`, with the same messages. */
export function cronProblems(schedule: string): string[] {
  const parts = schedule.split(/\s+/).filter(Boolean);
  if (parts.length < 7 || parts[0]!.toUpperCase() !== "USING" || parts[1]!.toUpperCase() !== "CRON") {
    return ["schedule must be 'USING CRON <minute> <hour> <dom> <month> <dow> [timezone]'"];
  }
  const minutes = fieldValues(parts[2]!, 0, 59);
  if (minutes === null) return ["cannot read the minute field '" + parts[2] + "'"];
  const gaps = minutes.slice(1).map((m, i) => m - minutes[i]!);
  if (minutes.length > 1) gaps.push(minutes[0]! + 60 - minutes[minutes.length - 1]!);
  if (gaps.length && Math.min(...gaps) < MIN_INTERVAL_MINUTES) return ["runs more often than every " + MIN_INTERVAL_MINUTES + " minutes"];
  return [];
}

// Building an Intl.DateTimeFormat is slow next to using one, so each is built once per zone. An unknown
// zone is remembered as null.
const formatters = new Map<string, Intl.DateTimeFormat | null>();

function formatter(key: string, make: () => Intl.DateTimeFormat): Intl.DateTimeFormat | null {
  if (!formatters.has(key)) {
    try {
      formatters.set(key, make());
    } catch {
      formatters.set(key, null);
    }
  }
  return formatters.get(key) ?? null;
}

/** `date` as a short local time in `tz` ("Mon 3 Jun, 09:00"), or its ISO form when the zone is unknown. */
export function formatRun(date: Date, tz: string): string {
  const fmt = formatter("show:" + tz, () => new Intl.DateTimeFormat(undefined, { timeZone: tz, weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }));
  return fmt ? fmt.format(date) : date.toISOString();
}

/** The wall-clock fields of `date` in the formatter's zone. */
function zoned(fmt: Intl.DateTimeFormat, date: Date): { minute: number; hour: number; day: number; month: number; weekday: number } {
  const parts = fmt.formatToParts(date);
  const v = (t: string) => parts.find((p) => p.type === t)?.value ?? "";
  return {
    minute: Number(v("minute")),
    hour: Number(v("hour")) % 24,
    day: Number(v("day")),
    month: Number(v("month")),
    weekday: ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].indexOf(v("weekday")),
  };
}

/** The next `n` times the schedule fires after `from`, or [] when it can't be worked out (bad cron or zone). */
export function nextRuns(schedule: string, n = 3, from = new Date()): Date[] {
  const p = schedule.trim().split(/\s+/);
  if (p.length < 7 || p[0]!.toUpperCase() !== "USING" || p[1]!.toUpperCase() !== "CRON") return [];
  const minutes = fieldValues(p[2]!, 0, 59);
  const hours = fieldValues(p[3]!, 0, 23);
  const doms = fieldValues(p[4]!, 1, 31);
  const months = fieldValues(p[5]!, 1, 12, ["", "JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]);
  const dowText = p[6]!.replace(/(^|[,-])7(?=$|[,-/])/g, "$10");
  const dows = fieldValues(dowText, 0, 6, DAY_NAMES);
  if (!minutes || !hours || !doms || !months || !dows) return [];
  const fmt = formatter("parts:" + (p[7] ?? "UTC"), () => new Intl.DateTimeFormat("en-US", {
    timeZone: p[7] ?? "UTC", hourCycle: "h23", weekday: "short", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric",
  }));
  if (!fmt) return [];
  const domAny = p[4] === "*";
  const dowAny = p[6] === "*";
  const out: Date[] = [];
  let t = Math.floor(from.getTime() / 60000) * 60000 + 60000;
  const end = t + 8 * 24 * 60 * 60000;
  while (out.length < n && t < end) {
    const z = zoned(fmt, new Date(t));
    const dayOk = domAny || dowAny ? doms.includes(z.day) && dows.includes(z.weekday) : doms.includes(z.day) || dows.includes(z.weekday);
    if (!months.includes(z.month) || !dayOk) {
      t += ((23 - z.hour) * 60 + (60 - z.minute)) * 60000;
    } else if (!hours.includes(z.hour)) {
      t += (60 - z.minute) * 60000;
    } else {
      if (minutes.includes(z.minute)) out.push(new Date(t));
      t += 60000;
    }
  }
  return out;
}
