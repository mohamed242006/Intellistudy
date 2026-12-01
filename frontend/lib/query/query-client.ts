import { QueryClient } from "@tanstack/react-query";
import { ApiError } from "@/lib/api/errors";

/** Never retried by a query: auth failures (the API client refreshes once), missing resources, and rate limits. */
const NO_RETRY = ["session_expired", "unauthorized", "forbidden", "not_found", "rate_limited"];
const MAX_RETRY_DELAY_MS = 30_000;

/**
 * Delay before a query retry: the server's Retry-After when it sent one (503 when busy), otherwise exponential
 * backoff; both with jitter so many browsers that failed together do not retry together (no retry storm).
 */
export function retryDelay(attempt: number, error: unknown): number {
  const asked = error instanceof ApiError && error.retryAfterSeconds !== null ? error.retryAfterSeconds * 1000 : 0;
  const backoff = Math.min(1000 * 2 ** attempt, MAX_RETRY_DELAY_MS);
  const base = Math.min(Math.max(asked, backoff), MAX_RETRY_DELAY_MS);
  return base * (1 + Math.random() * 0.25);
}

export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        refetchOnWindowFocus: false,
        retry: (failures, error) => !(error instanceof ApiError && NO_RETRY.includes(error.kind)) && failures < 2,
        retryDelay,
      },
      mutations: { retry: false },
    },
  });
}
