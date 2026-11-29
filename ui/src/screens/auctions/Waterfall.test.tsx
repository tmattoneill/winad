import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { useScope } from "../../app/store";
import { sampleAuction } from "./fixtures";
import Waterfall from "./Waterfall";

const initial = useScope.getState();

describe("Waterfall", () => {
  beforeEach(() => useScope.setState(initial, true));
  afterEach(() => cleanup());

  it("draws the timeout line and bars at their offsets", () => {
    render(<Waterfall auction={sampleAuction()} />);
    const width = 420; // no ResizeObserver in jsdom: the fallback width
    const line = screen.getByTestId("timeout-line");
    expect(Number(line.getAttribute("x1"))).toBeCloseTo((1500 / 1810) * width, 3);
    const bar = screen.getByTestId("bar-b:pubmatic");
    expect(Number(bar.getAttribute("x"))).toBeCloseTo((10 / 1810) * width, 3);
    expect(Number(bar.getAttribute("width"))).toBeCloseTo((202 / 1810) * width, 3);
    expect(screen.getByTestId("late-b:onetag")).toBeTruthy();
    expect(screen.getByText(/1,500 timeout/)).toBeTruthy();
  });

  it("labels outcomes in words, not colour alone", () => {
    render(<Waterfall auction={sampleAuction()} />);
    expect(screen.getByText(/WON/)).toBeTruthy();
    expect(screen.getByText(/late bid \$2\.10 at 1,720 ms/)).toBeTruthy();
    expect(screen.getByText(/2 seats called, 1 bid/)).toBeTruthy();
    expect(screen.getByText(/rendered 300x250, viewable at \+4,000 ms/)).toBeTruthy();
    expect(screen.getByText(/joined by hb_adid/)).toBeTruthy();
  });

  it("opens a bar's request in the drawer", () => {
    render(<Waterfall auction={sampleAuction()} />);
    fireEvent.click(screen.getByRole("button", { name: "pubmatic" }));
    expect(useScope.getState().drawer.row).toBe(21);
    fireEvent.click(screen.getByTestId("bar-b:rubicon"));
    expect(useScope.getState().drawer.row).toBe(22);
    fireEvent.click(screen.getByRole("button", { name: "Google Ad Manager" }));
    expect(useScope.getState().drawer.row).toBe(40);
  });
});
