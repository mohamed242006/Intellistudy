import type { Metadata } from "next";
import { Inter } from "next/font/google";
import { connection } from "next/server";
import "./globals.css";
import { Providers } from "./providers";

// Inter 400/500/600/700, self-hosted by next/font at build time (UI §4.2, D-26).
const inter = Inter({ subsets: ["latin"], weight: ["400", "500", "600", "700"], variable: "--font-inter", display: "swap" });

export const metadata: Metadata = {
  title: { default: "IntelliStudy", template: "%s · IntelliStudy" },
  description: "Study from your own materials.",
};

export default async function RootLayout({ children }: { children: React.ReactNode }) {
  // Every page is rendered per request, so Next.js can put this response's CSP nonce on its scripts (middleware.ts,
  // Sprint 1 S1-09). A prerendered page would carry no nonce and its scripts would be blocked.
  await connection();
  return (
    <html lang="en" className={inter.variable}>
      <body className="font-sans antialiased">
        <Providers>{children}</Providers>
      </body>
    </html>
  );
}
