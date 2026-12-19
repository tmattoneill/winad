import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ErrorBoundary from "./ErrorBoundary";

let broken = true;

function Fragile() {
  if (broken) throw new Error("bad data in the table");
  return <div>all good</div>;
}

beforeEach(() => {
  broken = true;
  // React logs a caught render error; keep the test output clean.
  vi.spyOn(console, "error").mockImplementation(() => undefined);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("ErrorBoundary", () => {
  it("shows what failed with a reload action instead of a blank page", () => {
    const onReload = vi.fn();
    render(
      <ErrorBoundary onReload={onReload}>
        <Fragile />
      </ErrorBoundary>,
    );
    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain("YieldScope hit an error");
    expect(alert.textContent).toContain("bad data in the table");
    fireEvent.click(screen.getByRole("button", { name: "Reload" }));
    expect(onReload).toHaveBeenCalledTimes(1);
  });

  it("offers to clear the address, which can be the cause", () => {
    const onReload = vi.fn();
    window.location.hash = "#/s/5/brief?q=x";
    render(
      <ErrorBoundary onReload={onReload}>
        <Fragile />
      </ErrorBoundary>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Start over" }));
    expect(window.location.hash).toBe("");
    expect(onReload).toHaveBeenCalledTimes(1);
  });

  it("renders its children when nothing fails", () => {
    broken = false;
    render(
      <ErrorBoundary>
        <Fragile />
      </ErrorBoundary>,
    );
    expect(screen.getByText("all good")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("tries again when the user moves on (resetKeys change) or asks to", () => {
    const { rerender } = render(
      <ErrorBoundary resetKeys={["brief"]}>
        <Fragile />
      </ErrorBoundary>,
    );
    expect(screen.getByRole("alert")).toBeTruthy();
    broken = false;
    rerender(
      <ErrorBoundary resetKeys={["brief"]}>
        <Fragile />
      </ErrorBoundary>,
    );
    expect(screen.getByRole("alert")).toBeTruthy(); // same keys: stays on the error
    rerender(
      <ErrorBoundary resetKeys={["console"]}>
        <Fragile />
      </ErrorBoundary>,
    );
    expect(screen.getByText("all good")).toBeTruthy();

    broken = true;
    cleanup();
    render(
      <ErrorBoundary scope="screen">
        <Fragile />
      </ErrorBoundary>,
    );
    broken = false;
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(screen.getByText("all good")).toBeTruthy();
  });
});
