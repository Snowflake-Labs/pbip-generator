// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import type { Transport } from "./fabric/client";
import type { Fetcher } from "./fabric/tokens";
import type { SnowflakeClient } from "./snowflake";

export interface E2eHook {
  snowflake: SnowflakeClient;
  transport: Transport;
  /** Stands in for `fetch` where the app calls Microsoft directly, such as the health checks. */
  fetcher?: Fetcher;
}

/** Browser tests install recorded fakes here. It is inert unless PBIPGEN_E2E=1, which no deployment sets. */
export function e2eHook(): E2eHook | undefined {
  if (process.env.PBIPGEN_E2E !== "1") return undefined;
  return (globalThis as { __pbipgenE2e?: E2eHook }).__pbipgenE2e;
}

export function installE2eHook(hook: E2eHook): void {
  if (process.env.PBIPGEN_E2E !== "1") return;
  (globalThis as { __pbipgenE2e?: E2eHook }).__pbipgenE2e = hook;
}
