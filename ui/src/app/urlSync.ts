// Keeps the Zustand scope and the hash URL in step, both ways. The URL wins on navigation
// (back/forward, pasted links); store changes (screen keys, query bar, session picker) push
// a new history entry so back and forward work.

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
        const next = buildLocation(routeOf(state));
        if (next === buildLocation(routeOf(prev)) || next === current.current) return;
        current.current = next;
        navigate(next);
      }),
    [navigate],
  );
}
