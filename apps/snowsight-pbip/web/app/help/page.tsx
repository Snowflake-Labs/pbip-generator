// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
import type { Metadata } from "next";
import PageHeader from "@/components/PageHeader";
import HelpView from "./HelpView";

export const metadata: Metadata = { title: "Help · PBIP Studio" };

export default function HelpPage() {
  return (
    <div className="page">
      <PageHeader
        title="Help"
        crumbs={[{ label: "Home", href: "/" }, { label: "Help" }]}
        subtitle="How PBIP Studio turns semantic views into Power BI models, how sync keeps them in step, and what to do when something goes wrong."
      />
      <HelpView />
    </div>
  );
}
