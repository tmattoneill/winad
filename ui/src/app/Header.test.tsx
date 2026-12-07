import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import Header from "./Header";
import { runAppliesTo } from "./runScope";
import { useScope } from "./store";

const initial = useScope.getState();

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, enabled: false } } });
  return render(
    <QueryClientProvider client={client}>
      <Header />
    </QueryClientProvider>,
  );
}

beforeEach(() => useScope.setState({ ...initial, session: 7, screen: "creatives", q: "vendor:LiveRamp is:failed" }, true));
afterEach(() => cleanup());

function mountWithRuns() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, enabled: false } } });
  const run = (id: number) => ({ id, started_at: id, ended_at: null, end_reason: null, app_version: null, browser: null });
  client.setQueryData(["summary", 7], { session: { id: 7, live: false, ended_at: 9, end_reason: null, runs: [run(11), run(12)] } });
  return render(
    <QueryClientProvider client={client}>
      <Header />
    </QueryClientProvider>,
  );
}

describe("run selector", () => {
  const runSelect = () => screen.getByLabelText("Run") as HTMLSelectElement;

  it("narrows Auctions, Console and the request list, so it is live there", () => {
    for (const screenKey of ["auctions", "console", "_requests"]) {
      cleanup();
      useScope.setState({ ...initial, session: 7, screen: screenKey, run: 12 }, true);
      mountWithRuns();
      expect(runSelect().disabled).toBe(false);
      expect(runSelect().value).toBe("12");
    }
  });

  it("says all runs, and why, on screens that ignore it", () => {
    for (const screenKey of ["brief", "creatives", "live"]) {
      cleanup();
      useScope.setState({ ...initial, session: 7, screen: screenKey, run: 12 }, true);
      mountWithRuns();
      const select = runSelect();
      expect(select.disabled).toBe(true);
      expect(select.value).toBe("");
      expect(select.selectedOptions[0]?.textContent).toBe("all runs");
      expect(select.title).toMatch(/covers all runs/);
      expect(select.title).toMatch(/Auctions and Console/);
    }
  });

  it("keeps the chosen run for when the user goes back to a screen that uses it", () => {
    useScope.setState({ ...initial, session: 7, screen: "brief", run: 12 }, true);
    mountWithRuns();
    expect(useScope.getState().run).toBe(12);
    cleanup();
    useScope.getState().setScreen("auctions");
    mountWithRuns();
    expect(runSelect().value).toBe("12");
  });

  it("is off in the Admin panel too", () => {
    useScope.setState({ ...initial, session: 7, screen: "auctions", run: 12, admin: "rules" }, true);
    mountWithRuns();
    expect(runSelect().disabled).toBe(true);
    expect(runSelect().value).toBe("");
  });
});

describe("runAppliesTo", () => {
  it("lists the screens whose routes take a run", () => {
    expect(runAppliesTo("auctions", false)).toBe(true);
    expect(runAppliesTo("console", false)).toBe(true);
    expect(runAppliesTo("brief", false)).toBe(false);
    expect(runAppliesTo("creatives", false)).toBe(false);
    expect(runAppliesTo("live", false)).toBe(false);
    expect(runAppliesTo("auctions", true)).toBe(false);
  });
});

describe("query bar", () => {
  it("clears the filter as soon as the box is emptied, without Enter", () => {
    mount();
    fireEvent.change(screen.getByLabelText("Filter"), { target: { value: "" } });
    expect(useScope.getState().q).toBe("");
  });

  it("has a clear button while a filter is applied", () => {
    mount();
    fireEvent.click(screen.getByRole("button", { name: "Clear filter" }));
    expect(useScope.getState().q).toBe("");
    expect(screen.queryByRole("button", { name: "Clear filter" })).toBeNull();
  });

  it("says Enter applies an edited filter", () => {
    mount();
    expect(screen.queryByText("Enter to apply")).toBeNull();
    fireEvent.change(screen.getByLabelText("Filter"), { target: { value: "kind:image" } });
    expect(screen.getByText("Enter to apply")).toBeTruthy();
    expect(useScope.getState().q).toBe("vendor:LiveRamp is:failed");
  });

  it("drops the filter when the screen changes", () => {
    useScope.getState().setScreen("auctions");
    expect(useScope.getState().q).toBe("");
  });
});
