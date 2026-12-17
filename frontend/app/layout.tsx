import type { Metadata } from "next";
import DemoBanner from "@/components/DemoBanner";
import Nav from "@/components/Nav";
import { DEMO } from "@/lib/demo";
import "./globals.css";

export const metadata: Metadata = {
  title: "Social News Desk",
  description: "Pick trending stories and the posts that back them.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <head>
        <link rel="preconnect" href="https://fonts.googleapis.com" />
        <link rel="preconnect" href="https://fonts.gstatic.com" crossOrigin="" />
        {/* eslint-disable-next-line @next/next/no-page-custom-font */}
        <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap" rel="stylesheet" />
      </head>
      {/* Browser extensions add attributes to <body> before React loads; ignore those, not the children. */}
      <body suppressHydrationWarning>
        <div className="shell">
          <Nav />
          <main className="main">{DEMO && <DemoBanner />}{children}</main>
        </div>
      </body>
    </html>
  );
}
