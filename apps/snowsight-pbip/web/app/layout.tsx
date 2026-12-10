// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import Link from "next/link";
import type { ReactNode } from "react";
import NavLink from "@/components/NavLink";
import Shell from "@/components/Shell";
import "./globals.css";

export const metadata = {
  title: "PBIP Studio",
  description: "Export or publish a Snowflake semantic view as a Power BI project.",
  icons: {
    icon: [
      { url: "/favicon.ico" },
      { url: "/brand/favicon-32.png", sizes: "32x32", type: "image/png" },
      { url: "/brand/favicon-96.png", sizes: "96x96", type: "image/png" },
    ],
    apple: "/brand/apple-touch-icon.png",
  },
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>
        <header className="topbar">
          <Link href="/" className="brand" aria-label="PBIP Studio home">
            <img className="brand-logo" src="/brand/logo-white.svg" alt="Snowflake" height={26} />
            <span className="brand-divider" aria-hidden="true" />
            <span className="brand-name">PBIP Studio</span>
          </Link>
          <nav className="topnav" aria-label="Primary">
            <NavLink href="/">Home</NavLink>
            <NavLink href="/history">History</NavLink>
            <NavLink href="/sync">Sync</NavLink>
            <NavLink href="/diagnostics">Diagnostics</NavLink>
            <NavLink href="/help">Help</NavLink>
          </nav>
          <div className="partners" aria-label="Works with Power BI and Microsoft Fabric">
            <img src="/brand/power-bi.png" alt="Power BI" width={22} height={22} />
            <img src="/brand/microsoft-fabric.png" alt="Microsoft Fabric" width={22} height={22} />
          </div>
        </header>
        <Shell>{children}</Shell>
      </body>
    </html>
  );
}
