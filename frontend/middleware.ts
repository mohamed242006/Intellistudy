/**
 * Adds the nonce-based Content Security Policy (lib/server/csp.ts) to every page (Sprint 1, S1-09). Next.js reads the
 * policy from the request headers and puts the nonce on its own scripts; pages are rendered per request for that
 * (app/layout.tsx).
 *
 * The matcher leaves out /api/: a middleware makes Next.js copy each request body it sees, and the /api/v1 proxy must
 * stream bodies without a copy (S1-02). Static files under /_next/static, /brand and /images need no policy.
 */
import { NextResponse, type NextRequest } from "next/server";
import { contentSecurityPolicy, newNonce } from "@/lib/server/csp";

export function middleware(request: NextRequest): NextResponse {
  const nonce = newNonce();
  const policy = contentSecurityPolicy(nonce, process.env.NODE_ENV === "development");
  const headers = new Headers(request.headers);
  headers.set("x-nonce", nonce);
  headers.set("content-security-policy", policy);
  const response = NextResponse.next({ request: { headers } });
  response.headers.set("content-security-policy", policy);
  return response;
}

export const config = {
  matcher: [{ source: "/((?!api/|_next/static|_next/image|brand/|images/|favicon.ico).*)" }],
};
