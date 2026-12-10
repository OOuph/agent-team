// Walk kit (one headless Chromium, clean profile). Every action is logged to actions.jsonl; every shot lands in ./shots.
// Usage in your script:  import { start, goto, shot, clickAt, scrollBy, back, facts, done } from "./walk.mjs";
import { chromium } from "playwright" /* run from a checkout that has Playwright installed */;
import { appendFileSync, mkdirSync, existsSync, readFileSync, writeFileSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
// ---- parameters ----
const HERE = dirname(fileURLToPath(import.meta.url));
const HOST = "hittheline.com";                    // the only host the walk may open
const SIZE = (process.env.WALK_SIZE || "1280x720").split("x").map(Number);
const SHOTS = join(HERE, "shots"), LOG = join(HERE, "actions.jsonl"), STATE = join(HERE, "state.json");
mkdirSync(SHOTS, { recursive: true });
let browser, ctx, page, goal = "-";
const rec = (o) => { const line = { t: new Date().toISOString(), goal, ...o }; appendFileSync(LOG, JSON.stringify(line) + "\n"); console.log(JSON.stringify(line).slice(0, 400)); };
/** Start (or continue) the walk of one goal. The page you were on in the previous script is reopened at the same scroll. */
export async function start(goalId, { fresh = false } = {}) {
  goal = goalId; const phone = SIZE[0] < 500;
  browser = await chromium.launch({ headless: true });
  ctx = await browser.newContext({ viewport: { width: SIZE[0], height: SIZE[1] }, ...(phone ? { isMobile: true, hasTouch: true, deviceScaleFactor: 2 } : {}) });
  page = await ctx.newPage();
  page.on("response", (r) => { if (r.status() >= 400 && r.url().includes(HOST)) rec({ kind: "http", status: r.status(), url: r.url() }); });
  const st = !fresh && existsSync(STATE) ? JSON.parse(readFileSync(STATE, "utf8")) : null;
  if (st && st.goal === goalId && st.url) { await page.goto(st.url, { waitUntil: "load" }); await page.evaluate((y) => scrollTo(0, y), st.y || 0); rec({ kind: "resume", url: st.url, y: st.y }); }
  return page;
}
const save = async () => { try { writeFileSync(STATE, JSON.stringify({ goal, url: page.url(), y: await page.evaluate(() => Math.round(scrollY)) })); } catch {} };
export async function goto(url) { const u = new URL(url, "https://" + HOST + "/"); if (u.host !== HOST) { rec({ kind: "refused", url: String(u) }); throw new Error("only " + HOST); } const t = Date.now(); await page.goto(String(u), { waitUntil: "load" }); rec({ kind: "goto", url: page.url(), ms: Date.now() - t }); await save(); }
/** A screenshot of what the person sees in the window now. Open it with Read before you decide the next action. */
export async function shot(name) { const p = join(SHOTS, `${goal}-${name}.png`); await page.screenshot({ path: p }); rec({ kind: "shot", file: p, url: page.url(), y: await page.evaluate(() => Math.round(scrollY)) }); return p; }
/** Click at window coordinates of the last shot (CSS pixels: on the phone the image is 2x, divide its pixels by 2). */
export async function clickAt(x, y, why = "") {
  const el = await page.evaluate(([x, y]) => { const e = document.elementFromPoint(x, y); if (!e) return null; const a = e.closest("a,button,summary,[role=button]"); return { tag: (a || e).tagName.toLowerCase(), text: ((a || e).innerText || "").trim().replace(/\s+/g, " ").slice(0, 60), href: a?.getAttribute?.("href") || null, clickable: !!a }; }, [x, y]);
  const before = page.url(); const t = Date.now(); await page.mouse.click(x, y); await page.waitForLoadState("load").catch(() => {}); await page.waitForTimeout(250);
  rec({ kind: "click", x, y, why, target: el, from: before, to: page.url(), moved: before !== page.url(), ms: Date.now() - t }); await save(); return el;
}
export async function scrollBy(dy, why = "") { await page.mouse.wheel(0, dy); await page.waitForTimeout(250); rec({ kind: "scroll", dy, why, y: await page.evaluate(() => Math.round(scrollY)), url: page.url() }); await save(); }
export async function back() { await page.goBack({ waitUntil: "load" }).catch(() => {}); rec({ kind: "back", url: page.url() }); await save(); }
/** Numbers for the evidence only (never a way to find a control): page height, window, where a visible text sits. */
export async function facts(texts = []) { const f = await page.evaluate((texts) => { const out = { url: location.href, pageH: document.documentElement.scrollHeight, winH: innerHeight, winW: innerWidth, y: Math.round(scrollY), sideScroll: document.documentElement.scrollWidth > innerWidth, where: {} }; for (const t of texts) { const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT); let n, hit = null; while ((n = w.nextNode())) { if (n.textContent.includes(t) && n.parentElement.getClientRects().length) { const r = n.parentElement.getBoundingClientRect(); hit = { top: Math.round(r.top + scrollY), inWindow: r.top >= 0 && r.bottom <= innerHeight, link: !!n.parentElement.closest("a") }; break; } } out.where[t] = hit; } return out; }, texts); rec({ kind: "facts", ...f }); return f; }
export async function done(note = "") { rec({ kind: "end", note }); await save(); await browser.close(); }
