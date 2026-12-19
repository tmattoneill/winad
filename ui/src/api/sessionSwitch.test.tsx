import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { useConsoleGroups } from "./console";
import { useRequests } from "./core";
import { useCreatives } from "./creatives";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("clears old evidence while the next recording loads", async () => {
  vi.stubGlobal("fetch", async (url: string) => {
    if (url.includes("/sessions/2/")) return new Promise<Response>(() => {});
    return Response.json({ session_id: 1, session: { live: false }, items: [{ id: 1 }] });
  });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  const { result, rerender } = renderHook((session: number) => {
    const requests = useRequests(session, "");
    const groups = useConsoleGroups(session, "", { levels: ["error"], app: true, order: "count", run: null });
    const creatives = useCreatives(session, "none", false);
    return [requests.data, groups.data, creatives.data];
  }, { wrapper, initialProps: 1 });
  await waitFor(() => expect(result.current.every(Boolean)).toBe(true));
  rerender(2);
  expect(result.current).toEqual([undefined, undefined, undefined]);
});
