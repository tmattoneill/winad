import { act, cleanup, render } from "@testing-library/react";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { MemoryRouter, useLocation, useNavigate, type NavigateFunction } from "react-router-dom";
import { handleHotkey } from "./hotkeys";
import { useScope } from "./store";
import { useUrlSync } from "./urlSync";

const initial = useScope.getState();
let location = "";
let nav: NavigateFunction | null = null;

function Probe() {
  useUrlSync();
  const loc = useLocation();
  const navigate = useNavigate();
  useEffect(() => {
    nav = navigate;
    location = `${loc.pathname}${loc.search}`;
  });
  return null;
}

function mount(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Probe />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  useScope.setState(initial, true);
});

afterEach(() => cleanup());

describe("useUrlSync", () => {
  it("loads the scope from the URL", () => {
    mount("/s/7/console?q=cat%3Assp");
    const s = useScope.getState();
    expect([s.session, s.screen, s.q]).toEqual([7, "console", "cat:ssp"]);
  });

  it("pushes store changes to the URL", () => {
    mount("/s/7/brief");
    act(() => useScope.getState().setQuery("is:failed host:*.rlcdn.com"));
    expect(location).toBe("/s/7/brief?q=is%3Afailed+host%3A*.rlcdn.com");
    act(() => useScope.getState().setScreen("console"));
    // A query belongs to its screen: switching screens drops it.
    expect(location).toBe("/s/7/console");
    act(() => useScope.getState().setSession(9));
    expect(location.startsWith("/s/9/console")).toBe(true);
  });

  it("follows navigation (back and forward, pasted links)", () => {
    mount("/s/7/brief?q=a");
    act(() => useScope.getState().setQuery("b"));
    expect(useScope.getState().q).toBe("b");
    act(() => nav?.(-1));
    expect(useScope.getState().q).toBe("a");
    expect(location).toBe("/s/7/brief?q=a");
  });

  it("keeps the selected auction in the URL, replacing history while moving between auctions", () => {
    mount("/s/5/auctions?a=A1");
    expect(useScope.getState().auction).toBe("A1");
    act(() => useScope.getState().setAuction("A2"));
    expect(location).toBe("/s/5/auctions?a=A2");
    act(() => useScope.getState().setAuction("A3"));
    act(() => nav?.(-1)); // replaced, so back leaves the screen's entry: nothing before it
    expect(location).toBe("/s/5/auctions?a=A3");
    act(() => useScope.getState().setScreen("brief"));
    expect(location).toBe("/s/5/brief");
    act(() => nav?.(-1));
    expect(useScope.getState().auction).toBe("A3");
  });

  it("closes an unpinned drawer when the screen changes, keeps a pinned one", () => {
    mount("/s/7/brief");
    act(() => useScope.getState().openRequest(42));
    act(() => useScope.getState().setScreen("live"));
    expect(useScope.getState().drawer.row).toBeNull();
    act(() => {
      useScope.getState().openRequest(42);
      useScope.getState().togglePin();
      useScope.getState().setScreen("console");
    });
    expect(useScope.getState().drawer.row).toBe(42);
  });
});

describe("hotkeys", () => {
  const key = (k: string, target: EventTarget = document.body) => {
    const e = new KeyboardEvent("keydown", { key: k });
    Object.defineProperty(e, "target", { value: target });
    return handleHotkey(e);
  };

  it("switches Phase I screens by number and ignores Phase II ones", () => {
    mount("/s/1/brief");
    act(() => {
      key("0");
    });
    expect(useScope.getState().screen).toBe("console");
    expect(key("4")).toBe(false); // Bidders is Phase II
    expect(useScope.getState().screen).toBe("console");
  });

  it("Esc closes the drawer; keys in inputs are left alone", () => {
    mount("/s/1/brief");
    act(() => useScope.getState().openRequest(5));
    const input = document.createElement("input");
    expect(key("2", input)).toBe(false);
    act(() => {
      key("Escape");
    });
    expect(useScope.getState().drawer.row).toBeNull();
  });
});
