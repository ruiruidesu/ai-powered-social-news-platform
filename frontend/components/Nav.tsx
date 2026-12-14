"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { api, type Summary } from "@/lib/api";
import { clock } from "@/lib/format";
import { usePoll } from "@/lib/usePoll";

export default function Nav() {
  const path = usePathname();
  const { data, error } = usePoll(async () => {
    const [health, summary] = await Promise.all([api.health(), api.summary()]);
    return { reviewer: health.reviewer, summary } as { reviewer: string; summary: Summary };
  }, 30_000);

  const s = data?.summary;
  const todayCount = s ? s.spikes_open + s.awaiting_selection : null;
  const active = (href: string) => (href === "/" ? path === "/" || path.startsWith("/stories") : path.startsWith(href));

  return (
    <nav className="nav" aria-label="Main navigation">
      <div className="nav-inner">
      <div className="brand">
        <div className="brand-mark" aria-hidden="true">N</div>
        Social News Desk
      </div>
      <Link href="/" className={`nav-link ${active("/") ? "active" : ""}`}>
        Today
        {todayCount ? <span className="nav-count">{todayCount}</span> : null}
      </Link>
      <Link href="/pipeline" className={`nav-link ${active("/pipeline") ? "active" : ""}`}>
        Pipeline
        {s && (s.failed > 0
          ? <span className="nav-count alert">{s.failed} failed</span>
          : s.in_progress > 0 ? <span className="nav-count">{s.in_progress}</span> : null)}
      </Link>
      <span className="nav-link soon" aria-disabled="true" title="Coming in a later phase">Review<span className="nav-count">Soon</span></span>
      <span className="nav-link soon" aria-disabled="true" title="Coming in a later phase">Published<span className="nav-count">Soon</span></span>
      <div className="nav-foot">
        {error ? (
          <><span className="dot off" />API offline</>
        ) : data ? (
          <>
            <span className="dot" />Signed in as {data.reviewer}
            <br />Trends pulled {clock(s?.last_success)}
          </>
        ) : (
          "Connecting…"
        )}
      </div>
      </div>
    </nav>
  );
}
