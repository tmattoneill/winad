// Which screens the header's Run choice narrows. Only these screens' API routes take `run`;
// Brief, Live and Creatives (and the Admin panel) always cover every run of the session. The
// header shows "all runs" there, so it never claims a scope the screen does not apply.

import { findScreen } from "./screens";

const RUN_SCOPED_SCREENS: ReadonlySet<string> = new Set(["auctions", "console", "_requests"]);

/** True when the screen's data follows the Run choice. */
export function runAppliesTo(screen: string, admin: boolean): boolean {
  return !admin && RUN_SCOPED_SCREENS.has(screen);
}

/** Why the Run selector is off, for its tooltip. */
export function runIgnoredReason(screen: string, admin: boolean): string {
  const name = admin ? "The Admin panel" : (findScreen(screen)?.label ?? screen);
  return `${name} covers all runs of the session. The run choice narrows Auctions and Console only.`;
}
