"use client";

import Link from "next/link";
import { api } from "@/lib/api";
import { ago } from "@/lib/format";
import { usePoll } from "@/lib/usePoll";

export default function PublishedPage() {
  const { data, error } = usePoll(api.published, 30_000);

  return (
    <div className="page">
      <header>
        <div className="eyebrow">PUBLISHED</div>
        <h1 className="title">On X</h1>
        <p className="sub">Every story posted from the desk: the video and text you approved, and the replies linking its sources.</p>
      </header>
      {error && <div className="banner" role="alert">{error}</div>}
      {!data ? (
        <div className="card empty">Loading…</div>
      ) : data.length === 0 ? (
        <div className="card empty">Nothing published yet.</div>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 12, marginTop: 20 }}>
          {data.map((p) => (
            <article key={p.id} className="card" style={{ padding: 16, display: "flex", gap: 16, flexWrap: "wrap" }}>
              {p.video_url && (
                <video src={p.video_url} controls preload="metadata"
                       style={{ width: 150, aspectRatio: "9 / 16", background: "#000", borderRadius: 8 }} />
              )}
              <div style={{ flex: "1 1 280px", display: "flex", flexDirection: "column", gap: 6 }}>
                <Link href={`/stories/${p.id}`} style={{ fontWeight: 700, fontSize: 16 }}>{p.title}</Link>
                <div className="small">
                  Posted {ago(p.confirmed_at)} · approved by {p.reviewer} · {p.replies} source {p.replies === 1 ? "reply" : "replies"}
                </div>
                <p style={{ margin: 0, whiteSpace: "pre-wrap", lineHeight: 1.5 }}>{p.text}</p>
                {p.url && (
                  <a href={p.url} target="_blank" rel="noreferrer" className="small">Open the post on X ↗</a>
                )}
              </div>
            </article>
          ))}
        </div>
      )}
    </div>
  );
}
