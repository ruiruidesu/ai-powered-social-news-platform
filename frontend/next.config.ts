import type { NextConfig } from "next";

// The browser talks only to Next.js; /api/* is forwarded to the FastAPI
// server on this computer, so no API address ends up in the page.
const API_URL = process.env.NEWSDESK_API_URL ?? "http://127.0.0.1:8000";

// Demo mode: a read-only snapshot under public/demo/ (written by
// `python -m ai_power_social_news_platform.demo_export`) stands in for the API.
// On by default on Vercel, where the backend cannot run; DEMO_MODE=1 turns it on elsewhere.
const DEMO = process.env.DEMO_MODE === "1" || process.env.VERCEL === "1";

const config: NextConfig = {
  env: { DEMO_MODE: DEMO ? "1" : "" },
  async rewrites() {
    return DEMO ? [] : [{ source: "/api/:path*", destination: `${API_URL}/api/:path*` }];
  },
};

export default config;
