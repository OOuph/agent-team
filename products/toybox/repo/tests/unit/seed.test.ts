import { describe, expect, it } from "vitest";
import { parseSeed } from "../../src/shared/seed.js";

describe("parseSeed", () => {
  it("reads a whole number", () => {
    expect(parseSeed("123")).toBe(123);
  });

  it("refuses text, negatives and numbers that are too long", () => {
    expect(parseSeed("abc")).toBeNull();
    expect(parseSeed("-1")).toBeNull();
    expect(parseSeed("1234567890")).toBeNull();
  });

  it("an empty seed becomes a random positive one", () => {
    expect(parseSeed("")).toBeGreaterThan(0);
    expect(parseSeed(null)).toBeGreaterThan(0);
  });
});
