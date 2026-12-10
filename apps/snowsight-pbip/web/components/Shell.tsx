// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
"use client";

import { usePathname, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useRef, useState, type ReactNode } from "react";
import Sidebar from "@/components/Sidebar";

function Frame({ children }: { children: ReactNode }) {
  const path = usePathname();
  const fqn = useSearchParams().get("fqn");
  const [drawer, setDrawer] = useState(false);
  const railBtn = useRef<HTMLButtonElement>(null);

  useEffect(() => setDrawer(false), [path, fqn]);
  useEffect(() => {
    if (!drawer) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setDrawer(false);
        railBtn.current?.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [drawer]);

  const open = drawer;
  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="rail">
          <button ref={railBtn} className="rail-btn" aria-expanded={open} onClick={() => setDrawer(true)}>
            <img src="/brand/icons/view.png" alt="" width={24} height={24} />
            <span>Change view</span>
          </button>
        </div>
        <div className="sidebar-full" data-drawer={open || undefined}>
          <div className="sidebar-head">
            <h2>Semantic views</h2>
            {open && <button className="ghost" onClick={() => { setDrawer(false); railBtn.current?.focus(); }}>Close</button>}
          </div>
          <Sidebar />
        </div>
      </aside>
      {open && <div className="drawer-scrim" onClick={() => setDrawer(false)} />}
      <main>{children}</main>
    </div>
  );
}

export default function Shell({ children }: { children: ReactNode }) {
  return (
    <Suspense fallback={<div className="shell"><aside className="sidebar" /><main>{children}</main></div>}>
      <Frame>{children}</Frame>
    </Suspense>
  );
}
