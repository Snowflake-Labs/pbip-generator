// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { AppError } from "./errors";
import { isIdentifier } from "./validate";

export interface AppConfig {
  /** Where install.sql put the procedures, e.g. PBIPGEN.EXPORTS. */
  schema: string;
  callerTokenHeader: string;
}

export function loadConfig(env: Record<string, string | undefined> = process.env): AppConfig {
  const database = env.PBIPGEN_DATABASE ?? "PBIPGEN";
  const schema = env.PBIPGEN_SCHEMA ?? "EXPORTS";
  if (!isIdentifier(database) || !isIdentifier(schema)) {
    throw new AppError(500, "CONFIG", "PBIPGEN_DATABASE and PBIPGEN_SCHEMA must be Snowflake identifiers (check app.yml).");
  }
  return {
    schema: database + "." + schema,
    callerTokenHeader: (env.PBIPGEN_CALLER_TOKEN_HEADER ?? "sf-context-current-user-token").toLowerCase(),
  };
}
