// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

export const VIEW_STEPS = ["model", "storage", "review", "deliver"] as const;
export type ViewStep = (typeof VIEW_STEPS)[number];

export const STEP_LABEL: Record<ViewStep, string> = { model: "Model", storage: "Storage", review: "Review", deliver: "Deliver" };

export const viewHref = (fqn: string, step: ViewStep) => `/view?fqn=${encodeURIComponent(fqn)}&step=${step}`;

export function parseStep(v: string | null): ViewStep {
  return (VIEW_STEPS as readonly string[]).includes(v ?? "") ? (v as ViewStep) : "model";
}

/** Journey stepper: step 1 is the picker, then the four view steps. */
export function journeySteps(fqn: string) {
  return [
    { id: "choose", label: "Choose view", href: "/" },
    ...VIEW_STEPS.map((s) => ({ id: s, label: STEP_LABEL[s], href: viewHref(fqn, s), replace: true })),
  ];
}
