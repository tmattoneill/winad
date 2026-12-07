// The app's TanStack Query client. Kept out of main.tsx so tests can build the same one.

import { QueryClient } from "@tanstack/react-query";
import { ApiError } from "./client";

/** Retry a failed fetch twice, unless the server answered with a client error (a retry cannot
 * fix a 4xx). A server that cannot be reached (status 0) is retried: it may be restarting. */
export function shouldRetry(count: number, error: unknown): boolean {
  return !(error instanceof ApiError && error.status >= 400 && error.status < 500) && count < 2;
}

export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 10_000,
        refetchOnWindowFocus: false,
        retry: shouldRetry,
      },
    },
  });
}
