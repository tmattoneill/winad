// App-wide state (Zustand): the scope (session, run, screen), the committed query string,
// query feedback for the query bar, and the request drawer. The scope and query are mirrored
// in the URL by useUrlSync (./urlSync.ts); screens read them with `useScope`.
//
// Any screen can open a request in the drawer: `useScope.getState().openRequest(row)` or
// the exported `openRequest(row)`.

import { create } from "zustand";
import type { QueryError, SessionRef } from "../api/core";
import { DEFAULT_SCREEN, type Route } from "./route";

export interface QueryFeedback {
  /** Short text at the right of the query bar, e.g. "1,204 requests". */
  text: string | null;
  /** Terms the server could not apply (unknown fields, bad values). */
  errors: QueryError[];
}

export interface DrawerState {
  row: number | null;
  pinned: boolean;
}

export interface ScopeState extends Route {
  admin: string | null;
  drawer: DrawerState;
  feedback: QueryFeedback;
  setRoute: (route: Route) => void;
  setSession: (session: SessionRef) => void;
  setScreen: (screen: string) => void;
  setRun: (run: number | null) => void;
  setQuery: (q: string) => void;
  /** Select an auction (Auctions screen); kept in the URL as `a`. */
  setAuction: (auction: string | null) => void;
  setFeedback: (feedback: QueryFeedback) => void;
  /** Open the Admin panel on a tab (`#/admin/<tab>`); null leaves it. */
  setAdmin: (tab: string | null) => void;
  openRequest: (row: number) => void;
  closeDrawer: () => void;
  togglePin: () => void;
}

const NO_FEEDBACK: QueryFeedback = { text: null, errors: [] };

export const useScope = create<ScopeState>()((set) => ({
  session: null,
  screen: DEFAULT_SCREEN,
  q: "",
  run: null,
  auction: null,
  admin: null,
  drawer: { row: null, pinned: false },
  feedback: NO_FEEDBACK,
  setRoute: (route) =>
    set((s) => {
      // The Admin panel keeps the session scope (it has none of its own).
      if (route.admin) return { admin: route.admin, drawer: s.drawer.pinned ? s.drawer : { ...s.drawer, row: null } };
      return {
        ...route,
        admin: null,
        // Leaving a screen closes an unpinned drawer.
        drawer: route.screen !== s.screen && !s.drawer.pinned ? { ...s.drawer, row: null } : s.drawer,
        feedback: route.screen !== s.screen || route.q !== s.q ? NO_FEEDBACK : s.feedback,
      };
    }),
  setSession: (session) => set((s) => (s.session === session ? s : { session, run: null, auction: null })),
  setScreen: (screen) =>
    set((s) =>
      s.screen === screen && !s.admin
        ? s
        : {
            screen,
            admin: null,
            auction: null,
            // Each screen has its own filter fields: a query never follows you to another screen.
            q: s.screen === screen ? s.q : "",
            feedback: NO_FEEDBACK,
            drawer: s.drawer.pinned ? s.drawer : { ...s.drawer, row: null },
          },
    ),
  setRun: (run) => set({ run, auction: null }),
  // A new filter starts from the first matching auction again.
  setQuery: (q) => set((s) => (s.q === q ? s : { q, auction: null, feedback: NO_FEEDBACK })),
  setAuction: (auction) => set({ auction }),
  setFeedback: (feedback) => set({ feedback }),
  setAdmin: (admin) => set({ admin }),
  openRequest: (row) => set((s) => ({ drawer: { ...s.drawer, row } })),
  closeDrawer: () => set((s) => ({ drawer: { ...s.drawer, row: null } })),
  togglePin: () => set((s) => ({ drawer: { ...s.drawer, pinned: !s.drawer.pinned } })),
}));

export function openRequest(row: number): void {
  useScope.getState().openRequest(row);
}

export function routeOf(s: Route): Route {
  const route: Route = { session: s.session, screen: s.screen, q: s.q, run: s.run, auction: s.auction };
  if (s.admin) route.admin = s.admin;
  return route;
}
