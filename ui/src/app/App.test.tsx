import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { useScope } from "./store";

const initial = useScope.getState();

// The Brief screen stands in for any screen that fails on odd data.
const brief = vi.hoisted(() => ({ broken: false }));
vi.mock("../screens/brief/Brief", () => ({
  default: function Brief() {
    if (brief.broken) throw new Error("screen blew up");
    return <div>brief screen</div>;
  },
}));

let sessions: { id: number; sites: string[] }[];

beforeEach(() => {
  sessions = [];
  brief.broken = false;
  useScope.setState({ ...initial }, true);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
      if (url.endsWith("/api/sessions")) return json({ items: sessions });
      if (url.includes("capture/status")) return json({ state: "idle", running: false, session_id: null });
      if (url.includes("capture/profiles")) return json({ items: [{ name: "medal", display_name: "Medal" }] });
      return json({ error: "not_found", message: "not part of this test" }, 404);
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function mount(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <App />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

it("adapts the sidebar to resizing until the user chooses a layout", () => {
  const initial = window.innerWidth;
  function resize(width: number) {
    Object.defineProperty(window, "innerWidth", { configurable: true, writable: true, value: width });
    fireEvent(window, new Event("resize"));
  }
  try {
    resize(1440);
    mount("/s/latest/brief");
    const toggle = screen.getByRole("button", { name: "Toggle sidebar" });
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    resize(1280);
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(toggle);
    resize(1440);
    resize(1280);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
  } finally {
    resize(initial);
    localStorage.removeItem("ys.nav");
  }
});

it("remembers the workspace layout and keeps reserved screens out of navigation", () => {
  localStorage.setItem("ys.nav", "full");
  try {
    const app = mount("/s/latest/brief");
    expect(screen.queryByRole("button", { name: "Bidders" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Switch theme" }));
    fireEvent.click(screen.getByRole("button", { name: "Toggle sidebar" }));
    app.unmount();
    mount("/s/latest/brief");
    const nav = screen.getByRole("navigation", { name: "Screens" });
    expect(nav.classList.contains("paper")).toBe(true);
    expect(nav.classList.contains("compact")).toBe(true);
  } finally {
    localStorage.removeItem("ys.nav");
    localStorage.removeItem("ys.theme");
  }
});

describe("with no sessions", () => {
  it("offers to start the first capture, and names the command line way", async () => {
    mount("/s/latest/brief");
    expect(await screen.findByText("No sessions yet")).toBeTruthy();
    const start = await screen.findByRole("button", { name: "Start capture" });
    expect((start as HTMLButtonElement).disabled).toBe(false);
    expect(screen.getByText("winad capture")).toBeTruthy();
  });

  it("shows the screen once a session exists", async () => {
    sessions = [{ id: 4, sites: [] }];
    mount("/s/latest/brief");
    expect(await screen.findByText("brief screen")).toBeTruthy();
    expect(screen.queryByText("No sessions yet")).toBeNull();
  });
});

describe("when a screen fails", () => {
  it("keeps the nav and header, says what broke, and recovers on Try again", async () => {
    sessions = [{ id: 4, sites: [] }];
    brief.broken = true;
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    mount("/s/4/brief");
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("screen blew up");
    expect(screen.getByRole("navigation", { name: "Screens" })).toBeTruthy();
    brief.broken = false;
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.getByText("brief screen")).toBeTruthy());
  });

  it("tries the next screen without a click when the user moves on", async () => {
    sessions = [{ id: 4, sites: [] }];
    brief.broken = true;
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    mount("/s/4/brief");
    await screen.findByRole("alert");
    fireEvent.click(screen.getByRole("button", { name: /Console/ }));
    await waitFor(() => expect(screen.queryByText(/screen blew up/)).toBeNull());
  });
});
