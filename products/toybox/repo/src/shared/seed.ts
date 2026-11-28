/** Seed from the query string: empty → a random one; not a whole number of at most 9 digits → null (the server answers 400). */
export function parseSeed(raw: string | null): number | null {
  if (raw === null || raw === "") return Math.floor(Math.random() * 1_000_000) + 1;
  if (!/^\d{1,9}$/.test(raw)) return null;
  return Number(raw);
}
