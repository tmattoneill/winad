// Muted findings (spec section 4): per rule and subject (the finding id "rule:subject"),
// with a reason, stored in this browser's localStorage. Muting hides a finding from the open
// list and the counts; the "muted" toggle shows them again. Storage can be blocked (private
// window, cleared site data): every access is guarded and the screen works without it.

import { useCallback, useSyncExternalStore } from "react";

export const MUTES_KEY = "winad.brief.mutes.v1";

export interface Mute {
  id: string; // rule:subject
  rule: string;
  subject: string;
  reason: string;
  at: number; // epoch ms
}

export type Mutes = Record<string, Mute>;

function storage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

function valid(m: unknown): m is Mute {
  if (!m || typeof m !== "object") return false;
  const x = m as Record<string, unknown>;
  return typeof x.id === "string" && typeof x.rule === "string" && typeof x.subject === "string";
}

export function loadMutes(store: Storage | null = storage()): Mutes {
  try {
    const raw = store?.getItem(MUTES_KEY);
    if (!raw) return {};
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return {};
    const out: Mutes = {};
    for (const m of Object.values(parsed as Record<string, unknown>)) {
      if (valid(m)) out[m.id] = { ...m, reason: typeof m.reason === "string" ? m.reason : "" };
    }
    return out;
  } catch {
    return {};
  }
}

export function saveMutes(mutes: Mutes, store: Storage | null = storage()): boolean {
  try {
    if (!store) return false;
    store.setItem(MUTES_KEY, JSON.stringify(mutes));
    return true;
  } catch {
    return false;
  }
}

export function addMute(
  mutes: Mutes,
  finding: { id: string; rule: string; subject: string },
  reason: string,
  now: number = Date.now(),
): Mutes {
  return {
    ...mutes,
    [finding.id]: { id: finding.id, rule: finding.rule, subject: finding.subject, reason: reason.trim(), at: now },
  };
}

export function removeMute(mutes: Mutes, id: string): Mutes {
  const next = { ...mutes };
  delete next[id];
  return next;
}

// A tiny external store so every component (and other tabs, via the storage event) sees
// the same mutes.
let current: Mutes | null = null;
const listeners = new Set<() => void>();

function snapshot(): Mutes {
  if (current === null) current = loadMutes();
  return current;
}

function emit(next: Mutes): void {
  current = next;
  saveMutes(next);
  for (const l of listeners) l();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  const onStorage = (e: StorageEvent) => {
    if (e.key === MUTES_KEY) {
      current = loadMutes();
      listener();
    }
  };
  window.addEventListener("storage", onStorage);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", onStorage);
  };
}

/** For tests: forget the cached copy so the next read comes from storage. */
export function resetMutesCache(): void {
  current = null;
}

export function useMutes() {
  const mutes = useSyncExternalStore(subscribe, snapshot, snapshot);
  const mute = useCallback(
    (finding: { id: string; rule: string; subject: string }, reason: string) => emit(addMute(snapshot(), finding, reason)),
    [],
  );
  const unmute = useCallback((id: string) => emit(removeMute(snapshot(), id)), []);
  return { mutes, mute, unmute };
}
