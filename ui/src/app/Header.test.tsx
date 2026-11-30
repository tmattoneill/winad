import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import Header from "./Header";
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
