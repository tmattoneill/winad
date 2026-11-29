// CDP ResourceTiming -> DevTools-style phases. Offsets are ms from timing.requestTime;
// -1 means the phase did not happen (reused connection, cache, ...).

import type { ResourceTiming } from "../api/core";

export interface Phase {
  name: string;
  start: number; // ms from the request start
  ms: number;
}

function valid(v: number | undefined): v is number {
  return typeof v === "number" && v >= 0;
}

export function timingPhases(t: ResourceTiming | null | undefined, totalMs: number | null | undefined): Phase[] {
  if (!t) return [];
  const out: Phase[] = [];
  const add = (name: string, a: number | undefined, b: number | undefined) => {
    if (valid(a) && valid(b) && b >= a) out.push({ name, start: a, ms: b - a });
  };
  const firstNet = [t.dnsStart, t.connectStart, t.sendStart].find(valid);
  if (valid(firstNet) && firstNet > 0) out.push({ name: "Queued / stalled", start: 0, ms: firstNet });
  add("DNS", t.dnsStart, t.dnsEnd);
  if (valid(t.connectStart) && valid(t.connectEnd)) {
    const sslStart = valid(t.sslStart) ? t.sslStart : t.connectEnd;
    add("Connect", t.connectStart, sslStart);
    add("TLS", t.sslStart, t.sslEnd);
  }
  add("Send", t.sendStart, t.sendEnd);
  add("Waiting (TTFB)", t.sendEnd, t.receiveHeadersEnd);
  if (valid(t.receiveHeadersEnd) && typeof totalMs === "number" && totalMs > t.receiveHeadersEnd) {
    out.push({ name: "Download", start: t.receiveHeadersEnd, ms: totalMs - t.receiveHeadersEnd });
  }
  return out;
}
