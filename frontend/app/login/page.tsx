"use client";

import { useState } from "react";
import { ApiError, api } from "@/lib/api";

/** Where to go after logging in: the page that sent us here, never another site. */
function nextPath(): string {
  const next = new URLSearchParams(window.location.search).get("next") ?? "/";
  return next.startsWith("/") && !next.startsWith("//") && !next.startsWith("/login") ? next : "/";
}

export default function LoginPage() {
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.login(password);
      window.location.replace(nextPath());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not log in.");
      setBusy(false);
    }
  }

  return (
    <div className="page" style={{ maxWidth: 420, margin: "12vh auto 0" }}>
      <div className="eyebrow">SOCIAL NEWS DESK</div>
      <h1 className="title">Log in</h1>
      <form className="card" onSubmit={submit} style={{ padding: 24, display: "flex", flexDirection: "column", gap: 14 }}>
        <label htmlFor="password" style={{ fontWeight: 600 }}>Editor password</label>
        <input id="password" className="input" type="password" autoComplete="current-password" autoFocus
               value={password} onChange={(e) => setPassword(e.target.value)} required />
        {error && <div className="banner" role="alert">{error}</div>}
        <button className="btn btn-primary btn-block" type="submit" disabled={busy || !password}>
          {busy ? "Logging in…" : "Log in"}
        </button>
      </form>
    </div>
  );
}
