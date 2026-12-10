// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { handleSyncJob } from "@/lib/syncHandlers";
import { timed } from "@/lib/timing";

export const dynamic = "force-dynamic";
export const GET = timed((request: Request) => handleSyncJob(request));
