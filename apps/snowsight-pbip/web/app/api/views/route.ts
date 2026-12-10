// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { handleViews } from "@/lib/handlers";
import { timed } from "@/lib/timing";

export const dynamic = "force-dynamic";
export const GET = timed(handleViews);
