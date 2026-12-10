// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

export default function Spinner({ label = "Loading" }: { label?: string }) {
  return <span className="spinner" role="status" aria-label={label} />;
}

export function Pending({ children }: { children: string }) {
  return (
    <div className="pending-block">
      <Spinner label={children} />
      <span>{children}</span>
      <div className="skeleton lg" aria-hidden="true" style={{ flexBasis: "100%" }} />
    </div>
  );
}
