// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
import Link from "next/link";
import type { ReactNode } from "react";
import Spinner from "@/components/Spinner";

export interface FooterAction { label: string; onClick?: () => void; href?: string; disabled?: boolean; busy?: boolean }

function Action({ a, primary }: { a: FooterAction; primary?: boolean }) {
  const cls = primary ? "primary" : "";
  if (a.href && !a.disabled) {
    return <Link className={"btn " + cls} href={a.href} replace scroll={false}>{a.label}</Link>;
  }
  return (
    <button className={cls} disabled={a.disabled || a.busy} aria-busy={a.busy} onClick={a.onClick}>
      {a.busy && <Spinner label={a.label + " in progress"} />}
      {a.label}
    </button>
  );
}

export default function WizardFooter({ back, next, status }: { back?: FooterAction; next?: FooterAction; status?: ReactNode }) {
  return (
    <div className="wizard-footer">
      <div className="wizard-footer-inner">
        <div>{back ? <Action a={back} /> : null}</div>
        <div className="wizard-status" aria-live="polite">{status}</div>
        <div>{next ? <Action a={next} primary /> : null}</div>
      </div>
    </div>
  );
}
