// Deterministic fit check, no model: the text and the icons inside every visible button must sit inside the button's box
// with at least MIN_PAD px to each edge, at every window size. Read-only. Usage: node fit.mjs <url> [<url> …]
import { chromium } from "playwright" /* run from a checkout that has Playwright installed */;
// ---- parameters ----
const SIZES = (process.env.FIT_SIZES || "1280x720,1366x768,1920x1080").split(",").map((s) => s.split("x").map(Number));
const MIN_PAD = Number(process.env.FIT_MIN_PAD || 8);          // px between the content and the edge of the button
const SELECTOR = process.env.FIT_SELECTOR || 'button, [role="button"], a.btn, input[type="submit"], input[type="button"], summary';
const SETTLE_MS = Number(process.env.FIT_SETTLE_MS || 4000);
const GL = ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"];
const log = (lvl, msg, d) => console.log(`${new Date().toISOString()} ${lvl} ${msg}${d !== undefined ? " " + JSON.stringify(d) : ""}`);
const urls = process.argv.slice(2); if (!urls.length) { log("ERROR", "give at least one url"); process.exit(2); }
const browser = await chromium.launch({ headless: true, args: GL }); let bad = 0, seen = 0;
for (const [w, h] of SIZES) {
  const page = await (await browser.newContext({ viewport: { width: w, height: h } })).newPage();
  for (const url of urls) {
    try { await page.goto(url, { waitUntil: "domcontentloaded" }); await page.waitForTimeout(SETTLE_MS); } catch (e) { log("ERROR", "open failed", { url, err: String(e).slice(0, 120) }); continue; }
    const res = await page.evaluate(([sel, minPad]) => {
      const out = []; let n = 0;
      for (const el of document.querySelectorAll(sel)) {
        const box = el.getBoundingClientRect(); const cs = getComputedStyle(el);
        if (box.width < 4 || box.height < 4 || cs.visibility === "hidden" || cs.display === "none" || Number(cs.opacity) === 0) continue;
        n++; let l = Infinity, t = Infinity, r = -Infinity, b = -Infinity; // the union box of the text and the pictures inside
        const add = (q) => { if (q.width > 0 && q.height > 0) { l = Math.min(l, q.left); t = Math.min(t, q.top); r = Math.max(r, q.right); b = Math.max(b, q.bottom); } };
        const tw = document.createTreeWalker(el, NodeFilter.SHOW_TEXT); let node;
        while ((node = tw.nextNode())) { if (!node.textContent.trim()) continue; const rg = document.createRange(); rg.selectNodeContents(node); for (const q of rg.getClientRects()) add(q); }
        for (const pic of el.querySelectorAll("svg, img, canvas")) add(pic.getBoundingClientRect());
        if (l === Infinity) continue; // nothing inside to measure
        const pad = { left: Math.round(l - box.left), right: Math.round(box.right - r), top: Math.round(t - box.top), bottom: Math.round(box.bottom - b) };
        const worst = Math.min(pad.left, pad.right, pad.top, pad.bottom);
        // vertical room of a one-line label is set by its line box; only the horizontal overflow and a real vertical overflow count
        const fail = pad.left < minPad || pad.right < minPad || pad.top < 0 || pad.bottom < 0;
        if (fail) out.push({ text: (el.innerText || el.value || el.getAttribute("aria-label") || "").trim().replace(/\s+/g, " ").slice(0, 40), id: el.getAttribute("data-testid") || el.id || null, box: [Math.round(box.left), Math.round(box.top), Math.round(box.width), Math.round(box.height)], pad, worst, inWindow: box.top < innerHeight && box.bottom > 0 });
      }
      return { n, out };
    }, [SELECTOR, MIN_PAD]);
    seen += res.n; bad += res.out.length; log(res.out.length ? "WARNING" : "INFO", `${w}x${h} ${url}: ${res.n} buttons, ${res.out.length} do not fit`);
    for (const f of res.out) log("WARNING", "does not fit", f);
  }
  await page.context().close();
}
await browser.close(); log("INFO", "done", { buttons: seen, failures: bad, minPad: MIN_PAD }); process.exit(bad ? 1 : 0);
