/**
 * Content Security Policy for every page (Sprint 1, S1-09; docs/SPRINT1_SECURITY_REPORT.md, "CSP and security
 * headers"). Built from what the app actually loads:
 * - scripts: only Next.js's own, each carrying this response's nonce; 'strict-dynamic' lets them load their chunks.
 *   No 'unsafe-inline'. 'unsafe-eval' only under `next dev` (React's development build needs it), never in production;
 * - styles: same-origin CSS files plus inline style attributes (React `style` props, next/font). Style injection
 *   cannot run script, so 'unsafe-inline' here is the accepted, documented exception;
 * - images: same origin (public/, next/image), plus data: and blob: (next/image placeholders, downloads);
 * - fonts: self-hosted by next/font; connect: same origin only (all API calls go to /api/v1 on this origin);
 * - nothing may frame the app, no plugins, no <base>, forms post only to this origin.
 * The backend sets its own, stricter policy on API responses (backend/app/core/middleware.py).
 */
export function contentSecurityPolicy(nonce: string, development = false): string {
  const directives: Record<string, string[]> = {
    "default-src": ["'self'"],
    "script-src": ["'self'", `'nonce-${nonce}'`, "'strict-dynamic'", ...(development ? ["'unsafe-eval'"] : [])],
    "style-src": ["'self'", "'unsafe-inline'"],
    "img-src": ["'self'", "data:", "blob:"],
    "font-src": ["'self'"],
    "connect-src": ["'self'", ...(development ? ["ws:"] : [])], // next dev's hot reload socket
    "object-src": ["'none'"],
    "base-uri": ["'none'"],
    "form-action": ["'self'"],
    "frame-ancestors": ["'none'"],
    "frame-src": ["'none'"],
    "worker-src": ["'self'"],
    "manifest-src": ["'self'"],
  };
  return Object.entries(directives)
    .map(([name, values]) => `${name} ${values.join(" ")}`)
    .join("; ");
}

/** 128 random bits, base64: a fresh nonce for every page response. */
export function newNonce(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return btoa(String.fromCharCode(...bytes));
}
