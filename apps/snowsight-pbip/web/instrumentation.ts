// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

export async function register(): Promise<void> {
  if (process.env.NEXT_RUNTIME !== "nodejs") return;
  if (process.env.PBIPGEN_E2E === "1") {
    const { installFakes } = await import("./e2e/fakes");
    installFakes();
    return;
  }
  const { startupSummary } = await import("./lib/health");
  console.log("pbip-studio " + startupSummary());
}
