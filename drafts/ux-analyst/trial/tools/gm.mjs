// Before/after mock-ups of Clankodrome: the LIVE page (?test=1) is loaded, its copy in this browser is edited (DOM/CSS), a screenshot is taken. The game is not touched.
import { open, log, sleep, text, SHOTS, SIZE } from "./lib.mjs";
import { join } from "node:path";
const { ctx, page } = await open();
const U = "https://clankodrome.com/?test=1";
const snap = async (name) => { await sleep(300); await page.screenshot({ path: join(SHOTS, `ba-${name}-${SIZE[0]}x${SIZE[1]}.png`) }); log("INFO", "ba", name); };
const home = async (h = "") => { await page.goto("about:blank"); await page.goto(U + h, { waitUntil: "domcontentloaded" }); await page.getByTestId("play-bots").waitFor({ state: "attached", timeout: 60000 }); await sleep(3500); };
const ONLY = (process.env.ONLY || "").split(",").filter(Boolean); const on = (k) => !ONLY.length || ONLY.includes(k);
if (on("G")) { // description field
  await home(); await page.getByTestId("gen-text").fill("sneaky fast car with a railgun and a shield"); await snap("gG-field-before");
  await page.addStyleTag({ content: `.gen-row{flex-wrap:wrap!important}.gen-field{flex:1 1 100%!important;width:100%!important;max-width:none!important}.gen-field input{width:100%!important}` }); await snap("gG-field-after");
}
if (on("B")) { // created car: confirmation next to the field, a button that tests it
  await home(); await page.getByTestId("gen-text").fill("glass cannon with rockets"); await page.keyboard.press("Enter");
  await page.waitForFunction(() => /ready/i.test(document.querySelector('[data-testid="gen-msg"]')?.textContent || ""), null, { timeout: 30000 }).catch(() => log("WARNING", "no ready msg"));
  await sleep(600); log("INFO", "gen-msg", await page.evaluate(() => { const m = document.querySelector('[data-testid="gen-msg"]'); return { t: m.textContent, top: Math.round(m.getBoundingClientRect().top), ih: innerHeight }; })); await snap("gB-created-before");
  await page.evaluate(() => { const m = document.querySelector('[data-testid="gen-msg"]'); const row = document.querySelector(".gen-row"); const name = document.querySelector('[data-testid="garage-slot-0"]')?.innerText.split("\n")[0] || "Your car";
    const w = document.createElement("div"); w.style.cssText = "display:flex;align-items:center;gap:12px;margin:10px 0 6px;flex-wrap:wrap"; const left = (m.textContent.match(/\d+ of \d+[^.]*/) || [""])[0];
    m.textContent = `✓ Your car is ready and in the garage. ${left}.`; m.style.margin = "0"; m.style.flex = "1 1 240px"; const b = document.createElement("button"); b.className = "btn btn--primary"; b.textContent = "Test it: Fast game ▶"; w.appendChild(m); w.appendChild(b); row.after(w); });
  await snap("gB-created-after");
}
if (on("C")) { // how to play: controls
  await home(); await page.getByTestId("first-open").click(); await sleep(700); await snap("gC-howto-before");
  await page.evaluate(() => { const ol = document.querySelector("#first-steps"); const p = document.createElement("p"); p.style.cssText = "margin:10px 0 14px;padding:10px 12px;border:1px solid rgba(45,226,214,.6);border-radius:6px;font-size:15px;line-height:1.5"; p.innerHTML = `<strong style="color:#ffe45c">In battle:</strong> WASD — drive · mouse — aim · hold LMB — fire · RMB / Space — ability · Esc — menu`; ol.after(p); });
  await snap("gC-howto-after"); await page.keyboard.press("Escape");
}
if (on("D")) { // passport: two different promises on two buttons
  await home(); await page.getByTestId("garage-slot-0").click(); await sleep(800); await snap("gD-passport-before");
  await page.evaluate(() => { const ch = document.querySelector('[data-testid="passport-challenge"]'); const cap = (t) => { const s = document.createElement("p"); s.className = "g-muted"; s.style.cssText = "margin:6px 0 0;font-size:13px;line-height:1.35;max-width:420px"; s.textContent = t; return s; };
    ch.after(cap("Opens a room with this car and copies the invite: your friend lands in the room, not in the garage."));
    const cp = document.querySelector('[data-testid="passport-copy-link"]'); cp.textContent = "Share a copy"; cp.title = "Your friend gets a copy of this car"; });
  await snap("gD-passport-after"); await page.keyboard.press("Escape");
}
if (on("E")) { // room: who can join is a visible choice; what to do while alone
  await home(); await page.getByTestId("create-room").click(); await sleep(2200); await snap("gE-room-before");
  await page.evaluate(() => { const cb = document.querySelector('[data-testid="room-open"]'); const row = cb.closest("p"); const seg = [...document.querySelectorAll("button")].find(b => b.innerText.trim() === "4"); const group = seg.parentElement.cloneNode(true); const [a, b] = group.querySelectorAll("button"); const onCls = [...group.querySelectorAll("button")].find(x => /✓/.test(x.innerText)).className, offCls = [...group.querySelectorAll("button")].find(x => !/✓/.test(x.innerText)).className;
    a.textContent = "Friends only · link or code"; a.className = offCls; b.textContent = "✓ Anyone · shown in Open rooms"; b.className = onCls; [a, b].forEach(x => { x.style.width = "auto"; x.style.padding = "0 16px"; });
    const p = document.createElement("div"); p.className = row.className; p.style.cssText = "display:flex;align-items:center;justify-content:center;gap:12px"; p.innerHTML = `<span style="font-weight:700">Who can join</span>`; p.appendChild(group); row.replaceWith(p);
    const st = [...document.querySelectorAll("p,div")].find(e => e.children.length === 0 && /^Ready: 0 of 1/.test(e.textContent)); if (st) st.textContent = "You are alone here: bots take the empty seats. Send the link to a friend — or press Ready to start with bots."; });
  await snap("gE-room-after"); await page.getByTestId("leave-room").click(); await sleep(800);
}
if (on("F")) { // cups: one name for one thing, attempts as "left"
  await home("#cups"); await snap("gF-cups-before");
  await page.evaluate(() => { const t = document.querySelector('[data-testid="cups-tab-fighters"]'); t.innerHTML = t.innerHTML.replace("Fighters", "Daily race"); const a = document.querySelector('[data-testid="daily-attempts"]'); a.textContent = "Attempts left: 3 of 3";
    const h = [...document.querySelectorAll("*")].find(e => e.children.length === 0 && /Fighters = same car/.test(e.textContent)); if (h) h.textContent = "Daily race: same car for everyone, your driving decides"; });
  await snap("gF-cups-after");
}
if (on("A")) { // result screen after a real battle
  await home(); await page.getByTestId("play-bots").click(); log("INFO", "battle started, waiting ~3 min");
  await page.mouse.move(700, 300); for (let i = 0; i < 200; i++) { await sleep(1000); if (i % 3 === 0) { await page.keyboard.down("w"); await page.mouse.down(); await sleep(400); await page.mouse.up(); await page.keyboard.up("w"); } if (await page.getByTestId("play-again").isVisible().catch(() => false)) break; }
  await sleep(1500); await snap("gA-result-before"); log("INFO", "result head", (await text(page, 200)));
  log("INFO", "result html", await page.evaluate(() => { const b = document.querySelector('[data-testid="play-again"]'); return b.parentElement.outerHTML.slice(0, 900) + " ||| " + (b.parentElement.previousElementSibling?.outerHTML || "").slice(0, 300) + " ||| h=" + [...document.querySelectorAll("h1,h2")].filter(h => h.offsetParent).map(h => h.outerHTML.slice(0, 160)).join(" ; "); }));
  await page.evaluate(() => { const pa = document.querySelector('[data-testid="play-again"]'); const rel = document.querySelector('[data-testid="results-release"]'); const nc = document.querySelector('[data-testid="new-car"]'); const g = document.querySelector('[data-testid="garage"]');
    if (rel) rel.textContent = "Keep this car"; nc.textContent = "Try another car"; g.textContent = "Back to garage";
    const me = [...document.querySelectorAll("tr")].find(r => r.innerText.includes("■")); const k = me ? me.innerText.split("\t").map(s => s.trim()).filter(Boolean) : [];
    const h = [...document.querySelectorAll("h1,h2")].find(x => /You are/.test(x.innerText)); const p = document.createElement("p"); p.style.cssText = "text-align:center;margin:6px auto 10px;max-width:900px;font-size:15px;line-height:1.4";
    p.innerHTML = `<strong style="color:#ffe45c">What happened:</strong> you were destroyed most often by <strong>Bot 1</strong> (laser, long range). Your autocannon hits hard up close — stay near cover, or try a ranged car.`; h.after(p); });
  await snap("gA-result-after");
}
await ctx.close();
