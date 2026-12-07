import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import Table, { type Column } from "./Table";

afterEach(() => cleanup());

interface Row {
  id: number;
  name: string;
}

const rows: Row[] = [
  { id: 1, name: "one" },
  { id: 2, name: "two" },
  { id: 3, name: "three" },
];
const columns: Column<Row>[] = [{ key: "name", header: "Name", render: (r) => r.name }];

function mount(extra: { onActivate?: (row: Row) => void; onSelect?: (row: Row) => void; footer?: ReactNode } = {}) {
  return render(
    <Table
      columns={columns}
      rows={rows}
      rowKey={(r) => r.id}
      selectedKey={2}
      onSelect={extra.onSelect ?? (() => undefined)}
      onActivate={extra.onActivate}
      footer={extra.footer}
      label="rows"
    />,
  );
}

describe("Table keys", () => {
  it("activates the selected row on Enter and moves with j and k", () => {
    const onActivate = vi.fn();
    const onSelect = vi.fn();
    mount({ onActivate, onSelect });
    const wrap = screen.getByLabelText("rows");
    fireEvent.keyDown(wrap, { key: "Enter" });
    expect(onActivate).toHaveBeenCalledWith(rows[1]);
    fireEvent.keyDown(wrap, { key: "j" });
    expect(onSelect).toHaveBeenLastCalledWith(rows[2]);
    fireEvent.keyDown(wrap, { key: "k" });
    expect(onSelect).toHaveBeenLastCalledWith(rows[0]);
  });

  it("leaves Enter and Space to a button in the footer (Load more)", () => {
    const onActivate = vi.fn();
    mount({ onActivate, footer: <button type="button">Load more</button> });
    const button = screen.getByRole("button", { name: "Load more" });
    for (const key of ["Enter", " "]) {
      // fireEvent returns false when a handler called preventDefault, which would stop the
      // browser from turning the key into a click on the button.
      expect(fireEvent.keyDown(button, { key })).toBe(true);
    }
    expect(onActivate).not.toHaveBeenCalled();
  });

  it("does not move the selection while the user types in a field inside the table", () => {
    const onSelect = vi.fn();
    mount({ onSelect, footer: <input aria-label="note" /> });
    const field = screen.getByLabelText("note");
    for (const key of ["j", "k", "ArrowDown", "Enter", "Home"]) {
      expect(fireEvent.keyDown(field, { key })).toBe(true);
    }
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("still handles the arrow keys when a footer button has focus", () => {
    const onSelect = vi.fn();
    mount({ onSelect, footer: <button type="button">Load more</button> });
    const button = screen.getByRole("button", { name: "Load more" });
    expect(fireEvent.keyDown(button, { key: "ArrowDown" })).toBe(false);
    expect(onSelect).toHaveBeenCalledWith(rows[2]);
  });
});
