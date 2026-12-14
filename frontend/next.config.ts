import type { NextConfig } from "next";

// The browser talks only to Next.js; /api/* is forwarded to the FastAPI
// server on this computer, so no API address ends up in the page.
const API_URL = process.env.NEWSDESK_API_URL ?? "http://127.0.0.1:8000";

const config: NextConfig = {
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${API_URL}/api/:path*` }];
  },
};

export default config;
