// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { redactor } from "./redact";

export class AppError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message);
  }
}

export function toResponse(error: unknown): Response {
  if (error instanceof AppError) {
    return Response.json({ error: { code: error.code, message: error.message } }, { status: error.status });
  }
  // The client gets a generic message (the detail may hold a token or a query); the redacted cause goes to the
  // service log so `snow app events` shows what actually failed.
  console.error("INTERNAL " + redactor.redact(error instanceof Error ? (error.stack ?? error.message) : String(error)));
  return Response.json({ error: { code: "INTERNAL", message: "Unexpected server error." } }, { status: 500 });
}
