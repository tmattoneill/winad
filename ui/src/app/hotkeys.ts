// Global keyboard: 1-9 and 0 switch screens, / focuses the query bar, Esc closes the drawer.
// Keys typed into inputs are left alone (except Esc, handled by the input itself).

import { useEffect } from "react";
import { QUERY_INPUT_ID } from "./Header";
import { screenForHotkey } from "./screens";
import { useScope } from "./store";

function typing(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  return target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName);
}

export function handleHotkey(e: KeyboardEvent): boolean {
  if (e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return false;
  const state = useScope.getState();
  if (e.key === "Escape") {
    if (typing(e.target)) return false;
    if (state.drawer.row !== null) {
      state.closeDrawer();
      return true;
    }
    return false;
  }
  if (typing(e.target)) return false;
  if (e.key === "/") {
    const input = document.getElementById(QUERY_INPUT_ID);
    if (input instanceof HTMLInputElement) {
      input.focus();
      input.select();
      return true;
    }
    return false;
  }
  const screen = screenForHotkey(e.key);
  if (screen) {
    state.setScreen(screen.key);
    return true;
  }
  return false;
}

export function useHotkeys(): void {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (handleHotkey(e)) e.preventDefault();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
}
