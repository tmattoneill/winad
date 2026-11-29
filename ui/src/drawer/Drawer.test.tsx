import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { RequestDetail } from "../api/core";
import { fmtMoney } from "../components/format";
import { useScope } from "../app/store";
import Drawer from "./Drawer";

const initial = useScope.getState();

const detail = {
  request: {
    id: 7, session_id: 1, run_id: 1, request_id: "r", seq: 0, hop: 0, kind: "http", wall_time: 1, method: "POST",
    url: "https://pbs.example.com/openrtb2/auction?x=1", host: "pbs.example.com", path: "/openrtb2/auction?x=1",
    resource_type: "Fetch", vendor: "Prebid Server", category: "prebid_server", status: 200, status_text: "OK",
    mime_type: "application/json", duration_ms: 120, encoded_data_length: 500, outcome: "finished", canceled: false,
    error_text: null, ad_context: true, partial: false, from_disk_cache: false, from_memory_cache: false, failed: false,
    cdp_session_id: null, frame_id: null, document_url: null, timing: null, initiator: null, security: null,
    cors_error: null, protocol: "h2", remote_ip: null, remote_port: null, data_length: 900, blocked_reason: null,
    redirect_url: null, has_post_data: true, request_body_size: 10, start_ts: 1, response_ts: 1.1, end_ts: 1.12,
  },
  target: null,
  headers: { request: { main: { headers: { "content-type": "application/json" }, extra: null } }, response: {} },
  bodies: {
    request: null,
    response: {
      mime_type: "text/html", size: 40, sha256: null, blob_sha256: null, truncated: false, error: null,
      is_image: false, encoding: "text", text: "<script>alert(1)</script>", base64: null, clipped: false,
    },
  },
  parsed: [{ parser: "bid_response", version: 1, data: { bids: [] } }],
  console: [],
  redirects: [],
  websocket_frames: null,
} as unknown as RequestDetail;

beforeEach(() => {
  useScope.setState(initial, true);
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(detail), { status: 200 })));
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <Drawer />
    </QueryClientProvider>,
  );
}

describe("Drawer", () => {
  it("is closed until a request is opened, then shows it", async () => {
    const { container } = mount();
    expect(container.querySelector("aside")).toBeNull();
    act(() => useScope.getState().openRequest(7));
    expect(await screen.findByText("pbs.example.com")).toBeTruthy();
    expect(screen.getByText("content-type")).toBeTruthy();
  });

  it("shows the response as text and the parser output", async () => {
    const { container } = mount();
    act(() => useScope.getState().openRequest(7));
    await screen.findByText("pbs.example.com");
    fireEvent.click(screen.getByRole("tab", { name: "Response" }));
    expect(container.querySelector("script")).toBeNull();
    expect(screen.getByText("<script>alert(1)</script>")).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: /Parsed/ }));
    expect(screen.getByText("bid_response")).toBeTruthy();
  });

  it("closes from its button", async () => {
    const { container } = mount();
    act(() => useScope.getState().openRequest(7));
    await screen.findByText("pbs.example.com");
    fireEvent.click(screen.getByTitle("Close (Esc)"));
    expect(container.querySelector("aside")).toBeNull();
  });
});

describe("fmtMoney", () => {
  it("keeps small observed values readable", () => {
    expect(fmtMoney(0.000391, "USD")).toBe("$0.00039");
    expect(fmtMoney(0.094, "USD")).toBe("$0.094");
    expect(fmtMoney(1.84, "EUR")).toBe("€1.84");
    expect(fmtMoney(0.5, "SEK")).toBe("0.500 SEK");
    expect(fmtMoney(0.0012345, "USD")).toBe("$0.0012");
    expect(fmtMoney(0.0000012, "USD")).toBe("$0.0000012");
    expect(fmtMoney(0.0099, null)).toBe("0.0099");
    expect(fmtMoney(0, "USD")).toBe("$0.000");
  });
});
