// The whole game: carts roll along a straight track, the first one over the line wins. The server is the only source
// of truth (it runs this module); the client only shows the result. Numbers live in design/balance/carts.json.
import { makeRng, rollInt, type Rng } from "./rng.js";

export interface CartSpec {
  id: string;
  name: string;
  minStep: number;
  maxStep: number;
  stallChance: number;
}

export interface Balance {
  trackLength: number;
  maxTurns: number;
  carts: CartSpec[];
}

export interface TurnLog {
  turn: number;
  positions: Record<string, number>;
}

export interface RaceResult {
  seed: number;
  winner: string;
  turns: number;
  log: TurnLog[];
}

export function validateBalance(b: Balance): string[] {
  const errors: string[] = [];
  if (!(b.trackLength > 0)) errors.push("trackLength must be positive");
  if (!(b.maxTurns > 0)) errors.push("maxTurns must be positive");
  if (b.carts.length < 2) errors.push("at least two carts are needed");
  const seen = new Set<string>();
  for (const c of b.carts) {
    if (seen.has(c.id)) errors.push(`duplicate cart id ${c.id}`);
    seen.add(c.id);
    if (c.minStep < 0 || c.maxStep < c.minStep) errors.push(`${c.id}: step range is wrong`);
    if (c.stallChance < 0 || c.stallChance >= 1) errors.push(`${c.id}: stallChance must be in [0, 1)`);
  }
  return errors;
}

/** One step of one cart: 0 when it stalls, else a roll inside its range. */
export function stepOf(cart: CartSpec, rng: Rng): number {
  if (rng() < cart.stallChance) return 0;
  return rollInt(rng, cart.minStep, cart.maxStep);
}

/** Runs one race to the end. A tie on the last turn goes to the cart that is further; then to the earlier in the list. */
export function runRace(balance: Balance, seed: number): RaceResult {
  const errors = validateBalance(balance);
  if (errors.length) throw new Error(`bad balance: ${errors.join("; ")}`);
  const rng = makeRng(seed);
  const positions: Record<string, number> = {};
  for (const c of balance.carts) positions[c.id] = 0;
  const log: TurnLog[] = [];
  for (let turn = 1; turn <= balance.maxTurns; turn++) {
    for (const c of balance.carts) positions[c.id] += stepOf(c, rng);
    log.push({ turn, positions: { ...positions } });
    const leader = leaderOf(balance, positions);
    if (positions[leader] >= balance.trackLength) return { seed, winner: leader, turns: turn, log };
  }
  return { seed, winner: leaderOf(balance, positions), turns: balance.maxTurns, log };
}

export function leaderOf(balance: Balance, positions: Record<string, number>): string {
  let best = balance.carts[0].id;
  for (const c of balance.carts) if (positions[c.id] > positions[best]) best = c.id;
  return best;
}

/** Share of wins per cart over `races` races with seeds firstSeed, firstSeed + 1, … */
export function winRates(balance: Balance, races: number, firstSeed = 1): Record<string, number> {
  const wins: Record<string, number> = {};
  for (const c of balance.carts) wins[c.id] = 0;
  for (let i = 0; i < races; i++) wins[runRace(balance, firstSeed + i).winner] += 1;
  const rates: Record<string, number> = {};
  for (const c of balance.carts) rates[c.id] = races ? wins[c.id] / races : 0;
  return rates;
}
