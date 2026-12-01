/**
 * Query retries under overload (performance sprint, docs/PERFORMANCE_AND_CAPACITY.md): never retry a rate limit,
 * wait at least the server's Retry-After when it is busy (503), back off exponentially otherwise, always with jitter
 * and a ceiling, so browsers that failed together do not retry together.
 */
import { describe, expect, it, vi } from "vitest";
import { ApiError, apiErrorFromBody } from "@/lib/api/errors";
import { createQueryClient, retryDelay } from "@/lib/query/query-client";

const busy = (retryAfterSeconds: number | null) => new ApiError({ kind: "server", status: 503, code: "server_busy", retryAfterSeconds });
const limited = new ApiError({ kind: "rate_limited", status: 429, code: "too_many_requests", retryAfterSeconds: 5 });

describe("RETRY query retries under overload", () => {
  it("RETRY-01 waits at least Retry-After (503), with up to 25% jitter, and never more than 30 s plus jitter", () => {
    vi.spyOn(Math, "random").mockReturnValue(0);
    expect(retryDelay(0, busy(4))).toBe(4000);
    expect(retryDelay(0, busy(null))).toBe(1000);
    expect(retryDelay(3, busy(null))).toBe(8000);
    expect(retryDelay(0, busy(600))).toBe(30_000);
    vi.spyOn(Math, "random").mockReturnValue(0.999);
    expect(retryDelay(0, busy(4))).toBeLessThanOrEqual(5000);
    vi.restoreAllMocks();
  });

  it("RETRY-02 never retries a rate limit or an auth failure, retries a busy server at most twice", () => {
    const retry = createQueryClient().getDefaultOptions().queries!.retry as (failures: number, error: unknown) => boolean;
    expect(retry(0, limited)).toBe(false);
    expect(retry(0, new ApiError({ kind: "session_expired", status: 401, code: "", retryAfterSeconds: null }))).toBe(false);
    expect(retry(0, busy(2))).toBe(true);
    expect(retry(1, busy(2))).toBe(true);
    expect(retry(2, busy(2))).toBe(false);
    expect(createQueryClient().getDefaultOptions().mutations!.retry).toBe(false); // a POST is never repeated
  });

  it("RETRY-03 a full per-user document queue (429 queue_full) parses its Retry-After and is never retried automatically", () => {
    const full = apiErrorFromBody(429, { type: "about:blank#queue_full", title: "Too Many Requests", status: 429 }, "30");
    expect(full.code).toBe("queue_full");
    expect(full.kind).toBe("rate_limited");
    expect(full.retryAfterSeconds).toBe(30);
    const retry = createQueryClient().getDefaultOptions().queries!.retry as (failures: number, error: unknown) => boolean;
    expect(retry(0, full)).toBe(false);
  });
});
