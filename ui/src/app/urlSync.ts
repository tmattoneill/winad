// Keeps the Zustand scope and the hash URL in step, both ways. The URL wins on navigation
// (back/forward, pasted links); store changes (screen keys, query bar, session picker) push
// a new history entry so back and forward work. Moving between auctions (only `a` changes)
// replaces the entry instead, so j / k through a list does not flood the history.

import { useEffect, useRef } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { buildLocation, parseLocation } from "./route";
import { routeOf, useScope } from "./store";

export function useUrlSync(): void {
  const location = useLocation();
  const navigate = useNavigate();
  const current = useRef<string>("");

  useEffect(() => {
    const route = parseLocation(location.pathname, location.search);
    current.current = buildLocation(route);
    useScope.getState().setRoute(route);
  }, [location.pathname, location.search]);

  useEffect(
    () =>
      useScope.subscribe((state, prev) => {
        const route = routeOf(state);
        const before = routeOf(prev);
        const next = buildLocation(route);
        if (next === buildLocation(before) || next === current.current) return;
        const onlyAuction = buildLocation({ ...before, auction: route.auction }) === next;
        current.current = next;
        navigate(next, onlyAuction ? { replace: true } : undefined);
      }),
    [navigate],
  );
}
