import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import Table from "../components/Table";
import { typing, useScreenKeys } from "./keys";

afterEach(() => cleanup());

function Keys({ onKey, buttons }: { onKey: (e: KeyboardEvent) => boolean; buttons?: boolean }) {
  useScreenKeys(onKey, { buttons });
  return null;
}

function press(key: string, target: EventTarget = document.body, init: KeyboardEventInit = {}) {
  const e = new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true, ...init });
  target.dispatchEvent(e);
  return e;
}

describe("typing", () => {
  it("is true in fields, and for Space/Enter on a button only when a key is given", () => {
    const input = document.createElement("input");
    const button = document.createElement("button");
    expect(typing(input)).toBe(true);
    expect(typing(document.body)).toBe(false);
    expect(typing(button)).toBe(false);
    expect(typing(button, " ")).toBe(true);
    expect(typing(button, "s")).toBe(false);
  });
});

describe("useScreenKeys", () => {
  it("passes plain keys, prevents the ones it used, ignores fields and modifiers", () => {
    const onKey = vi.fn((e: KeyboardEvent) => e.key === "x");
    render(<Keys onKey={onKey} />);
    expect(press("x").defaultPrevented).toBe(true);
    expect(press("y").defaultPrevented).toBe(false);
    expect(press("x", document.body, { ctrlKey: true }).defaultPrevented).toBe(false);
    const input = document.createElement("input");
    document.body.appendChild(input);
    expect(press("x", input).defaultPrevented).toBe(false);
    input.remove();
    expect(onKey).toHaveBeenCalledTimes(2);
  });

  it("leaves Space on a focused button to the button when asked", () => {
    const onKey = vi.fn(() => true);
    render(<Keys onKey={onKey} buttons />);
    const button = document.createElement("button");
    document.body.appendChild(button);
    expect(press(" ", button).defaultPrevented).toBe(false);
    expect(press("s", button).defaultPrevented).toBe(true);
    button.remove();
  });
});

describe("Table columns", () => {
  it("puts className on the col, header and cells, and wrap on cells", () => {
    const { container } = render(
      <Table
        columns={[
          { key: "a", header: "A", className: "col-a", render: (r: { id: number }) => r.id },
          { key: "b", header: "B", wrap: true, mono: true, render: () => "long text" },
        ]}
        rows={[{ id: 1 }]}
        rowKey={(r) => r.id}
      />,
    );
    expect(container.querySelector("col.col-a")).not.toBeNull();
    expect(container.querySelector("th.col-a")).not.toBeNull();
    expect(container.querySelector("td.col-a")).not.toBeNull();
    expect(container.querySelector("td.wrap.mono")).not.toBeNull();
  });
});
