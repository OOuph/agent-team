// Deterministic fit check, no model: the text and the icons inside every visible button must sit inside the button's box
// with at least MIN_PAD px to each edge, at every window size. Read-only. Usage: node fit.mjs <url> [<url> …]
import { chromium } from "playwright" /* run from a checkout that has Playwright installed */;
// ---- parameters ----
const SIZES = (process.env.FIT_SIZES || "1280x720,1366x768,1920x1080").split(",").map((s) => s.split("x").map(Number));
const MIN_PAD = Number(process.env.FIT_MIN_PAD || 8);          // px between the content and the edge of the button
const MIN_PAD_SMALL = Number(process.env.FIT_MIN_PAD_SMALL || 4); // the same for a small control (its smaller side is up to SMALL_SIDE px)
const SMALL_SIDE = Number(process.env.FIT_SMALL_SIDE || 32);
const SELECTOR = process.env.FIT_SELECTOR || 'button, [role="button"], a.btn, input[type="submit"], input[type="button"], summary';
const SETTLE_MS = Number(process.env.FIT_SETTLE_MS || 4000);
const GL = ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"];
const log = (lvl, msg, d) => console.log(`${new Date().toISOString()} ${lvl} ${msg}${d !== undefined ? " " + JSON.stringify(d) : ""}`);
const urls = process.argv.slice(2); if (!urls.length) { log("ERROR", "give at least one url"); process.exit(2); }
const browser = await chromium.launch({ headless: true, args: GL }); let bad = 0, seen = 0, cut = 0;
for (const [w, h] of SIZES) {
  const page = await (await browser.newContext({ viewport: { width: w, height: h } })).newPage();
  for (const url of urls) {
    try { await page.goto(url, { waitUntil: "domcontentloaded" }); await page.waitForTimeout(SETTLE_MS); } catch (e) { log("ERROR", "open failed", { url, err: String(e).slice(0, 120) }); continue; }
    const res = await page.evaluate(([sel, minPadBig, minPadSmall, smallSide]) => {
      const out = [], clipped = []; let n = 0;
      for (const el of document.querySelectorAll(sel)) {
        const box = el.getBoundingClientRect(); const cs = getComputedStyle(el);
        if (box.width < 4 || box.height < 4 || cs.visibility === "hidden" || cs.display === "none" || Number(cs.opacity) === 0) continue;
        n++; const minPad = Math.min(box.width, box.height) <= smallSide ? minPadSmall : minPadBig;
        const label = (el.innerText || el.value || el.getAttribute("aria-label") || "").trim().replace(/\s+/g, " ");
        // text cut by design with an ellipsis: its own kind, with the full text and what is left visible
        const ell = [el, ...el.querySelectorAll("*")].find((x) => getComputedStyle(x).textOverflow === "ellipsis" && x.scrollWidth > x.clientWidth + 1);
        if (ell) { const full = (ell.innerText || ell.textContent || "").trim().replace(/\s+/g, " "); const share = ell.clientWidth / ell.scrollWidth; clipped.push({ text: label.slice(0, 60), id: el.getAttribute("data-testid") || el.id || null, full: full.slice(0, 120), visibleChars: Math.max(0, Math.floor(full.length * share) - 1), visibleShare: Math.round(share * 100) / 100, box: [Math.round(box.left), Math.round(box.top), Math.round(box.width), Math.round(box.height)] }); continue; }
        let l = Infinity, t = Infinity, r = -Infinity, b = -Infinity; // the union box of the text and the pictures inside
        const add = (q) => { if (q.width > 0 && q.height > 0) { l = Math.min(l, q.left); t = Math.min(t, q.top); r = Math.max(r, q.right); b = Math.max(b, q.bottom); } };
        const tw = document.createTreeWalker(el, NodeFilter.SHOW_TEXT); let node;
        while ((node = tw.nextNode())) { if (!node.textContent.trim()) continue; const rg = document.createRange(); rg.selectNodeContents(node); for (const q of rg.getClientRects()) add(q); }
        for (const pic of el.querySelectorAll("svg, img, canvas")) add(pic.getBoundingClientRect());
        if (l === Infinity) continue; // nothing inside to measure
        const pad = { left: Math.round(l - box.left), right: Math.round(box.right - r), top: Math.round(t - box.top), bottom: Math.round(box.bottom - b) };
        const worst = Math.min(pad.left, pad.right, pad.top, pad.bottom);
        // vertical room of a one-line label is set by its line box; only the horizontal overflow and a real vertical overflow count
        const fail = pad.left < minPad || pad.right < minPad || pad.top < 0 || pad.bottom < 0;
        if (fail) out.push({ text: label.slice(0, 40), minPad, id: el.getAttribute("data-testid") || el.id || null, box: [Math.round(box.left), Math.round(box.top), Math.round(box.width), Math.round(box.height)], pad, worst, inWindow: box.top < innerHeight && box.bottom > 0 });
      }
      return { n, out, clipped };
    }, [SELECTOR, MIN_PAD, MIN_PAD_SMALL, SMALL_SIDE]);
    seen += res.n; bad += res.out.length; cut += res.clipped.length; log(res.out.length ? "WARNING" : "INFO", `${w}x${h} ${url}: ${res.n} buttons, ${res.out.length} do not fit, ${res.clipped.length} clipped with an ellipsis`);
    for (const c of res.clipped) log("INFO", "clipped", c);
    for (const f of res.out) log("WARNING", "does not fit", f);
  }
  await page.context().close();
}
await browser.close(); log("INFO", "done", { buttons: seen, failures: bad, clipped: cut, minPad: MIN_PAD, minPadSmall: MIN_PAD_SMALL, smallSide: SMALL_SIDE }); process.exit(bad ? 1 : 0);
