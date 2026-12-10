// UX walkthrough driver (scratch). One headless Chromium, persistent profile per persona, a screenshot and a log line per step.
import { chromium } from "playwright" /* run from a checkout that has Playwright installed */;
import { appendFileSync, mkdirSync } from "node:fs";
import { join } from "node:path";
// ---- parameters ----
export const SCRATCH = process.env.UX_SCRATCH || new URL(".", import.meta.url).pathname;
export const SHOTS = process.env.UX_SHOTS || "./ux-out/shots";
export const SIZE = (process.env.UX_SIZE || "1280x720").split("x").map(Number);
export const PROFILE = process.env.UX_PROFILE || "default";
export const RUN = process.env.UX_RUN || "run";
const GL_ARGS = ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"];
const LOG = join(SCRATCH, "logs", `${RUN}.log`);
mkdirSync(join(SCRATCH, "logs"), { recursive: true }); mkdirSync(SHOTS, { recursive: true });
const t0 = Date.now();
export function log(level, msg, data) { const l = `${new Date().toISOString()} +${((Date.now() - t0) / 1000).toFixed(1)}s ${level} ${msg}${data !== undefined ? " " + JSON.stringify(data) : ""}`; console.log(l.slice(0, 1500)); try { appendFileSync(LOG, l + "\n"); } catch {} }
export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
export async function open(opts = {}) {
  const ctx = await chromium.launchPersistentContext(join(SCRATCH, "profiles", PROFILE), { headless: true, args: GL_ARGS, viewport: { width: SIZE[0], height: SIZE[1] }, ...opts });
  const page = ctx.pages()[0] || await ctx.newPage();
  page.on("console", (m) => { if (m.type() === "error") log("WARNING", "console_error", m.text().slice(0, 300)); });
  page.on("pageerror", (e) => log("WARNING", "page_error", String(e).slice(0, 300)));
  page.on("response", (r) => { if (r.status() >= 400) log("WARNING", "http_" + r.status(), r.url().slice(0, 200)); });
  log("INFO", "browser open", { profile: PROFILE, size: SIZE });
  return { ctx, page };
}
export async function shot(page, name, o = {}) { const p = join(SHOTS, `${name}-${SIZE[0]}x${SIZE[1]}.png`); try { await page.screenshot({ path: p, fullPage: !!o.full }); log("INFO", "shot", p.split("/").pop()); } catch (e) { log("ERROR", "shot failed", String(e).slice(0, 200)); } return p; }
/** Visible interactive elements with text, position and whether below the fold. */
export async function inventory(page, max = 60) {
  return page.evaluate((max) => { const out = []; for (const e of document.querySelectorAll("a,button,input,select,textarea,[role=button],[role=tab],summary")) { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e); if (r.width < 2 || r.height < 2 || cs.visibility === "hidden" || cs.display === "none") continue; out.push({ tag: e.tagName.toLowerCase(), t: (e.innerText || e.value || e.getAttribute("aria-label") || e.placeholder || "").trim().replace(/\s+/g, " ").slice(0, 50), id: e.getAttribute("data-testid") || e.id || undefined, href: e.getAttribute("href") || undefined, x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height), below: r.top >= innerHeight || undefined, dis: e.disabled || undefined }); if (out.length >= max) break; } return out; }, max);
}
export async function text(page, max = 2500) { return (await page.evaluate(() => document.body.innerText)).replace(/\n{2,}/g, "\n").slice(0, max); }
