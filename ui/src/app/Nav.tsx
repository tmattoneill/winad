import { HIDDEN_SCREENS, SCREENS } from "./screens";
import { useScope } from "./store";

export default function Nav() {
  const screen = useScope((s) => s.screen);
  const setScreen = useScope((s) => s.setScreen);
  return (
    <nav className="shell-nav" aria-label="Screens">
      {SCREENS.map((s) => {
        const enabled = s.component !== null;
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
        <div title="UI Phase II">g r Rules</div>
      </div>
    </nav>
  );
}
