// The app shell: header (scope + query bar), numbered nav, active screen, request drawer,
// footer ticker. Mounted inside a HashRouter and a QueryClientProvider (main.tsx).

import { useEffect } from "react";
import { useNavigate } from "react-router-dom";
import { useSessions } from "../api/core";
import EmptyState from "../components/EmptyState";
import ErrorState from "../components/ErrorState";
import Drawer from "../drawer/Drawer";
import Admin from "../screens/admin/Admin";
import CaptureControl from "../screens/live/CaptureControl";
import ErrorBoundary from "./ErrorBoundary";
import Header from "./Header";
import Nav from "./Nav";
import Ticker from "./Ticker";
import { useRefreshAfterCapture } from "./freshness";
import { useHotkeys } from "./hotkeys";
import { buildLocation } from "./route";
import { findScreen } from "./screens";
import { routeOf, useScope } from "./store";
import { useUrlSync } from "./urlSync";

/** `#/s/latest/...` (or no session) becomes the newest session id, replacing the history
 * entry, so a copied URL keeps pointing at the same session. */
function useResolveLatest(): void {
  const navigate = useNavigate();
  const session = useScope((s) => s.session);
  const admin = useScope((s) => s.admin);
  const sessions = useSessions();
  const newest = sessions.data?.[0]?.id;
  useEffect(() => {
    if (admin) return; // the Admin panel's URL carries no session; keep it
    if ((session === null || session === "latest") && newest !== undefined) {
      navigate(buildLocation({ ...routeOf(useScope.getState()), session: newest }), { replace: true });
    }
  }, [session, newest, navigate, admin]);
}

function Screen() {
  const screen = useScope((s) => s.screen);
  const session = useScope((s) => s.session);
  const admin = useScope((s) => s.admin);
  const sessions = useSessions();
  // The Admin panel edits config files: it works before any session exists.
  if (admin) return <Admin />;
  if (sessions.isError) return <ErrorState error={sessions.error} onRetry={() => void sessions.refetch()} />;
  if (sessions.data && sessions.data.length === 0) {
    return (
      <EmptyState title="No sessions yet">
        Nothing has been captured. Start a capture here, or run <span className="mono">winad capture</span> in a
        terminal; this page picks the session up by itself.
        <div className="empty-capture">
          <CaptureControl />
        </div>
      </EmptyState>
    );
  }
  if (session === null || session === "latest") return <EmptyState title="Loading…" />;
  const def = findScreen(screen);
  if (!def) return <EmptyState title={`No screen called "${screen}"`}>Use the numbered list on the left.</EmptyState>;
  if (!def.component) {
    return <EmptyState title={`${def.label} is UI Phase II`}>The request list (debug) shows every request meanwhile.</EmptyState>;
  }
  const Component = def.component;
  return <Component />;
}

/** The active screen, with its own error boundary: a screen that fails on odd data leaves the
 * header and nav working, and gets another try when the user moves to a different screen or
 * session. */
function ScreenFrame() {
  const screen = useScope((s) => s.screen);
  const session = useScope((s) => s.session);
  const admin = useScope((s) => s.admin);
  return (
    <ErrorBoundary scope="screen" resetKeys={[screen, session, admin]}>
      <Screen />
    </ErrorBoundary>
  );
}

export default function App() {
  useUrlSync();
  useHotkeys();
  useResolveLatest();
  useRefreshAfterCapture();
  return (
    <div className="shell">
      <Header />
      <Nav />
      <main className="shell-main">
        <ScreenFrame />
      </main>
      <Drawer />
      <Ticker />
    </div>
  );
}
