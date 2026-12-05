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

export default function Nav() {
  const admin = useScope((s) => s.admin);
  const current = useScope((s) => s.screen);
  const screen = admin ? null : current;
  const setScreen = useScope((s) => s.setScreen);
  const setAdmin = useScope((s) => s.setAdmin);
  const counts = useShellCounts();
  return (
    <nav className="shell-nav" aria-label="Screens">
      {SCREENS.map((s) => {
        const enabled = s.component !== null;
        const badge = enabled ? badgeFor(s.key, counts) : null;
        return (
          <button
            key={s.key}
            type="button"
            className={`nav-item${screen === s.key ? " active" : ""}${enabled ? "" : " disabled"}`}
            style={{ background: screen === s.key ? undefined : "transparent", border: 0, textAlign: "left" }}
            aria-current={screen === s.key ? "page" : undefined}
            aria-disabled={!enabled}
            title={enabled ? `${s.label} (${s.hotkey})` : `${s.label}: UI Phase II`}
            onClick={() => enabled && setScreen(s.key)}
          >
            <span className="key">{s.hotkey}</span>
            <span className="label">{s.label}</span>
            {!enabled && <span className="badge">II</span>}
            {badge && (
              <span className={`badge count${badge.tone ? ` ${badge.tone}` : ""}`} title={badge.title}>
                {badge.text}
              </span>
            )}
          </button>
        );
      })}
      <div className="nav-foot">
        {HIDDEN_SCREENS.map((s) => (
          <div key={s.key}>
            <a
              href={`#${s.key}`}
              className={screen === s.key ? "ok" : undefined}
              onClick={(e) => {
                e.preventDefault();
                setScreen(s.key);
              }}
            >
              {s.label}
            </a>
          </div>
        ))}
        <div title="UI Phase II">g s Sessions</div>
        <div title="UI Phase II">g c Compare</div>
        <div title="UI Phase II">g h Capture health</div>
        <div>
          <a
            href="#/admin/keys"
            className={admin ? "ok" : undefined}
            title="API keys, bidder codes, vendor rules, enrichment"
            onClick={(e) => {
              e.preventDefault();
              setAdmin(admin && admin !== "rules" ? admin : "keys");
            }}
          >
            Admin
          </a>
        </div>
        <div>
          <a
            href="#/admin/rules"
            className={admin === "rules" ? "ok" : undefined}
            title="Vendor rules and ignored hosts (Admin)"
            onClick={(e) => {
              e.preventDefault();
              setAdmin("rules");
            }}
          >
            Rules
          </a>
        </div>
      </div>
    </nav>
  );
}
