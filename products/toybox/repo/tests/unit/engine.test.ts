import { describe, expect, it } from "vitest";
import { leaderOf, runRace, validateBalance, winRates, type Balance } from "../../src/shared/engine.js";
import { loadBalance } from "../../src/shared/balance.js";

const balance = loadBalance();

describe("engine", () => {
  it("the shipped balance table is valid", () => {
    expect(validateBalance(balance)).toEqual([]);
  });

  it("the same seed gives the same race", () => {
    expect(runRace(balance, 5)).toEqual(runRace(balance, 5));
  });

  it("the winner is over the line and nobody is ahead of it", () => {
    const r = runRace(balance, 11);
    const last = r.log[r.log.length - 1].positions;
    expect(last[r.winner]).toBeGreaterThanOrEqual(balance.trackLength);
    for (const pos of Object.values(last)) expect(pos).toBeLessThanOrEqual(last[r.winner]);
  });

  it("positions never go backwards", () => {
    const r = runRace(balance, 3);
    for (let i = 1; i < r.log.length; i++)
      for (const id of Object.keys(r.log[i].positions))
        expect(r.log[i].positions[id]).toBeGreaterThanOrEqual(r.log[i - 1].positions[id]);
  });

  it("a race that nobody finishes stops at maxTurns", () => {
    const slow: Balance = { ...balance, trackLength: 10_000, maxTurns: 5 };
    expect(runRace(slow, 1).turns).toBe(5);
  });

  it("a broken table is refused with the reason", () => {
    const broken: Balance = { ...balance, carts: [balance.carts[0]] };
    expect(validateBalance(broken)).toContain("at least two carts are needed");
    expect(() => runRace(broken, 1)).toThrow(/bad balance/);
  });

  it("a tie goes to the cart that stands earlier in the table", () => {
    expect(leaderOf(balance, { bolt: 4, mule: 4, frog: 1 })).toBe("bolt");
  });

  it("win rates add up to one", () => {
    const rates = winRates(balance, 200);
    const sum = Object.values(rates).reduce((a, b) => a + b, 0);
    expect(sum).toBeCloseTo(1, 6);
  });
});
