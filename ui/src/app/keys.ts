// Screen-local keyboard helpers. Global keys (1-9, 0, /, Esc) live in ./hotkeys.ts; screens
// add their own letters with useScreenKeys and must not reuse the global ones.

import { useEffect, useRef } from "react";

/** True when a key event belongs to a text field (or a button, for Space and Enter when
 * `key` is given), so screen shortcuts should leave it alone. */
export function typing(target: EventTarget | null, key?: string): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (key !== undefined && target.tagName === "BUTTON") return key === " " || key === "Enter";
  return target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName);
}

/** True when a key event is a plain key a screen may take: no Ctrl, Meta or Alt, not
 * already handled, and not typed into a field. */
export function screenKey(e: KeyboardEvent, opts?: { buttons?: boolean }): boolean {
  if (e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return false;
  return !typing(e.target, opts?.buttons ? e.key : undefined);
}

/** Listen for screen keys on the window while the screen is mounted. The handler returns
 * true when it used the key (the event is then prevented). It always sees the latest
 * render's state, so it needs no dependency list. `buttons`: also let Space and Enter on a
 * focused button through to the button rather than the handler. */
export function useScreenKeys(handler: (e: KeyboardEvent) => boolean | void, opts?: { buttons?: boolean }): void {
  const ref = useRef(handler);
  useEffect(() => {
    ref.current = handler;
  });
  const buttons = opts?.buttons ?? false;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!screenKey(e, { buttons })) return;
      if (ref.current(e) === true) e.preventDefault();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [buttons]);
}
