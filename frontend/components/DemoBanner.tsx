"use client";

import Link from "next/link";
import { restartDemo } from "@/lib/demoReplay";

const REPO = "https://github.com/ruiruidesu/ai-powered-social-news-platform";

/** Shown on every page in demo mode: what the demo is, how to use it, and a way to start over. */
export default function DemoBanner() {
  return (
    <aside className="demo-banner" aria-label="About this demo">
      <div>
        <strong>Interactive demo.</strong> It replays 5 real stories from the desk, from an X trend to a published
        post. Start on <Link href="/">Today</Link>: click <b>Open &amp; collect</b> on a topic, then the step button
        on each screen (the one with →). Every result is the real one from that run, and every choice is locked to what
        the editor actually picked. Waits that took minutes take seconds here.
      </div>
      <nav className="demo-tour" aria-label="Demo links">
        <Link href="/">Today</Link>
        <Link href="/pipeline">Pipeline</Link>
        <Link href="/published">Published</Link>
        <a href={REPO} target="_blank" rel="noopener noreferrer">Code on GitHub ↗</a>
        <button type="button" className="btn-text" style={{ height: "auto", padding: 0, textDecoration: "underline" }}
                onClick={() => { restartDemo(); window.location.href = "/"; }}>
          Restart the demo
        </button>
      </nav>
    </aside>
  );
}
