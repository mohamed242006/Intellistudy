import type { NextConfig } from "next";
import { backendOrigin } from "./lib/server/api-proxy";

/**
 * The browser talks to one origin: /api/v1/* is served by app/api/v1/[...path]/route.ts, which streams each request
 * to the FastAPI backend (lib/server/api-proxy.ts), so the refresh cookie (HttpOnly; Secure; SameSite=Strict;
 * Path=/api/v1/auth) and the CSRF header work without cross-origin requests (FRONTEND_IMPLEMENTATION_PLAN.md section 1).
 * Until Sprint 1 this was a rewrite here; its proxy buffered bodies, hid the client address and cut requests at 30 s
 * (docs/SPRINT1_SECURITY_REPORT.md, S1-01..S1-04).
 *
 * INTELLISTUDY_API_ORIGIN is a server-side setting (never NEXT_PUBLIC_): the backend origin, without a path. The proxy
 * reads it when the server starts; it is checked here too, so a build fails early on a bad value (and an end-to-end
 * build without one, which must never fall back to the development backend: F1 gate).
 */
backendOrigin();

const securityHeaders = [
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "Referrer-Policy", value: "no-referrer" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
];

const nextConfig: NextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  // Render metadata (the document <title>) blocking, in <head>, for every user agent instead of streaming it after the
  // page. With streamed metadata, client navigations inside a dynamic route (for example ?file= in the workspace)
  // removed the <title> for a moment, a WCAG 2.4.2 gap that axe caught on the slower CI runner (frontend run #5).
  htmlLimitedBots: /.*/,
  async headers() {
    return [{ source: "/:path*", headers: securityHeaders }];
  },
};

export default nextConfig;
