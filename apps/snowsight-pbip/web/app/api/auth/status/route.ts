// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { handleAuthStatus } from "../../../../lib/auth";

export const dynamic = "force-dynamic";
export const GET = (request: Request) => handleAuthStatus(request);
