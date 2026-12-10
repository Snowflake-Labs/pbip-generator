// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
"use client";

import Link, { useLinkStatus } from "next/link";
import Spinner from "@/components/Spinner";
import InfoTip from "@/components/InfoTip";
import type { StepCtx } from "../types";

function LinkPending() {
  const { pending } = useLinkStatus();
  return pending ? <Spinner label="Opening publish wizard" /> : null;
}

export default function DeliverStep({ ctx }: { ctx: StepCtx }) {
  return (
    <section aria-label="Deliver">
      <div className="choice-grid">
        <InfoTip tip="view.download">
        <button className="choice" disabled={ctx.exporting} aria-busy={ctx.exporting} onClick={ctx.doExport}>
          <img src="/brand/power-bi.png" alt="" width={44} height={44} />
          <span className="choice-title">Download PBIP</span>
          <span className="choice-desc">Get a zip of the Power BI project to open in Power BI Desktop. Nothing is sent to Fabric.</span>
          {ctx.exporting && <span className="status" role="status"><Spinner label="Preparing download" />Preparing download...</span>}
        </button>
        </InfoTip>
        <InfoTip tip="view.publish">
        <Link className="choice" href={"/publish?fqn=" + encodeURIComponent(ctx.fqn)} style={{ textDecoration: "none" }}>
          <img src="/brand/microsoft-fabric.png" alt="" width={44} height={44} />
          <span className="choice-title">Publish to Fabric<LinkPending /></span>
          <span className="choice-desc">Create or update the semantic model and report in a workspace you choose, then bind them together.</span>
        </Link>
        </InfoTip>
      </div>
    </section>
  );
}
