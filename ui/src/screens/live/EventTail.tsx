// The raw event tail: newest at the bottom, follows new lines unless the user scrolled up.

import { useEffect, useRef } from "react";
import { fmtMoney } from "../../components/format";
import { followsBidder } from "./reducer";
import { TAG_TONE, type TailLine } from "./tags";

function clock(t: number | null): string {
  if (t === null) return "--:--:--.---";
  const d = new Date(t * 1000);
  const pad = (v: number, n = 2) => String(v).padStart(n, "0");
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}.${pad(d.getMilliseconds(), 3)}`;
}

export interface EventTailProps {
  lines: TailLine[];
  followed: string | null;
  onOpen: (line: TailLine) => void;
  tall?: boolean;
}

export default function EventTail({ lines, followed, onOpen, tall }: EventTailProps) {
  const ref = useRef<HTMLDivElement>(null);
  const stick = useRef(true);

  useEffect(() => {
    const el = ref.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [lines]);

  return (
    <div
      ref={ref}
      className={`tail${tall ? " tall" : ""}`}
      role="log"
      aria-label="Event tail"
      onScroll={(e) => {
        const el = e.currentTarget;
        stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
      }}
    >
      {lines.length === 0 && <div className="live-empty dim">No events yet.</div>}
      {lines.map((l) => {
        const hot = followsBidder(l, followed);
        return (
          <div
            key={l.key}
            className={`tail-line${hot ? " hot" : ""}${followed && !hot ? " faded" : ""}${l.row !== null ? " openable" : ""}`}
            onClick={l.row !== null ? () => onOpen(l) : undefined}
            title={l.row !== null ? "Open the request" : undefined}
          >
            <span className="tail-time">{clock(l.t)}</span>
            <span className={`tail-tag ${TAG_TONE[l.tag]}`}>{l.tag}</span>
            <span className="tail-who">{l.who}</span>
            <span className="tail-where">{l.where}</span>
            <span className="tail-cpm">{l.cpm !== null ? fmtMoney(l.cpm, l.currency) : ""}</span>
            <span className="tail-ms">{l.ms !== null ? `${Math.round(l.ms).toLocaleString("en-US")} ms` : ""}</span>
            <span className="tail-detail" title={l.cut ?? undefined}>
              {l.cut !== null && <span className="tail-cut warn">▲ cut </span>}
              {l.detail}
            </span>
          </div>
        );
      })}
    </div>
  );
}
