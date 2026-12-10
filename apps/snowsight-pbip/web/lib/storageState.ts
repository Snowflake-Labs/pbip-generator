// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import type { TableMode } from "./overlay";

export interface StorageChoice {
  mode: string;
  overrides: Record<string, TableMode>;
  allowLimited: boolean;
}

export const DEFAULT_CHOICE: StorageChoice = { mode: "directQuery", overrides: {}, allowLimited: false };

const key = (fqn: string) => "pbip:storage:" + fqn;

export function loadChoice(fqn: string): StorageChoice {
  try {
    const raw = window.sessionStorage.getItem(key(fqn));
    return raw ? { ...DEFAULT_CHOICE, ...(JSON.parse(raw) as Partial<StorageChoice>) } : DEFAULT_CHOICE;
  } catch {
    return DEFAULT_CHOICE;
  }
}

export function saveChoice(fqn: string, choice: StorageChoice): void {
  try {
    window.sessionStorage.setItem(key(fqn), JSON.stringify(choice));
  } catch {
    /* storage unavailable: the choice just is not carried to the publish page */
  }
}

/** The `overrides` request field, or undefined when nothing is overridden. */
export function overridesBody(choice: StorageChoice): { tables: Record<string, TableMode>; allowLimitedRelationships: boolean } | undefined {
  if (Object.keys(choice.overrides).length === 0 && !choice.allowLimited) return undefined;
  return { tables: choice.overrides, allowLimitedRelationships: choice.allowLimited };
}
