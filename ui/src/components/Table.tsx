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
}: TableProps<T>) {
  const bodyRef = useRef<HTMLTableSectionElement>(null);
  const selectedIndex = rows.findIndex((r) => rowKey(r) === selectedKey);

  useEffect(() => {
    if (selectedIndex < 0) return;
    const el = bodyRef.current?.children[selectedIndex] as HTMLElement | undefined;
    el?.scrollIntoView?.({ block: "nearest" });
  }, [selectedIndex]);

  const move = (delta: number) => {
    if (!rows.length || !onSelect) return;
    const from = selectedIndex < 0 ? (delta > 0 ? -1 : rows.length) : selectedIndex;
    const next = Math.max(0, Math.min(rows.length - 1, from + delta));
    const row = rows[next];
    if (row !== undefined) onSelect(row);
  };

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.altKey || e.ctrlKey || e.metaKey) return;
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
    <div className="table-wrap" tabIndex={0} onKeyDown={onKeyDown} aria-label={label}>
      <table className="table">
        <colgroup>
          {columns.map((c) => (
            <col key={c.key} style={c.width ? { width: c.width } : undefined} />
          ))}
        </colgroup>
        <thead>
          <tr>
            {columns.map((c) => {
              const active = c.sortKey !== undefined && c.sortKey === sortKey;
              const align = c.align === "right" ? " right" : "";
              if (!c.sortKey || !onSort) {
                return (
                  <th key={c.key} className={align.trim() || undefined} scope="col">
                    {c.header}
                  </th>
                );
              }
              const next = active && !desc ? `-${c.sortKey}` : c.sortKey;
              return (
                <th
                  key={c.key}
                  className={`sortable${align}${active ? " active" : ""}`}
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
                    className={`${c.align === "right" ? "right " : ""}${c.mono ? "mono" : ""}`.trim() || undefined}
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
