import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useScope } from "../../app/store";
import CaptureControl from "./CaptureControl";

const initial = useScope.getState();

const running = { state: "running", running: true, session_id: 9, profile: "medal", elapsed_s: 62, messages: [] };
const profiles = { items: [{ name: "medal", display_name: "Medal" }, { name: "chrome", display_name: "Chrome" }] };

let posts: string[] = [];
let confirmSpy: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  posts = [];
  useScope.setState({ ...initial }, true);
  confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        posts.push(url);
        return new Response(JSON.stringify({ state: "ended", running: false, session_id: 9 }), { status: 200 });
      }
      const body = url.startsWith("/api/capture/profiles") ? profiles : running;
      return new Response(JSON.stringify(body), { status: 200 });
    }),
  );
});

afterEach(() => {
  cleanup();
  confirmSpy.mockRestore();
  vi.unstubAllGlobals();
});

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <CaptureControl />
    </QueryClientProvider>,
  );
}

describe("CaptureControl", () => {
  it("asks before it stops a capture, because that closes the app", async () => {
    mount();
    const stop = await screen.findByRole("button", { name: "Stop capture" });
    await screen.findByText(/capturing #9/);
    confirmSpy.mockReturnValueOnce(false);
    fireEvent.click(stop);
    expect(String(confirmSpy.mock.calls[0]?.[0])).toContain("closes Medal");
    expect(posts).toEqual([]); // declined: the capture keeps running
    fireEvent.click(stop);
    await waitFor(() => expect(posts).toEqual(["/api/capture/stop"]));
  });
});
