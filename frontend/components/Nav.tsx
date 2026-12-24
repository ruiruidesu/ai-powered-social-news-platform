"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { api, type Summary } from "@/lib/api";
import { DEMO } from "@/lib/demo";
import { clock } from "@/lib/format";
import { usePoll } from "@/lib/usePoll";

export default function Nav() {
  const path = usePathname();
  const onLogin = path === "/login";
  const { data, error } = usePoll(async () => {
    if (onLogin) return null;
    const [health, summary, auth] = await Promise.all([api.health(), api.summary(), api.authStatus()]);
    return { reviewer: health.reviewer, summary, signOut: auth.auth_required } as
      { reviewer: string; summary: Summary; signOut: boolean };
  }, 30_000, [onLogin]);

  const s = data?.summary;
  const todayCount = s ? s.spikes_open + s.awaiting_selection : null;
  const active = (href: string) => (href === "/" ? path === "/" || path.startsWith("/stories") : path.startsWith(href));

  if (onLogin) return null;

  async function signOut() {
    await api.logout();
    window.location.assign("/login");
  }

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
      <Link href="/review" className={`nav-link ${active("/review") ? "active" : ""}`}>
        Review
        {s && s.needs_review > 0 ? <span className="nav-count">{s.needs_review}</span> : null}
      </Link>
      <Link href="/published" className={`nav-link ${active("/published") ? "active" : ""}`}>
        Published
        {s && s.published > 0 ? <span className="nav-count">{s.published}</span> : null}
      </Link>
      {!DEMO && (   // the demo has no workers to monitor
        <Link href="/monitoring" className={`nav-link ${active("/monitoring") ? "active" : ""}`}>Monitoring</Link>
      )}
      <div className="nav-foot">
        {error ? (
          <><span className="dot off" />API offline</>
        ) : data ? (
          <>
            <span className="dot" />{DEMO ? "Read-only demo" : `Signed in as ${data.reviewer}`}
            <br />Trends pulled {clock(s?.last_success)}
            {data.signOut && (<><br /><button type="button" className="btn-text" style={{ padding: 0, height: "auto" }}
                                              onClick={signOut}>Sign out</button></>)}
          </>
        ) : (
          "Connecting…"
        )}
      </div>
      </div>
    </nav>
  );
}
