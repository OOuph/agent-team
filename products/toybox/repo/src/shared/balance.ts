import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";
import type { Balance } from "./engine.js";

// design/balance/carts.json is read at start, from the repository root (works from src/ under tsx and from dist/).
const HERE = dirname(fileURLToPath(import.meta.url));

export function balancePath(): string {
  return process.env.BALANCE_FILE || resolve(HERE, "..", "..", "design", "balance", "carts.json");
}

export function loadBalance(path = balancePath()): Balance {
  return JSON.parse(readFileSync(path, "utf8")) as Balance;
}
