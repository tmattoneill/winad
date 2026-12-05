import { useScope } from "../app/store";

/** "Clear filter" for empty results: says which filter hides the rows and removes it. */
export default function ClearFilter() {
  const q = useScope((s) => s.q);
  const setQuery = useScope((s) => s.setQuery);
  if (!q) return null;
  return (
    <span>
      The filter <code>{q}</code> hides everything here.{" "}
      <button type="button" className="btn" onClick={() => setQuery("")}>
        Clear filter
      </button>
    </span>
  );
}
