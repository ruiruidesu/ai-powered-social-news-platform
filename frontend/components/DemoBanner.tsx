"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import type { BoardRow } from "@/lib/api";
import { type DemoMeta, demoPath } from "@/lib/demo";

const REPO = "https://github.com/ruiruidesu/ai-powered-social-news-platform";

/** Shown on every page in demo mode: what this is, and a short tour through the snapshot. */
export default function DemoBanner() {
  const [meta, setMeta] = useState<DemoMeta | null>(null);
  const [board, setBoard] = useState<BoardRow[]>([]);

  useEffect(() => {
    fetch(demoPath("/api/meta")).then((r) => r.json()).then(setMeta).catch(() => {});
    fetch(demoPath("/api/board")).then((r) => r.json()).then(setBoard).catch(() => {});
  }, []);

  // The oldest published story went through every step; a failed one shows how failures look.
  const done = [...board].reverse().find((r) => r.status === "published");
  const failed = board.find((r) => r.status === "failed");
  const taken = meta ? new Date(meta.exported_at).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" }) : null;

  return (
    <aside className="demo-banner" aria-label="About this demo">
      <div>
        <strong>Read-only demo.</strong> A snapshot of the real desk{taken ? ` taken ${taken}` : ""}: real
        trends, posts, fact checks, assets, videos and published X posts. Buttons that change anything are off.
      </div>
      <nav className="demo-tour" aria-label="Demo tour">
        <span className="demo-tour-label">Tour:</span>
        <Link href="/">1 Today’s trends</Link>
        <Link href="/pipeline">2 Pipeline</Link>
        {done && <Link href={`/stories/${done.id}`}>3 One story end to end ({done.title})</Link>}
        {failed && <Link href={`/stories/${failed.id}`}>4 A failed story ({failed.title})</Link>}
        <Link href="/published">5 Published on X</Link>
        <a href={REPO} target="_blank" rel="noopener noreferrer">Code on GitHub ↗</a>
      </nav>
    </aside>
  );
}
