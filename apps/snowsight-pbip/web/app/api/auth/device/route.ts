// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { handleDeviceStart } from "../../../../lib/auth";

export const POST = (request: Request) => handleDeviceStart(request);
