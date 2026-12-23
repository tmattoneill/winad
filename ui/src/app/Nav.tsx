import { useState, useSyncExternalStore } from "react";
import { fmtCompact } from "../components/format";
import { auctionsTitle, useShellCounts, type ShellCounts } from "./counts";
import { HIDDEN_SCREENS, SCREENS } from "./screens";
import { useScope } from "./store";

/** Count badges on nav items (as in the Brief mock): open critical + warn findings, auctions,
 * console errors. Only counts the shell already has; nothing is fetched for a badge alone. */
function badgeFor(key: string, c: ShellCounts): { text: string; title: string; tone?: string } | null {
  if (key === "brief" && c.critical !== null && c.warn !== null && c.critical + c.warn > 0) {
    return {
      text: fmtCompact(c.critical + c.warn),
      title: `${c.critical} critical, ${c.warn} warn findings`,
      tone: c.critical > 0 ? "crit" : "warn",
    };
  }
  if (key === "auctions" && c.auctions && c.auctions.total > 0) {
    return { text: fmtCompact(c.auctions.total), title: auctionsTitle(c.auctions) };
  }
  if (key === "console" && c.consoleErrors) {
    return { text: fmtCompact(c.consoleErrors), title: `${c.consoleErrors} console errors` };
  }
  return null;
}

const icons: Record<string, string> = {
  brief: "report",
  live: "signal",
  auctions: "auction",
  creatives: "video",
  console: "alert",
  _requests: "inspect",
  admin: "identity",
  rules: "consent",
};

function Icon({ name }: { name: string }) {
  return <i aria-hidden="true" style={{ maskImage: `url(./brand/${icons[name]}.svg)` }} />;
}

function preference(key: string) {
  try { return localStorage.getItem(key); } catch { return null; }
}

function remember(key: string, value: string) {
  try { localStorage.setItem(key, value); } catch { /* Private browsing */ }
}

function watchWidth(update: () => void) {
  window.addEventListener("resize", update);
  return () => window.removeEventListener("resize", update);
}

export default function Nav() {
  const [layout, setLayout] = useState(() => preference("ys.nav"));
  const narrow = useSyncExternalStore(watchWidth, () => window.innerWidth <= 1350);
  const compact = layout === null ? narrow : layout === "compact";
  const [light, setLight] = useState(() => preference("ys.theme") === "light");
  const admin = useScope((s) => s.admin);
  const current = useScope((s) => s.screen);
  const screen = admin ? null : current;
  const setScreen = useScope((s) => s.setScreen);
  const setAdmin = useScope((s) => s.setAdmin);
  const counts = useShellCounts();
  return (

    <nav className={`shell-nav${compact ? " compact" : ""}${light ? " paper" : ""}`} aria-label="Screens">
      <button className="wordmark" title="Toggle sidebar" aria-label="Toggle sidebar"
        aria-expanded={!compact} onClick={() => {
          const next = compact ? "full" : "compact";
          remember("ys.nav", next);
          setLayout(next);
        }}>
        <img src={`./brand/symbol-${light ? "ink" : "reverse"}.svg`} alt="" />
        <span>YieldScope</span>
      </button>
      {[...SCREENS, ...HIDDEN_SCREENS].filter(s => s.component).map(s => {
        const badge = badgeFor(s.key, counts);
        return (
          <button key={s.key} className={`nav-item${screen === s.key ? " active" : ""}`}
            aria-current={screen === s.key ? "page" : undefined}
            aria-label={s.label} title={s.hotkey ? `${s.label} (${s.hotkey})` : s.label}
            onClick={() => setScreen(s.key)}>
            <Icon name={s.key} />
            <span className="label">{s.label}</span>
            {badge && <span className={`badge count ${badge.tone ?? ""}`} title={badge.title}>{badge.text}</span>}
            <span className="key">{s.hotkey}</span>
          </button>
        );
      })}
      <div className="nav-foot">
        <button className="nav-item" title={light ? "Switch to dark theme" : "Switch to light theme"} aria-label="Switch theme"
          onClick={() => {
            remember("ys.theme", light ? "dark" : "light");
            setLight(!light);
          }}>
          <b aria-hidden="true">{light ? "\u263e" : "\u263c"}</b>
          <span>{light ? "Dark" : "Light"} theme</span>
        </button>
        <div>
          <a
            aria-label="Admin" href="#/admin/keys"
            aria-current={admin && admin !== "rules" ? "page" : undefined}
            className={admin && admin !== "rules" ? "ok" : undefined}
            title="API keys, bidder codes, vendor rules, enrichment"
            onClick={(e) => {
              e.preventDefault();
              setAdmin(admin && admin !== "rules" ? admin : "keys");
            }}
          >
            <Icon name="admin" /><span>Admin</span>
          </a>
        </div>
        <div>
          <a
            aria-label="Rules" href="#/admin/rules"
            aria-current={admin === "rules" ? "page" : undefined}
            className={admin === "rules" ? "ok" : undefined}
            title="Vendor rules and ignored hosts (Admin)"
            onClick={(e) => {
              e.preventDefault();
              setAdmin("rules");
            }}
          >
            <Icon name="rules" /><span>Rules</span>
          </a>
        </div>
      </div>
    </nav>
  );
}
