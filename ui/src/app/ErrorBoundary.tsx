// Catches a render error so the page never goes blank. The top-level boundary (main.tsx) covers
// the whole app, including the router and the data providers. A second one wraps the active
// screen (App.tsx), so a screen that chokes on odd data leaves the header and nav usable.
// It uses no router, store or query hooks: those may be what broke.

import { Component, type ReactNode } from "react";
import "../components/components.css";

interface Props {
  children: ReactNode;
  /** "app" covers everything; "screen" covers one screen and offers "Try again". */
  scope?: "app" | "screen";
  /** The boundary tries its children again when any of these change (the user moved on). */
  resetKeys?: readonly unknown[];
  /** Reload the page. Replaceable in tests; jsdom cannot navigate. */
  onReload?: () => void;
}

interface State {
  error: Error | null;
}

function sameKeys(a: readonly unknown[] = [], b: readonly unknown[] = []): boolean {
  return a.length === b.length && a.every((value, i) => Object.is(value, b[i]));
}

function reloadPage(): void {
  window.location.reload();
}

export default class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: unknown): State {
    return { error: error instanceof Error ? error : new Error(String(error)) };
  }

  componentDidUpdate(prev: Props): void {
    if (this.state.error && !sameKeys(prev.resetKeys, this.props.resetKeys)) this.setState({ error: null });
  }

  private reload = (): void => (this.props.onReload ?? reloadPage)();

  /** A bad address can be the cause, so reloading it would fail again: drop it first. */
  private startOver = (): void => {
    window.location.hash = "";
    this.reload();
  };

  render(): ReactNode {
    const { error } = this.state;
    if (!error) return this.props.children;
    const screen = this.props.scope === "screen";
    return (
      <div className="empty error" role="alert">
        <div className="empty-title">
          <span className="crit">●</span> YieldScope hit an error{screen ? " on this screen" : ""}
        </div>
        <div className="empty-body mono">{error.message || error.name}</div>
        <div className="empty-body dim">
          Captures are stored on disk and this does not affect them. Reload the page, or start over from the latest session.
        </div>
        <div className="empty-actions">
          {screen && (
            <button type="button" className="btn" onClick={() => this.setState({ error: null })}>
              Try again
            </button>
          )}
          <button type="button" className="btn primary" onClick={this.reload}>
            Reload
          </button>
          <button type="button" className="btn" onClick={this.startOver}>
            Start over
          </button>
        </div>
      </div>
    );
  }
}
