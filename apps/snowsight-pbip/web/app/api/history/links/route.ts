// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { handleHistoryLinks } from "@/lib/publishHandlers";
import { timed } from "@/lib/timing";

export const dynamic = "force-dynamic";
export const GET = timed((request: Request) => handleHistoryLinks(request));
