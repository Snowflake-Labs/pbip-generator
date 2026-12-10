// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
import Link from "next/link";
import { ChooseViewButton, RecentPublishes, RecentViews, SyncSummary } from "@/components/HomeIslands";

const HOW = [
  { icon: "/brand/view.png", title: "Pick a view", text: "Search the tree and open any semantic view you can read." },
  { icon: "/brand/icons/models.png", title: "Tune storage", text: "Preview the model, then choose Import, DirectQuery or Dual per table." },
  { icon: "/brand/icons/launch.png", title: "Export or publish", text: "Download a PBIP project, or publish straight to a Fabric workspace." },
];

export default function Home() {
  return (
    <>
      <section className="hero" aria-labelledby="hero-title">
        <div className="hero-inner">
          <div>
            <h1 id="hero-title">Turn Snowflake semantic views into Power BI projects</h1>
            <p className="lede">Preview the generated model, set storage modes, then export a PBIP folder or publish it to Microsoft Fabric.</p>
            <div className="cta">
              <ChooseViewButton />
              <Link className="btn outline" href="/history">Publish history</Link>
              <Link className="btn outline" href="/sync">Sync jobs</Link>
            </div>
          </div>
          <div className="cobrand" role="img" aria-label="Snowflake, Power BI and Microsoft Fabric">
            <span className="slot"><img src="/brand/logo-sno-blue-example.svg" alt="" /></span>
            <span className="arrow" aria-hidden="true">&rarr;</span>
            <span className="slot"><img src="/brand/power-bi.png" alt="" /></span>
            <span className="slot"><img src="/brand/microsoft-fabric.png" alt="" /></span>
          </div>
        </div>
      </section>
      <div className="page">
        <ol className="how" aria-label="How it works" style={{ listStyle: "none", padding: 0 }}>
          {HOW.map((h, i) => (
            <li key={h.title} className="card">
              <img src={h.icon} alt="" />
              <span className="num">Step {i + 1}</span>
              <h3>{h.title}</h3>
              <p>{h.text}</p>
            </li>
          ))}
        </ol>
        <section className="card" aria-labelledby="sj" style={{ marginTop: "var(--s-7)" }}>
          <div className="row" style={{ justifyContent: "space-between" }}><h2 id="sj">Sync jobs</h2><Link href="/sync">Manage sync</Link></div>
          <SyncSummary />
        </section>
        <div className="grid-2" style={{ marginTop: "var(--s-5)" }}>
          <section className="card" aria-labelledby="rv"><h2 id="rv">Recent views</h2><RecentViews /></section>
          <section className="card" aria-labelledby="rp">
            <div className="row" style={{ justifyContent: "space-between" }}><h2 id="rp">Recent publishes</h2><Link href="/history">View all</Link></div>
            <RecentPublishes />
          </section>
        </div>
      </div>
    </>
  );
}
