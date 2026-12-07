import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RETRY_BASE_MS, RETRY_MAX_MS, retryDelay, useLiveStream } from "./useLiveStream";

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSED = 2;
  readyState = 0;
  url: string;
  listeners: Record<string, ((e: MessageEvent<string>) => void)[]> = {};
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  addEventListener(name: string, fn: (e: MessageEvent<string>) => void) {
    (this.listeners[name] ??= []).push(fn);
  }

  close() {
    this.closed = true;
    this.readyState = 2;
  }

  /** The browser's own failure: it gave up (an HTTP error) or is about to retry (a network error). */
  fail(readyState: 0 | 2) {
    this.readyState = readyState;
    this.onerror?.();
  }

  send(name: string, data: unknown) {
    for (const fn of this.listeners[name] ?? []) fn({ data: JSON.stringify(data) } as MessageEvent<string>);
  }
}

const HELLO = {
  source: "bus",
  live: true,
  interval: 1,
  query: { q: "", terms: [], errors: [] },
  session: { id: 3, label: null, profile: "medal", started_at: 1, ended_at: null, end_reason: null, live: true },
};

let probe: { status: number; body?: unknown } | "network";
let probes: string[];

beforeEach(() => {
  vi.useFakeTimers();
  FakeEventSource.instances = [];
  probes = [];
  probe = { status: 200, body: { session: { live: true } } };
  vi.stubGlobal("EventSource", FakeEventSource);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      probes.push(url);
      if (probe === "network") throw new TypeError("Failed to fetch");
      return new Response(JSON.stringify(probe.body ?? { error: "x", message: "the server says no" }), { status: probe.status });
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

/** Let the failure probe settle, then run timers up to `ms` further. */
async function pass(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

function mount() {
  return renderHook(() => useLiveStream(3, ""));
}

describe("retryDelay", () => {
  it("doubles from two seconds and stops at thirty", () => {
    expect([0, 1, 2, 3, 4, 5, 9].map(retryDelay)).toEqual([2000, 4000, 8000, 16000, 30000, 30000, 30000]);
    expect(RETRY_BASE_MS).toBe(2000);
    expect(RETRY_MAX_MS).toBe(30000);
  });
});

describe("useLiveStream retries", () => {
  it("backs off between attempts when the server is unreachable or failing", async () => {
    probe = "network";
    mount();
    expect(FakeEventSource.instances).toHaveLength(1);
    act(() => FakeEventSource.instances[0]!.fail(0));
    await pass(1999);
    expect(FakeEventSource.instances).toHaveLength(1);
    await pass(1);
    expect(FakeEventSource.instances).toHaveLength(2);

    act(() => FakeEventSource.instances[1]!.fail(2));
    await pass(3999);
    expect(FakeEventSource.instances).toHaveLength(2);
    await pass(1);
    expect(FakeEventSource.instances).toHaveLength(3);

    act(() => FakeEventSource.instances[2]!.fail(2));
    await pass(8000);
    expect(FakeEventSource.instances).toHaveLength(4);
  });

  it("starts over at two seconds once a stream says hello", async () => {
    probe = { status: 500 };
    mount();
    act(() => FakeEventSource.instances[0]!.fail(2));
    await pass(2000);
    act(() => FakeEventSource.instances[1]!.fail(2));
    await pass(4000);
    expect(FakeEventSource.instances).toHaveLength(3);
    act(() => FakeEventSource.instances[2]!.send("hello", HELLO));
    act(() => FakeEventSource.instances[2]!.fail(2));
    await pass(2000);
    expect(FakeEventSource.instances).toHaveLength(4);
  });

  it.each([401, 403, 404])("stops on a %i with a message, and Retry opens the stream again", async (status) => {
    probe = { status };
    const { result } = mount();
    act(() => FakeEventSource.instances[0]!.fail(2));
    await pass(0);
    expect(result.current[0].failure).toMatchObject({ status });
    expect(result.current[0].failure?.message).toBeTruthy();
    expect(result.current[0].connection).toBe("closed");

    await pass(120_000);
    expect(FakeEventSource.instances).toHaveLength(1); // no more attempts

    probe = { status: 200, body: { session: { live: true } } };
    act(() => result.current[2]());
    expect(FakeEventSource.instances).toHaveLength(2);
    expect(result.current[0].failure).toBeNull();
  });

  it("treats a 5xx from the probe as temporary", async () => {
    probe = { status: 503 };
    const { result } = mount();
    act(() => FakeEventSource.instances[0]!.fail(2));
    await pass(2000);
    expect(result.current[0].failure).toBeNull();
    expect(FakeEventSource.instances).toHaveLength(2);
  });

  it("does not retry once the stream has ended", async () => {
    mount();
    act(() => FakeEventSource.instances[0]!.send("end", { session_id: 3, reason: "stopped" }));
    act(() => FakeEventSource.instances[0]!.fail(2));
    await pass(60_000);
    expect(FakeEventSource.instances).toHaveLength(1);
  });

  it("does not retry after the screen has left", async () => {
    const { unmount } = mount();
    act(() => FakeEventSource.instances[0]!.fail(2));
    unmount();
    await pass(60_000);
    expect(FakeEventSource.instances).toHaveLength(1);
  });
});
