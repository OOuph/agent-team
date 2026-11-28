import { describe, expect, it } from "vitest";
import { makeRng, rollInt } from "../../src/shared/rng.js";

describe("rng", () => {
  it("gives the same sequence for the same seed", () => {
    const a = makeRng(42);
    const b = makeRng(42);
    expect([a(), a(), a()]).toEqual([b(), b(), b()]);
  });

  it("gives different sequences for different seeds", () => {
    expect(makeRng(1)()).not.toEqual(makeRng(2)());
  });

  it("rollInt stays inside the range, both ends reachable", () => {
    const rng = makeRng(7);
    const seen = new Set<number>();
    for (let i = 0; i < 500; i++) seen.add(rollInt(rng, 2, 4));
    expect([...seen].sort()).toEqual([2, 3, 4]);
  });
});
