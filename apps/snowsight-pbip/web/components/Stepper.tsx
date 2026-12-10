// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
import Link from "next/link";

export interface StepItem { id: string; label: string; href?: string }

interface Props {
  steps: StepItem[];
  current: number;
  label?: string;
  compact?: boolean;
  replace?: boolean;
}

export default function Stepper({ steps, current, label = "Progress", compact, replace }: Props) {
  return (
    <nav aria-label={label}>
      <ol className={"stepper" + (compact ? " compact" : "")}>
        {steps.map((s, i) => {
          const state = i < current ? "done" : i === current ? "current" : "todo";
          const dot = (
            <span className="step-dot" aria-hidden="true">
              {state === "done" ? <img src="/brand/icons/check.png" alt="" width={16} height={16} /> : i + 1}
            </span>
          );
          const cls = "step" + (state === "done" ? " is-done" : "");
          const content = <>{dot}<span className="step-label">{s.label}</span></>;
          return (
            <li key={s.id}>
              {s.href && state !== "current" ? (
                <Link className={cls} href={s.href} replace={replace} scroll={false}>{content}</Link>
              ) : (
                <span className={cls} aria-current={state === "current" ? "step" : undefined}>{content}</span>
              )}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
