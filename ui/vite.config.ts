// Vite + Vitest config for the WinAd UI.
//
// build: writes the static app to ../src/winad/ui_dist (package data served by `winad ui`),
// with relative asset URLs so it works from any path.
// dev:   `npm run dev` serves on http://127.0.0.1:5173 and proxies /api to a running
// `winad ui` (WINAD_API, default http://127.0.0.1:8765). Set the same WINAD_UI_TOKEN for both
// and the proxy adds the token header, so the browser needs no token link. It adds it only for
// requests the dev server's own page made: a page on another local port could otherwise use
// this proxy to reach the API with our token.
import type { IncomingMessage } from "node:http";

import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const api = process.env.WINAD_API ?? "http://127.0.0.1:8765";
const token = process.env.WINAD_UI_TOKEN;
const localHosts = new Set(["127.0.0.1", "localhost"]);

/** Whether the dev server's own page made this request. A request with an Origin must name the
 * host and port it was sent to. A same-origin GET carries no Origin, so the browser's
 * Sec-Fetch-Site says where it came from; a client that sends neither (curl) is not a page. */
function fromOwnPage(req: IncomingMessage): boolean {
  const { origin, host } = req.headers;
  if (origin !== undefined) {
    try {
      const url = new URL(origin);
      return localHosts.has(url.hostname) && url.host === host;
    } catch {
      return false;
    }
  }
  const site = req.headers["sec-fetch-site"];
  return site === undefined || site === "same-origin" || site === "none";
}

export default defineConfig({
  plugins: [react()],
  base: "./",
  build: {
    outDir: "../src/winad/ui_dist",
    emptyOutDir: true,
    sourcemap: false,
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/api": {
        target: api,
        configure: (proxy) => {
          proxy.on("proxyReq", (proxyReq, req) => {
            if (token && fromOwnPage(req)) proxyReq.setHeader("X-WinAd-Token", token);
          });
        },
      },
    },
  },
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
