"use client";

import { useRef, useState } from "react";
import { api, type Asset, type AssetKind } from "@/lib/api";

const KIND_LABELS: Record<AssetKind, string> = {
  x_video: "Post video",
  x_photo: "Post photo",
  x_gif: "Post GIF",
  x_post_card: "Post screenshot",
  page_shot: "Page screenshot",
  page_quote: "Highlighted quote",
  quote_card: "Quote card (generated)",
  upload: "Uploaded",
};

const GROUPS: { title: string; kinds: AssetKind[]; hint: string }[] = [
  { title: "From the posts", kinds: ["x_video", "x_gif", "x_photo", "x_post_card"],
    hint: "Media downloaded from the picked posts, and each post as X's embed shows it." },
  { title: "From web pages", kinds: ["page_quote", "page_shot", "quote_card"],
    hint: "Pages that verification cited. Quote cards are generated from the verified quote, not screenshots." },
  { title: "Uploaded", kinds: ["upload"], hint: "Your own screenshots, recordings and clips." },
];

/** The story's material for video editing: what was collected, what could not be, and uploads. */
export function AssetsCard({ storyId, assets, onUploaded }: { storyId: number; assets: Asset[]; onUploaded: () => void }) {
  const ok = assets.filter((a) => a.status === "ok");
  const failed = assets.filter((a) => a.status === "failed");
  const input = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  async function uploadFiles(files: FileList | null) {
    if (!files?.length) return;
    setProblem(null);
    try {
      for (const [i, file] of Array.from(files).entries()) {
        setUploading(`Uploading ${i + 1} of ${files.length}: ${file.name}`);
        await api.uploadAsset(storyId, file);
      }
      onUploaded();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    } finally {
      setUploading(null);
      if (input.current) input.current.value = "";
    }
  }

  return (
    <div className="card" style={{ padding: 20, display: "flex", flexDirection: "column", gap: 16 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <div className="stat-label">Assets for the video</div>
        <span className="row" style={{ gap: 8 }}>
          <span className="hint">{ok.length} files{failed.length ? ` · ${failed.length} could not be collected` : ""}</span>
          <input ref={input} type="file" multiple hidden accept="image/png,image/jpeg,image/webp,image/gif,video/mp4,video/quicktime,video/webm"
                 onChange={(e) => uploadFiles(e.target.files)} />
          <button type="button" className="btn btn-xs" disabled={uploading !== null} onClick={() => input.current?.click()}>
            {uploading ? "Uploading…" : "Upload files"}
          </button>
        </span>
      </div>
      {uploading && <span className="hint" role="status">{uploading}</span>}
      {problem && <div className="banner" role="alert">{problem}</div>}
      {ok.length === 0 && !failed.length && (
        <p className="hint" style={{ margin: 0 }}>
          Nothing yet. The writer collects post media, screenshots and quote cards when it writes; you can upload your own any time.
        </p>
      )}

      {GROUPS.map((g) => {
        const items = ok.filter((a) => g.kinds.includes(a.kind))
          .sort((a, b) => g.kinds.indexOf(a.kind) - g.kinds.indexOf(b.kind) || a.id - b.id);
        if (!items.length) return null;
        return (
          <div key={g.title} style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <div className="row" style={{ gap: 8 }}><b>{g.title}</b><span className="hint">{g.hint}</span></div>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(220px, 1fr))", gap: 12 }}>
              {items.map((a) => <Tile key={a.id} a={a} />)}
            </div>
          </div>
        );
      })}

      {failed.length > 0 && (
        <details>
          <summary className="small" style={{ cursor: "pointer" }}>{failed.length} could not be collected (upload your own instead)</summary>
          <ul className="small" style={{ lineHeight: 1.6 }}>
            {failed.map((a) => (
              <li key={a.id}>
                {KIND_LABELS[a.kind]}: {a.source_url
                  ? <a href={a.source_url} target="_blank" rel="noopener noreferrer">{a.attribution}</a> : a.attribution}
                {" — "}{a.error}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

function Tile({ a }: { a: Asset }) {
  const [copied, setCopied] = useState(false);
  const video = a.mime?.startsWith("video/");
  const facts = [
    a.duration_ms ? `${Math.round(a.duration_ms / 1000)} s` : null,
    a.width && a.height ? `${a.width}×${a.height}` : null,
    a.bytes ? size(a.bytes) : null,
  ].filter(Boolean).join(" · ");
  return (
    <figure id={`asset-${a.id}`} style={{ margin: 0, border: "1px solid var(--line-2)", borderRadius: 12, overflow: "hidden",
                                          display: "flex", flexDirection: "column", scrollMarginTop: 80 }}>
      <div style={{ background: "#f4f4f4", height: 180, display: "flex", alignItems: "center", justifyContent: "center" }}>
        {video ? (
          <video src={a.file_url!} controls preload="metadata" style={{ maxWidth: "100%", maxHeight: 180 }} />
        ) : (
          <a href={a.file_url!} target="_blank" rel="noopener noreferrer" style={{ display: "contents" }}>
            <img src={a.file_url!} alt={a.description} loading="lazy" style={{ maxWidth: "100%", maxHeight: 180, objectFit: "contain" }} />
          </a>
        )}
      </div>
      <figcaption style={{ padding: 10, display: "flex", flexDirection: "column", gap: 6 }}>
        <div className="row" style={{ gap: 6 }}>
          <span className="chip chip-dark">A{a.id}</span>
          <span className="chip">{KIND_LABELS[a.kind]}</span>
        </div>
        <span className="small" style={{ color: "var(--ink-2)", lineHeight: 1.5, display: "-webkit-box", WebkitLineClamp: 3,
                                         WebkitBoxOrient: "vertical", overflow: "hidden" }} title={a.description}>
          {a.description}
        </span>
        <span className="small">
          {a.source_url ? <a href={a.source_url} target="_blank" rel="noopener noreferrer">{a.attribution}</a> : a.attribution}
          {facts ? ` · ${facts}` : ""}
        </span>
        <span className="row" style={{ gap: 6 }}>
          <a className="btn btn-xs" href={a.file_url!} download>Download</a>
          <button type="button" className="btn btn-xs" onClick={async () => {
            await navigator.clipboard.writeText(`A${a.id}`);
            setCopied(true);
            setTimeout(() => setCopied(false), 1200);
          }}>{copied ? "Copied" : "Copy ID"}</button>
        </span>
      </figcaption>
    </figure>
  );
}

function size(bytes: number): string {
  return bytes >= 1024 * 1024 ? `${(bytes / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;
}
