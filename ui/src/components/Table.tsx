import { useEffect, useRef, type KeyboardEvent, type ReactNode } from "react";
import "./components.css";

export interface Column<T> {
  key: string;
  header: ReactNode;
  /** CSS width (e.g. "80px", "1fr" is not allowed: use undefined for the flexible column). */
  width?: string;
  align?: "left" | "right";
  mono?: boolean;
  /** Server or client sort key; the header is clickable when set. */
  sortKey?: string;
  title?: (row: T) => string | undefined;
  /** Extra class on the column's header and cells (e.g. to hide it in a narrow panel). */
  className?: string;
  /** Let cell text wrap onto several lines instead of one ellipsised line. */
  wrap?: boolean;
  render: (row: T) => ReactNode;
}

export interface TableProps<T> {
  columns: Column<T>[];
  rows: T[];
  rowKey: (row: T) => string | number;
  /** Current sort, e.g. "time" or "-ms" (descending). */
  sort?: string;
  onSort?: (sort: string) => void;
  selectedKey?: string | number | null;
  onSelect?: (row: T) => void;
  /** Enter or double click (single click also selects). */
  onActivate?: (row: T) => void;
  rowClassName?: (row: T) => string | undefined;
  empty?: ReactNode;
  footer?: ReactNode;
  label?: string;
  /** Keep the selected row visible by scrolling the table (only the table, never the page)
   * when the selection changes. Default true. */
  scrollSelected?: boolean;
}

/** Scroll `wrap` (only) so that `row` is visible below the sticky header. */
export function scrollRowIntoView(wrap: HTMLElement, row: HTMLElement): void {
  const head = wrap.querySelector("thead")?.getBoundingClientRect().height ?? 0;
  const box = wrap.getBoundingClientRect();
  const r = row.getBoundingClientRect();
  if (r.top < box.top + head) wrap.scrollTop -= box.top + head - r.top;
  else if (r.bottom > box.bottom) wrap.scrollTop += r.bottom - box.bottom;
}

function cellClass(c: { align?: "left" | "right"; mono?: boolean; wrap?: boolean; className?: string }): string | undefined {
  const parts = [c.align === "right" ? "right" : "", c.mono ? "mono" : "", c.wrap ? "wrap" : "", c.className ?? ""];
  return parts.filter(Boolean).join(" ") || undefined;
}

/** True when `target` is a control inside the table that needs `key` for itself: a field takes
 * every key (typing `j` must not move the selection), a button or link keeps Enter and Space
 * (the "Load more" button in the footer). The table wrapper itself owns all its keys. */
function controlOwnsKey(target: EventTarget, wrapper: HTMLElement, key: string): boolean {
  if (!(target instanceof HTMLElement) || target === wrapper) return false;
  if (target.closest("input, select, textarea, [contenteditable='true']")) return true;
  return (key === "Enter" || key === " ") && target.closest("button, a[href], [role='button']") !== null;
}

/** Dense table: 24 px rows, sortable headers, keyboard selection (↑ ↓ j k, Home, End,
 * Enter to activate). Virtualisation can come later; screens should page (cursor) instead
 * of rendering tens of thousands of rows. */
export default function Table<T>({
  columns,
  rows,
  rowKey,
  sort,
  onSort,
  selectedKey,
  onSelect,
  onActivate,
  rowClassName,
  empty,
  footer,
  label,
  scrollSelected = true,
}: TableProps<T>) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const bodyRef = useRef<HTMLTableSectionElement>(null);
  const selectedIndex = rows.findIndex((r) => rowKey(r) === selectedKey);

  useEffect(() => {
    if (!scrollSelected || selectedIndex < 0 || !wrapRef.current) return;
    const el = bodyRef.current?.children[selectedIndex];
    if (el instanceof HTMLElement) scrollRowIntoView(wrapRef.current, el);
  }, [scrollSelected, selectedIndex, selectedKey]);

  const move = (delta: number) => {
    if (!rows.length || !onSelect) return;
    const from = selectedIndex < 0 ? (delta > 0 ? -1 : rows.length) : selectedIndex;
    const next = Math.max(0, Math.min(rows.length - 1, from + delta));
    const row = rows[next];
    if (row !== undefined) onSelect(row);
  };

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    if (controlOwnsKey(e.target, e.currentTarget, e.key)) return;
    const keys: Record<string, () => void> = {
      ArrowDown: () => move(1),
      j: () => move(1),
      ArrowUp: () => move(-1),
      k: () => move(-1),
      PageDown: () => move(20),
      PageUp: () => move(-20),
      Home: () => move(-rows.length),
      End: () => move(rows.length),
      Enter: () => {
        const row = rows[selectedIndex];
        if (row !== undefined) onActivate?.(row);
      },
    };
    const action = keys[e.key];
    if (action) {
      e.preventDefault();
      action();
    }
  };

  const sortKey = sort?.replace(/^-/, "");
  const desc = sort?.startsWith("-") ?? false;

  return (
    <div className="table-wrap" ref={wrapRef} tabIndex={0} onKeyDown={onKeyDown} aria-label={label}>
      <table className="table">
        <colgroup>
          {columns.map((c) => (
            <col key={c.key} className={c.className} style={c.width ? { width: c.width } : undefined} />
          ))}
        </colgroup>
        <thead>
          <tr>
            {columns.map((c) => {
              const active = c.sortKey !== undefined && c.sortKey === sortKey;
              const align = c.align === "right" ? " right" : "";
              const extra = c.className ? ` ${c.className}` : "";
              if (!c.sortKey || !onSort) {
                return (
                  <th key={c.key} className={`${align}${extra}`.trim() || undefined} scope="col">
                    {c.header}
                  </th>
                );
              }
              const next = active && !desc ? `-${c.sortKey}` : c.sortKey;
              return (
                <th
                  key={c.key}
                  className={`sortable${align}${extra}${active ? " active" : ""}`}
                  scope="col"
                  aria-sort={active ? (desc ? "descending" : "ascending") : "none"}
                  onClick={() => onSort(next)}
                >
                  {c.header}
                  {active && <span className="sort-mark">{desc ? " ↓" : " ↑"}</span>}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody ref={bodyRef}>
          {rows.map((row) => {
            const key = rowKey(row);
            const selected = key === selectedKey;
            const extra = rowClassName?.(row);
            return (
              <tr
                key={key}
                className={`${selected ? "selected" : ""}${extra ? ` ${extra}` : ""}`.trim() || undefined}
                aria-selected={selected}
                onClick={() => {
                  onSelect?.(row);
                  if (!onSelect) onActivate?.(row);
                }}
                onDoubleClick={() => onActivate?.(row)}
              >
                {columns.map((c) => (
                  <td
                    key={c.key}
                    className={cellClass(c)}
                    title={c.title?.(row)}
                  >
                    {c.render(row)}
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
      {rows.length === 0 && empty}
      {footer}
    </div>
  );
}
