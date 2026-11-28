import { defineConfig } from "@playwright/test";

// One headless Chromium, one worker: the specs start the built server themselves (npm run build first).
// The port comes from the path of the checkout, so two checkouts of the repository (two tasks of the team at the same
// time) never start their servers on the same port. E2E_PORT overrides.
const PORT_BASE = 3300;
const PORT_SPAN = 600;

function portOfCheckout(dir: string): number {
  let h = 0;
  for (const ch of dir) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return PORT_BASE + (h % PORT_SPAN);
}

const PORT = Number(process.env.E2E_PORT || portOfCheckout(process.cwd()));

export default defineConfig({
  testDir: "tests/e2e",
  workers: 1,
  retries: 0,
  timeout: 30_000,
  reporter: "line",
  use: { baseURL: `http://127.0.0.1:${PORT}`, headless: true, browserName: "chromium" },
  webServer: {
    command: `PORT=${PORT} node dist/server/index.js`,
    url: `http://127.0.0.1:${PORT}/healthz`,
    reuseExistingServer: false,
    timeout: 20_000,
  },
});
