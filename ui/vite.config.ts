// Vite + Vitest config for the WinAd UI.
//
// build: writes the static app to ../src/winad/ui_dist (package data served by `winad ui`),
// with relative asset URLs so it works from any path.
// dev:   `npm run dev` serves on http://127.0.0.1:5173 and proxies /api to a running
// `winad ui` (WINAD_API, default http://127.0.0.1:8765). Set the same WINAD_UI_TOKEN for both
// and the proxy adds the token header, so the browser needs no token link.
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const api = process.env.WINAD_API ?? "http://127.0.0.1:8765";
const token = process.env.WINAD_UI_TOKEN;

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
        headers: token ? { "X-WinAd-Token": token } : {},
      },
    },
  },
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
