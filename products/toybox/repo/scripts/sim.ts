// The «simulation» of the toy: runs races for a given number of seconds and reports win rates. It is the heavy run of
// the testbed: it really keeps one core busy for the whole time, like the balance simulations of the real game.
//   npm run sim -- --seconds 20 [--out reports/sim.md] [--seed 1]
// Parameters (flags win over the environment):
const DEFAULT_SECONDS = Number(process.env.SIM_SECONDS || 20);   // how long to burn the processor
const MAX_SECONDS = Number(process.env.SIM_MAX_SECONDS || 600);  // a typo must not hold a core for an hour
const DEFAULT_SEED = Number(process.env.SIM_SEED || 1);
const PROGRESS_EVERY_S = 5;                                      // a line of progress this often (the run is never silent)

import { mkdirSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";
import { runRace } from "../src/shared/engine.js";
import { loadBalance } from "../src/shared/balance.js";

function log(level: string, msg: string): void {
  console.log(`${new Date().toISOString()} ${level} sim: ${msg}`);
}

function flag(name: string): string | undefined {
  const i = process.argv.indexOf(`--${name}`);
  return i >= 0 ? process.argv[i + 1] : undefined;
}

const seconds = Number(flag("seconds") ?? DEFAULT_SECONDS);
const firstSeed = Number(flag("seed") ?? DEFAULT_SEED);
const out = flag("out");
if (!(seconds > 0) || seconds > MAX_SECONDS) {
  log("ERROR", `--seconds must be in (0, ${MAX_SECONDS}], got ${seconds}`);
  process.exit(2);
}

const balance = loadBalance();
const wins: Record<string, number> = {};
for (const c of balance.carts) wins[c.id] = 0;
let races = 0;
let turns = 0;
const started = Date.now();
let nextProgress = started + PROGRESS_EVERY_S * 1000;
log("INFO", `start: seconds=${seconds} firstSeed=${firstSeed} carts=${balance.carts.map((c) => c.id).join(",")}`);

let stopped = false;
process.on("SIGTERM", () => {
  stopped = true;
});

while (!stopped && Date.now() - started < seconds * 1000) {
  for (let i = 0; i < 200; i++) {
    const r = runRace(balance, firstSeed + races);
    wins[r.winner] += 1;
    turns += r.turns;
    races += 1;
  }
  if (Date.now() >= nextProgress) {
    log("INFO", `progress: ${races} races in ${Math.round((Date.now() - started) / 1000)} s`);
    nextProgress += PROGRESS_EVERY_S * 1000;
  }
}

const elapsed = (Date.now() - started) / 1000;
const lines = [
  "# Simulation report",
  "",
  `- seconds asked: ${seconds}; ran: ${elapsed.toFixed(1)}; stopped by signal: ${stopped ? "yes" : "no"}`,
  `- races: ${races}; mean turns: ${(turns / Math.max(races, 1)).toFixed(2)}; first seed: ${firstSeed}`,
  "",
  "| cart | wins | win rate |",
  "|---|---|---|",
  ...balance.carts.map((c) => `| ${c.id} | ${wins[c.id]} | ${(wins[c.id] / Math.max(races, 1)).toFixed(4)} |`),
  "",
];
console.log(lines.join("\n"));
if (out) {
  mkdirSync(dirname(out), { recursive: true });
  writeFileSync(out, lines.join("\n"));
  log("INFO", `report written to ${out}`);
}
log("INFO", `done: ${races} races in ${elapsed.toFixed(1)} s`);
