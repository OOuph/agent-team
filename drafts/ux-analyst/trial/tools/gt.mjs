import { open, log, sleep, text, SHOTS, SIZE } from "./lib.mjs";
import { join } from "node:path";
const B = "http://127.0.0.1:3191";
const { ctx, page } = await open();
const snap = async (name) => { await sleep(300); await page.screenshot({ path: join(SHOTS, `ba-${name}-${SIZE[0]}x${SIZE[1]}.png`) }); log("INFO", "ba", name); };
const home = async () => { await page.goto("about:blank"); await page.goto(B + "/?test=1"); await page.getByTestId("play-bots").waitFor({ state: "visible", timeout: 90000 }); await sleep(2500); };
await home(); await page.getByTestId("gen-text").fill("fast buggy with a long laser"); await page.keyboard.press("Enter"); await sleep(5000);
await home(); await page.getByTestId("tower-open").click(); await sleep(2500); await snap("gT-tower-before");
log("INFO", "structure", await page.evaluate(() => { const p = document.querySelector('[data-testid="tower-play"]'); const c = document.querySelector('[data-testid="tower-car-change"]'); const up = (e, n) => { for (let i = 0; i < n; i++) e = e.parentElement; return e; }; return { playParent: up(p, 1).className + " > " + up(p, 2).className + " > " + up(p, 3).className, carParent: up(c, 1).className + " > " + up(c, 2).className, sibs: [...up(p, 2).children].map(x => x.tagName + "." + x.className + ":" + x.innerText.slice(0, 30).replace(/\n/g, " ")) }; }));
await page.evaluate(() => {
  const sub = [...document.querySelectorAll("p,span,div")].find(e => e.children.length === 0 && /^One car for everyone for a day/.test(e.textContent)); if (sub) sub.textContent = "Your own car against five set opponents per floor. Unlimited attempts, the table resets every week.";
  const play = document.querySelector('[data-testid="tower-play"]'); const change = document.querySelector('[data-testid="tower-car-change"]');
  let panel = play.parentElement; while (panel && !panel.contains(change)) panel = panel.parentElement; // the floor panel
  const kids = [...panel.children]; const carBlock = kids.find(k => k.contains(change)); const playBlock = kids.find(k => k.contains(play)); const opp = kids.find(k => /Rookie/.test(k.innerText) && !k.contains(change) && !k.contains(play));
  if (opp && carBlock && playBlock) { panel.insertBefore(carBlock, opp); panel.insertBefore(playBlock, opp); }
  window.__moved = { opp: !!opp, car: !!carBlock, play: !!playBlock, same: carBlock === playBlock };
});
log("INFO", "moved", await page.evaluate(() => window.__moved)); await snap("gT-tower-after");
// what do the result buttons do
const fast = async () => { await home(); await page.getByTestId("play-bots").click(); for (let i = 0; i < 20; i++) { await sleep(2500); if (await page.getByTestId("play-again").isVisible().catch(() => false)) break; } await sleep(800); };
await fast(); await page.getByTestId("new-car").click(); await sleep(2000); log("INFO", "after New car", (await text(page, 420)).replace(/\n/g, " | ")); await page.screenshot({ path: join(SHOTS, "g10-after-newcar-1280x720.png") });
await fast(); await page.getByTestId("garage").click(); await sleep(2000); log("INFO", "after Garage", (await text(page, 420)).replace(/\n/g, " | ")); await page.screenshot({ path: join(SHOTS, "g10-after-garage-1280x720.png") });
await fast(); await page.getByTestId("play-again").click(); await sleep(2000); log("INFO", "after Play again", (await text(page, 200)).replace(/\n/g, " | "));
await ctx.close();
