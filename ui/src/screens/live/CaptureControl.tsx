// Start / stop a capture run by this server (POST /api/capture/start | stop). Starting closes
// and relaunches the app with DevTools on, exactly like `winad capture`, so it asks first.
// Stopping closes the app again, so that asks too.

import { useState } from "react";
import { ApiError } from "../../api/client";
import { useCaptureControl, useCaptureStatus, useProfiles } from "../../api/live";
import { fmtDuration } from "../../components/format";
import { useScope } from "../../app/store";

export default function CaptureControl() {
  const status = useCaptureStatus();
  const control = useCaptureControl();
  const setSession = useScope((s) => s.setSession);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [label, setLabel] = useState("");
  const profiles = useProfiles();
  const [profile, setProfile] = useState("medal");
  const appName = profiles.data?.find((p) => p.name === profile)?.display_name ?? profile;
  const s = status.data;
  const state = s?.state ?? "idle";

  const start = async () => {
    const ok = window.confirm(
      profile === "chrome"
        ? "Start a Chrome capture?\n\nYieldScope opens its own Chrome window (your normal Chrome is left alone). Browse there; stop here or close that window to save the session."
        : `Start a capture from the UI?\n\nYieldScope closes ${appName} if it is running and relaunches it with DevTools on. Stop it here to save the session and close ${appName}.`,
    );
    if (!ok) return;
    setBusy(true);
    setError(null);
    try {
      const res = await control.start(profile, label.trim() || null);
      if (res.session_id !== null) setSession(res.session_id);
      if (res.error) setError(res.error);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const stop = async () => {
    // Stopping saves the session and closes the app YieldScope launched, so it asks first, like start.
    const running = s?.profile ?? profile;
    const runningApp = profiles.data?.find((p) => p.name === running)?.display_name ?? running;
    const ok = window.confirm(
      running === "chrome"
        ? `Stop the capture?\n\nYieldScope saves the session and closes the Chrome window it opened.`
        : `Stop the capture?\n\nYieldScope saves the session, then closes ${runningApp}.`,
    );
    if (!ok) return;
    setBusy(true);
    setError(null);
    try {
      await control.stop();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const last = s?.messages?.[s.messages.length - 1]?.text;
  return (
    <div className="capture-control">
      {state === "running" ? (
        <>
          <span className="dim mono" title={last}>
            capturing #{s?.session_id ?? "…"} {fmtDuration(s?.elapsed_s ?? 0)}
          </span>
          <button type="button" className="btn" onClick={stop} disabled={busy}>
            {busy ? "Stopping…" : "Stop capture"}
          </button>
        </>
      ) : state === "analysing" ? (
        <span className="dim mono">analysing #{s?.session_id}…</span>
      ) : (
        <>
          <select
            className="crumb-select"
            aria-label="App to capture"
            value={profile}
            onChange={(e) => setProfile(e.target.value)}
          >
            {(profiles.data ?? [{ name: "medal", display_name: "Medal" }]).map((p) => (
              <option key={p.name} value={p.name}>
                {p.display_name}
              </option>
            ))}
          </select>
          <input
            className="capture-label"
            type="text"
            placeholder="label (optional)"
            value={label}
            aria-label="Capture label"
            onChange={(e) => setLabel(e.target.value)}
          />
          <button type="button" className="btn" onClick={start} disabled={busy || status.isError}>
            {busy ? "Starting…" : "Start capture"}
          </button>
        </>
      )}
      {(error ?? s?.error) && (
        <span className="crit mono" title={error ?? s?.error ?? undefined}>
          ▲ {error ?? s?.error}
        </span>
      )}
    </div>
  );
}
