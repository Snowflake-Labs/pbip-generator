// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { handleDevicePoll } from "../../../../../lib/auth";

export const POST = (request: Request) => handleDevicePoll(request);
