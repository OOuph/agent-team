# Toy Derby

A toy product of the agent-team testbed. It has the shape of the real game (`ai-battles`) at one hundredth of the size:
a Node 20 + TypeScript server that owns the state, a shared engine module, a static client, unit tests on Vitest, two
browser specs on Playwright, a simulation on tsx that keeps a core busy, and design documents.

It exists so that a new version of the dispatcher first runs its cycles here. Nothing in it reaches an outside service.

| What | Command |
|---|---|
| Build | `npm ci && npm run build` |
| Unit tests (14) | `npm test` |
| Browser specs (2, headless Chromium, start the server themselves) | `npm run build && npm run e2e` |
| Simulation, the heavy run | `npm run sim -- --seconds 20 --out reports/sim.md` |
| Server | `PORT=3200 node dist/server/index.js`, health check `/healthz` |

Documents: `GAME-DESIGN.md` (rules and balance, role game-designer), `DESIGN.md` (look and texts, role designer),
`PROTOCOL.md` (the HTTP calls), `design/balance/carts.json` (the numbers the engine reads).
