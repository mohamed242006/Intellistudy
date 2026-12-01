// @vitest-environment node
/**
 * Sprint 1 (S1-01..S1-04): the streaming /api/v1 proxy, against a real local HTTP server standing in for the backend.
 * docs/SPRINT1_SECURITY_REPORT.md has the findings these tests pin.
 */
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";
import { afterAll, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { PROXY_BODY_LIMIT_BYTES } from "@/features/upload/limits";
import { backendOrigin, bodyLimit, JSON_BODY_LIMIT_BYTES, proxy, upstreamHeaders } from "@/lib/server/api-proxy";

type Seen = { method: string; url: string; headers: IncomingMessage["headers"]; bytes: number };
let server: Server;
let origin = "";
let seen: Seen[] = [];
let behaviour: (req: IncomingMessage, res: ServerResponse, record: Seen) => void;

beforeAll(async () => {
  server = createServer((req, res) => {
    const record: Seen = { method: req.method ?? "", url: req.url ?? "", headers: req.headers, bytes: 0 };
    seen.push(record);
    behaviour(req, res, record);
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  origin = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
});
afterAll(() => new Promise<void>((resolve) => server.close(() => resolve())));
beforeEach(() => {
  seen = [];
  behaviour = (req, res, record) => {
    req.on("data", (chunk: Buffer) => (record.bytes += chunk.length));
    req.on("end", () => {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ ok: true, bytes: record.bytes }));
    });
  };
});

const BROWSER = "http://localhost:3100";

/** A body that counts how often it was read: an early rejection must never pull a byte. */
function countingBody(total: number, chunk = 64 * 1024): { body: ReadableStream<Uint8Array>; pulled: () => number } {
  let sent = 0;
  let pulls = 0;
  const body = new ReadableStream<Uint8Array>({
    pull(controller) {
      pulls += 1;
      if (sent >= total) return controller.close();
      const size = Math.min(chunk, total - sent);
      sent += size;
      controller.enqueue(new Uint8Array(size));
    },
  }, { highWaterMark: 0 }); // no read-ahead: every pull is a read by the code under test
  return { body, pulled: () => pulls };
}

function request(path: string, init: RequestInit & { duplex?: "half" } = {}): Request {
  return new Request(`${BROWSER}${path}`, init as RequestInit);
}

describe("S1 /api/v1 proxy", () => {
  it("S1-PROXY-01 forwards the path, query, allowlisted headers and only the last client address", async () => {
    behaviour = (_req, res) => {
      res.setHeader("set-cookie", ["a=1; Path=/api/v1/auth; HttpOnly", "b=2; Path=/api/v1/auth; HttpOnly"]);
      res.setHeader("x-request-id", "abc123def456");
      res.setHeader("retry-after", "7");
      res.setHeader("server", "uvicorn");
      res.writeHead(429, { "content-type": "application/problem+json" });
      res.end('{"type":"about:blank#rate_limited"}');
    };
    const response = await proxy(request("/api/v1/courses?limit=5&offset=0", {
      headers: {
        authorization: "Bearer t0k3n", cookie: "__Secure-is_refresh=r", "x-requested-with": "IntelliStudy",
        origin: BROWSER, "x-forwarded-for": "203.0.113.9, 198.51.100.7", "x-forwarded-host": "evil.example",
        "x-real-ip": "1.2.3.4", "x-evil": "1", forwarded: "for=1.2.3.4",
      },
    }), origin);
    expect(seen).toHaveLength(1);
    expect(seen[0]!.url).toBe("/api/v1/courses?limit=5&offset=0");
    const h = seen[0]!.headers;
    expect(h.authorization).toBe("Bearer t0k3n");
    expect(h.cookie).toBe("__Secure-is_refresh=r");
    expect(h["x-requested-with"]).toBe("IntelliStudy");
    expect(h.origin).toBe(BROWSER); // the backend's CSRF check (RT-07) still sees the browser's origin
    expect(h["x-forwarded-for"]).toBe("198.51.100.7"); // the address Next.js recorded; earlier entries are client-written
    for (const dropped of ["x-forwarded-host", "x-real-ip", "x-evil", "forwarded"]) expect(h[dropped]).toBeUndefined();
    expect(response.status).toBe(429);
    expect(response.headers.get("retry-after")).toBe("7");
    expect(response.headers.get("server")).toBeNull();
    expect(response.headers.get("x-request-id")).toBe("abc123def456");
    expect(response.headers.getSetCookie()).toEqual(["a=1; Path=/api/v1/auth; HttpOnly", "b=2; Path=/api/v1/auth; HttpOnly"]);
    expect(await response.text()).toBe('{"type":"about:blank#rate_limited"}');
  });

  it("S1-PROXY-02 an upload without a bearer token is refused before a single body byte is read", async () => {
    const { body, pulled } = countingBody(5 * 1024 * 1024);
    const response = await proxy(request("/api/v1/courses/c1/documents", {
      method: "POST", body, duplex: "half", headers: { "content-type": "multipart/form-data; boundary=x" },
    }), origin);
    expect(response.status).toBe(401);
    expect((await response.json()).type).toBe("about:blank#unauthorized");
    expect(response.headers.get("www-authenticate")).toBe("Bearer");
    expect(seen).toHaveLength(0); // the backend was never contacted
    expect(pulled()).toBe(0);
  });

  it("S1-PROXY-03 a declared body over the route's limit is refused before it is read", async () => {
    for (const [path, size] of [["/api/v1/courses/c1/documents", PROXY_BODY_LIMIT_BYTES + 1],
      ["/api/v1/courses", JSON_BODY_LIMIT_BYTES + 2 * 1024 * 1024]] as const) {
      const { body, pulled } = countingBody(16);
      const response = await proxy(request(path, {
        method: "POST", body, duplex: "half", headers: { authorization: "Bearer t", "content-length": String(size) },
      }), origin);
      expect(response.status, path).toBe(413);
      expect((await response.json()).type).toBe("about:blank#file_too_large");
      expect(pulled(), path).toBe(0);
    }
    expect(seen).toHaveLength(0);
    expect(bodyLimit("POST", "/api/v1/courses/c1/documents")).toBe(PROXY_BODY_LIMIT_BYTES);
    expect(bodyLimit("POST", "/api/v1/auth/login")).toBeLessThan(2 * 1024 * 1024);
  });

  it("S1-PROXY-04 a streamed body without a length is cut off at the limit", async () => {
    const { body } = countingBody(JSON_BODY_LIMIT_BYTES + 2 * 1024 * 1024);
    const response = await proxy(request("/api/v1/courses", {
      method: "POST", body, duplex: "half", headers: { authorization: "Bearer t", "content-type": "application/json" },
    }), origin);
    expect([413, 502]).toContain(response.status);
    if (seen.length) expect(seen[0]!.bytes).toBeLessThanOrEqual(bodyLimit("POST", "/api/v1/courses"));
  });

  it("S1-PROXY-05 an early backend answer to a large upload reaches the browser as itself, not as a 500", async () => {
    behaviour = (req, res) => {
      res.writeHead(401, { "content-type": "application/problem+json", "www-authenticate": "Bearer" });
      res.end('{"type":"about:blank#unauthorized"}'); // answers without reading the body, like the backend's auth check
      req.resume();
    };
    const { body } = countingBody(20 * 1024 * 1024);
    const response = await proxy(request("/api/v1/courses/c1/documents", {
      method: "POST", body, duplex: "half", headers: { authorization: "Bearer expired", "content-type": "multipart/form-data; boundary=x" },
    }), origin);
    expect(response.status).toBe(401);
    expect((await response.json()).type).toBe("about:blank#unauthorized");
  });

  it("S1-PROXY-10 a full per-user document queue (429 queue_full) reaches the browser with its one Retry-After", async () => {
    behaviour = (req, res) => {
      res.writeHead(429, { "content-type": "application/problem+json", "retry-after": "30" });
      res.end('{"type":"about:blank#queue_full","status":429}'); // the backend's precheck answers before the body
      req.resume();
    };
    const { body } = countingBody(2 * 1024 * 1024);
    const response = await proxy(request("/api/v1/courses/c1/documents", {
      method: "POST", body, duplex: "half", headers: { authorization: "Bearer valid", "content-type": "multipart/form-data; boundary=x" },
    }), origin);
    expect(response.status).toBe(429);
    expect(response.headers.get("retry-after")).toBe("30"); // Headers.get joins duplicates with ", ": exactly one value
    expect((await response.json()).type).toBe("about:blank#queue_full");
  });

  it("S1-PROXY-06 an authenticated upload streams through whole", async () => {
    const size = 12 * 1024 * 1024; // above the old rewrite's 10 MB default clone
    const { body } = countingBody(size);
    const response = await proxy(request("/api/v1/courses/c1/documents", {
      method: "POST", body, duplex: "half", headers: { authorization: "Bearer ok", "content-type": "multipart/form-data; boundary=x" },
    }), origin);
    expect(response.status).toBe(200);
    expect((await response.json()).bytes).toBe(size);
  });

  it("S1-PROXY-07 dot segments and encoded separators never reach the backend", async () => {
    // "%2e%2e" is resolved by URL parsing, so the first one arrives as /docs: outside /api/v1, never forwarded
    for (const path of ["/api/v1/%2e%2e/%2e%2e/docs", "/api/v1/%2e%2e/%2e%2e/openapi.json", "/api/v1/courses/%2F..%2Fdocs"]) {
      const response = await proxy(request(path), origin);
      expect(response.status, path).toBe(404);
    }
    expect(seen).toHaveLength(0);
    // a backslash becomes "/" and the dot segment resolves inside /api/v1: whatever is forwarded stays under the prefix
    await proxy(request("/api/v1/a\\..\\b"), origin);
    expect(seen.map((s) => s.url)).toEqual(["/api/v1/b"]);
  });

  it("S1-PROXY-08 an unreachable backend is a safe 502 problem, and a 204 has no body", async () => {
    const down = await proxy(request("/api/v1/health"), "http://127.0.0.1:9");
    expect(down.status).toBe(502);
    const problem = await down.json();
    expect(problem.type).toBe("about:blank#backend_unavailable");
    expect(JSON.stringify(problem)).not.toMatch(/127\.0\.0\.1|ECONNREFUSED|stack/);
    behaviour = (_req, res) => {
      res.writeHead(204);
      res.end();
    };
    const empty = await proxy(request("/api/v1/courses/c1", { method: "DELETE", headers: { authorization: "Bearer t" } }), origin);
    expect(empty.status).toBe(204);
    expect(empty.body).toBeNull();
  });

  it("S1-PROXY-09 the backend origin is validated and an end-to-end run must name one", () => {
    expect(backendOrigin({})).toBe("http://127.0.0.1:8000");
    expect(backendOrigin({ INTELLISTUDY_API_ORIGIN: "http://127.0.0.1:8100/ignored" })).toBe("http://127.0.0.1:8100");
    expect(() => backendOrigin({ INTELLISTUDY_E2E: "1" })).toThrow(/must be set/);
    expect(() => backendOrigin({ INTELLISTUDY_API_ORIGIN: "ftp://x" })).toThrow(/http\(s\)/);
    expect(upstreamHeaders(new Headers({ "x-forwarded-for": "" })).get("x-forwarded-for")).toBeNull();
  });
});
