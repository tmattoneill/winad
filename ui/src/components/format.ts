// Number and time formatting shared by every screen (spec section 7: fixed decimals,
// thousands separators, durations in ms below 10 s).

const int = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });

export function fmtInt(n: number | null | undefined): string {
  return n === null || n === undefined ? "–" : int.format(n);
}

/** 6214 -> "6.2k", 1_250_000 -> "1.3M". */
export function fmtCompact(n: number | null | undefined): string {
  if (n === null || n === undefined) return "–";
  if (Math.abs(n) >= 1e6) return `${(n / 1e6).toFixed(1)}M`;
  if (Math.abs(n) >= 1e4) return `${Math.round(n / 1e3)}k`;
  if (Math.abs(n) >= 1e3) return `${(n / 1e3).toFixed(1)}k`;
  return String(n);
}

export function fmtPct(n: number | null | undefined, digits = 0): string {
  return n === null || n === undefined ? "–" : `${n.toFixed(digits)}%`;
}

/** Milliseconds: "840 ms" below 10 s, "12.4 s" above. */
export function fmtMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "–";
  if (ms < 10_000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(1)} s`;
}

export function fmtBytes(n: number | null | undefined): string {
  if (n === null || n === undefined) return "–";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

/** Seconds as hh:mm:ss. */
export function fmtDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "–";
  const s = Math.max(0, Math.floor(seconds));
  const pad = (v: number) => String(v).padStart(2, "0");
  return `${pad(Math.floor(s / 3600))}:${pad(Math.floor((s % 3600) / 60))}:${pad(s % 60)}`;
}

/** Wall-clock time (epoch seconds) as local HH:MM:SS. */
export function fmtClock(epochSeconds: number | null | undefined, withSeconds = true): string {
  if (epochSeconds === null || epochSeconds === undefined) return "–";
  const d = new Date(epochSeconds * 1000);
  const pad = (v: number) => String(v).padStart(2, "0");
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  return withSeconds ? `${hm}:${pad(d.getSeconds())}` : hm;
}

/** Offset from a start time, as m:ss.s ("2:05.3"). */
export function fmtOffset(t: number | null | undefined, start: number | null | undefined): string {
  if (t === null || t === undefined || start === null || start === undefined) return "–";
  const s = Math.max(0, t - start);
  const m = Math.floor(s / 60);
  return `${m}:${(s - m * 60).toFixed(1).padStart(4, "0")}`;
}

const SYMBOLS: Record<string, string> = { USD: "$", EUR: "€", GBP: "£" };

/** Decimals for a money amount: 0 from 100, 2 from 1, 3 from 0.01, and below a cent enough
 * for two significant figures ($0.00039, $0.0000012), so small values never round to zero. */
export function moneyDigits(value: number): number {
  const a = Math.abs(value);
  if (a >= 100) return 0;
  if (a >= 1) return 2;
  if (a >= 0.01 || a === 0 || !Number.isFinite(a)) return 3;
  return Math.min(10, Math.ceil(-Math.log10(a)) + 1);
}

/** A money amount with its currency ("$0.094", "0.094 SEK", "$0.00039"); decimals adapt to
 * size (moneyDigits). With no currency, just the number (for columns with $ in the header). */
export function fmtMoney(value: number | null | undefined, currency: string | null | undefined): string {
  if (value === null || value === undefined) return "–";
  const text = value.toFixed(moneyDigits(value));
  const symbol = currency ? SYMBOLS[currency.toUpperCase()] : undefined;
  if (symbol) return `${symbol}${text}`;
  return currency ? `${text} ${currency}` : text;
}
