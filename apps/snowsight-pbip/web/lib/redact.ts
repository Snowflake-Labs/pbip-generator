// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

/** Port of pbipgen.publish.fabric.Redactor: secrets of 8+ characters become ***, longest first. */
export class Redactor {
  private readonly secrets = new Set<string>();

  constructor(secrets: Iterable<string | undefined> = []) {
    for (const s of secrets) this.add(s);
  }

  add(secret: string | undefined | null): void {
    if (secret && secret.length >= 8) this.secrets.add(secret);
  }

  redact(text: string): string {
    let out = text;
    for (const s of [...this.secrets].sort((a, b) => b.length - a.length)) out = out.split(s).join("***");
    return out;
  }
}

/** Process-wide redactor; every token or secret the server handles is registered here. */
export const redactor = new Redactor();
