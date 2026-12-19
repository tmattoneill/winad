// The static list of screens (spec section 2). Each Phase I screen is a default-exported
// component with no props; it reads the scope from useScope. To add or enable a screen:
// import its component here and set `component` (no dynamic imports).

import type { ComponentType } from "react";
import Auctions from "../screens/auctions/Auctions";
import Brief from "../screens/brief/Brief";
import Console from "../screens/console/Console";
import Creatives from "../screens/creatives/Creatives";
import Live from "../screens/live/Live";
import RequestsDebug from "./RequestsDebug";

export interface ScreenDef {
  key: string; // URL segment: #/s/<session>/<key>
  hotkey: string; // "1".."9", "0"; "" for hidden screens
  label: string;
  component: ComponentType | null; // null: Phase II, reserved and omitted from navigation
}

export const SCREENS: ScreenDef[] = [
  { key: "brief", hotkey: "1", label: "Brief", component: Brief },
  { key: "live", hotkey: "2", label: "Live", component: Live },
  { key: "auctions", hotkey: "3", label: "Auctions", component: Auctions },
  { key: "bidders", hotkey: "4", label: "Bidders", component: null },
  { key: "money", hotkey: "5", label: "Money", component: null },
  { key: "video", hotkey: "6", label: "Video", component: null },
  { key: "identity", hotkey: "7", label: "Identity", component: null },
  { key: "network", hotkey: "8", label: "Network", component: null },
  { key: "creatives", hotkey: "9", label: "Creatives", component: Creatives },
  { key: "console", hotkey: "0", label: "Console", component: Console },
];

/** Screens reachable by URL only (not in the numbered nav). */
export const HIDDEN_SCREENS: ScreenDef[] = [
  { key: "_requests", hotkey: "", label: "Requests", component: RequestsDebug },
];

export function findScreen(key: string): ScreenDef | undefined {
  return SCREENS.find((s) => s.key === key) ?? HIDDEN_SCREENS.find((s) => s.key === key);
}

export function screenForHotkey(key: string): ScreenDef | undefined {
  return SCREENS.find((s) => s.hotkey === key && s.component !== null);
}
