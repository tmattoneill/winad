import { ApiError } from "../api/client";
import "./components.css";

/** An error from the API (or anything thrown), with the next step where we know it. */
export default function ErrorState({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  let title = "Something went wrong";
  let detail = error instanceof Error ? error.message : String(error);
  if (error instanceof ApiError) {
    if (error.status === 401) {
      title = "Not signed in to this YieldScope server";
      detail = "Open the link that winad ui printed in the terminal (it carries a one-time token).";
    } else if (error.status === 0) {
      title = "YieldScope server not reachable";
    } else if (error.status === 404) {
      title = "Not found";
    } else if (error.code === "old_schema" || error.code === "no_database") {
      title = "Database not ready";
    }
  }
  return (
    <div className="empty error" role="alert">
      <div className="empty-title">
        <span className="crit">●</span> {title}
      </div>
      <div className="empty-body">{detail}</div>
      {onRetry && (
        <button type="button" className="btn" onClick={onRetry}>
          Retry
        </button>
      )}
    </div>
  );
}
