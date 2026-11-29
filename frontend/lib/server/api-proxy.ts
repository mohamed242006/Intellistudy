/**
 * The same-origin /api/v1 proxy to the FastAPI backend (Sprint 1: S1-01, S1-02, S1-03, S1-04; see
 * docs/SPRINT1_SECURITY_REPORT.md). It replaces the next.config.ts rewrite, whose proxy:
 * - kept an unread copy of every request body in memory (about 60 MiB per in-flight 90 MiB upload);
 * - sent no X-Forwarded-For, so the backend saw every browser user as 127.0.0.1 and the per-IP login and
 *   registration limits became global (5 wrong logins a minute from anyone blocked sign-in for everyone), while a
 *   client's own X-Forwarded-For passed through untouched;
 * - turned an early backend answer to a large upload (401, 413) into a 500 (ECONNRESET);
 * - cut every request off after 30 seconds.
 *
 * This proxy streams bodies in both directions (no copy), rejects oversized or unauthenticated uploads before reading
 * them, forwards an allowlist of headers plus the one client address Next.js recorded, and passes the backend's
 * answer through as it is. The backend stays the authority on authentication, authorization and limits.
 */
// relative, not "@/": next.config.ts loads this module and cannot resolve the alias
import { MULTIPART_HEADROOM_BYTES, PROXY_BODY_LIMIT_BYTES } from "../../features/upload/limits";

/** The backend's own JSON body limit (backend/app/core/config.py `max_json_body_bytes`, contract HTTP-06). */
export const JSON_BODY_LIMIT_BYTES = 64 * 1024;
const UPLOAD_PATH = /^\/api\/v1\/courses\/[^/]+\/documents$/;

/** Request headers the backend needs. Everything else (hop-by-hop, Host, client-sent forwarding headers) is dropped. */
const FORWARDED_REQUEST_HEADERS = [
  "accept",
  "accept-language",
  "authorization",
  "content-type",
  "cookie",
  "if-none-match",
  "origin",
  "x-request-id",
  "x-requested-with",
] as const;
/** Response headers that describe the upstream connection or an encoding fetch() has already removed. */
const DROPPED_RESPONSE_HEADERS = new Set([
  "connection",
  "content-encoding",
  "content-length",
  "keep-alive",
  "proxy-authenticate",
  "proxy-connection",
  "server", // the backend's server software (uvicorn) is nobody's business
  "set-cookie", // re-added one by one below: Headers would join several cookies into one invalid line
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
]);

export type ProxyRejection = { status: number; code: string; detail: string; headers?: Record<string, string> };

export function problem({ status, code, detail, headers }: ProxyRejection): Response {
  const title: Record<number, string> = { 401: "Unauthorized", 404: "Not Found", 413: "Content Too Large", 502: "Bad Gateway" };
  return new Response(JSON.stringify({ type: `about:blank#${code}`, title: title[status] ?? "Error", status, detail }), {
    status,
    headers: { "content-type": "application/problem+json", "cache-control": "no-store", ...headers },
  });
}

/** The backend origin, read when the server starts. An end-to-end run must name its throwaway backend. */
export function backendOrigin(env: Record<string, string | undefined> = process.env): string {
  if (env.INTELLISTUDY_E2E === "1" && !env.INTELLISTUDY_API_ORIGIN) {
    throw new Error("INTELLISTUDY_API_ORIGIN must be set for an end-to-end run");
  }
  const url = new URL(env.INTELLISTUDY_API_ORIGIN ?? "http://127.0.0.1:8000");
  if (url.protocol !== "http:" && url.protocol !== "https:") throw new Error("INTELLISTUDY_API_ORIGIN must be an http(s) origin");
  return url.origin;
}

export function isUpload(method: string, pathname: string): boolean {
  return method === "POST" && UPLOAD_PATH.test(pathname);
}

/** The most a request body may be: one file plus multipart framing for an upload, the JSON limit otherwise. */
export function bodyLimit(method: string, pathname: string): number {
  return isUpload(method, pathname) ? PROXY_BODY_LIMIT_BYTES : JSON_BODY_LIMIT_BYTES + MULTIPART_HEADROOM_BYTES;
}

/** Checks that need no body bytes. A rejection is answered at once and the body is never read. */
export function precheck(method: string, pathname: string, headers: Headers): ProxyRejection | null {
  // Forward /api/v1 paths only. URL parsing has already resolved dot segments (including encoded ones: "%2e%2e"), so a
  // request for /api/v1/%2e%2e/docs arrives here as /docs and must not reach the backend's other routes. Encoded
  // separators and leftover dot or backslash forms are refused as well.
  if (!pathname.startsWith("/api/v1/") || /(^|\/)\.\.?(\/|$)|\\|%2e|%5c|%2f/i.test(pathname)) {
    return { status: 404, code: "not_found", detail: "Not found." };
  }
  const declared = headers.get("content-length");
  if (declared !== null) {
    if (!/^\d+$/.test(declared)) return { status: 413, code: "file_too_large", detail: "The request body is too large." };
    if (Number(declared) > bodyLimit(method, pathname)) {
      return { status: 413, code: "file_too_large", detail: "The request body is too large." };
    }
  }
  if (isUpload(method, pathname) && !/^Bearer \S+$/.test(headers.get("authorization") ?? "")) {
    // the backend would answer the same generic 401; answering here avoids receiving up to 101 MiB first
    return { status: 401, code: "unauthorized", detail: "Authentication required.", headers: { "www-authenticate": "Bearer" } };
  }
  return null;
}

/** The headers sent upstream: the allowlist, plus the client address Next.js recorded for this request. */
export function upstreamHeaders(incoming: Headers): Headers {
  const out = new Headers();
  for (const name of FORWARDED_REQUEST_HEADERS) {
    const value = incoming.get(name);
    if (value !== null) out.set(name, value);
  }
  // Next.js sets x-forwarded-for to the socket address when the request has none, so the last entry is the address
  // the Next.js server saw: the real client when Next.js is reached directly or through an edge proxy that overwrites
  // the header (deployment requirement R1). The backend trusts it only from a configured proxy address.
  const client = (incoming.get("x-forwarded-for") ?? "").split(",").pop()?.trim();
  if (client) out.set("x-forwarded-for", client);
  return out;
}

/** Counts body bytes as they stream and fails the stream above `limit` (bodies without a Content-Length). */
export function limitedBody(body: ReadableStream<Uint8Array>, limit: number): ReadableStream<Uint8Array> {
  let seen = 0;
  return body.pipeThrough(
    new TransformStream<Uint8Array, Uint8Array>({
      transform(chunk, controller) {
        seen += chunk.byteLength;
        if (seen > limit) controller.error(new Error("request body too large"));
        else controller.enqueue(chunk);
      },
    }),
  );
}

export function downstreamHeaders(upstream: Headers): Headers {
  const out = new Headers();
  upstream.forEach((value, name) => {
    if (!DROPPED_RESPONSE_HEADERS.has(name.toLowerCase())) out.set(name, value);
  });
  for (const cookie of upstream.getSetCookie()) out.append("set-cookie", cookie);
  return out;
}

const NO_BODY_STATUS = new Set([101, 204, 205, 304]);

export async function proxy(request: Request, origin: string, fetcher: typeof fetch = fetch): Promise<Response> {
  const url = new URL(request.url);
  const method = request.method.toUpperCase();
  const rejection = precheck(method, url.pathname, request.headers);
  if (rejection) return problem(rejection);
  const hasBody = method !== "GET" && method !== "HEAD" && request.body !== null;
  let upstream: Response;
  try {
    upstream = await fetcher(`${origin}${url.pathname}${url.search}`, {
      method,
      headers: upstreamHeaders(request.headers),
      body: hasBody ? limitedBody(request.body!, bodyLimit(method, url.pathname)) : undefined,
      // @ts-expect-error -- Node's fetch needs `duplex: "half"` to send a streamed body (not yet in the DOM types)
      duplex: hasBody ? "half" : undefined,
      redirect: "manual",
      signal: request.signal,
      cache: "no-store",
    });
  } catch (error) {
    if (request.signal.aborted) return new Response(null, { status: 499 }); // the browser went away; nobody reads this
    if (error instanceof Error && /too large/.test(String(error.cause ?? error.message))) {
      return problem({ status: 413, code: "file_too_large", detail: "The request body is too large." });
    }
    return problem({ status: 502, code: "backend_unavailable", detail: "The service is unavailable right now. Try again later." });
  }
  const body = NO_BODY_STATUS.has(upstream.status) || method === "HEAD" ? null : upstream.body;
  return new Response(body, { status: upstream.status, statusText: upstream.statusText, headers: downstreamHeaders(upstream.headers) });
}
