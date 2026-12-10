import { shot, inventory, text, log, sleep, SCRATCH, SIZE } from "./lib.mjs";
import { chromium } from "playwright" /* run from a checkout that has Playwright installed */;
import { join } from "node:path";
const browser = await chromium.launch({ headless: true, args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"] });
const vp = { width: SIZE[0], height: SIZE[1] };
const A = await browser.newContext({ viewport: vp, storageState: join(SCRATCH, "state-a.json"), permissions: ["clipboard-read", "clipboard-write"] });
const B = await browser.newContext({ viewport: vp });
const a = await A.newPage(), b = await B.newPage();
const inv = async (p, n = 80) => (await inventory(p, n)).filter(e => !/music|sfx|site-link/.test(e.id || "")).map(e => `${e.t}|${e.id}|${e.x},${e.y}|${e.dis ? "dis" : ""}${e.below ? "below" : ""}`);
const T = (u) => u + (u.includes("?") ? "&" : "?") + "test=1";
// friend opens the car link
await b.goto(T("https://clankodrome.com/?car=" + (process.env.UX_CAR || "")), { waitUntil: "domcontentloaded" }); await sleep(6000); await shot(b, "g08-friend-opens-carlink"); log("INFO", "B carlink text", await text(b, 1800)); log("INFO", "B carlink inv", (await inv(b)).slice(0, 30));
// A creates a room
await a.goto("https://clankodrome.com/?test=1", { waitUntil: "domcontentloaded" }); await sleep(4000);
await a.getByTestId("create-room").click(); await sleep(2000); await a.getByTestId("copy-link").click(); await sleep(500);
const link = await a.evaluate(() => navigator.clipboard.readText().catch(e => "ERR " + e)); log("INFO", "room link", link); await shot(a, "g02r-A-copied");
// B opens the room link
const t = Date.now(); await b.goto("about:blank"); await b.goto(T(link), { waitUntil: "domcontentloaded" });
await sleep(1500); await shot(b, "g02r-B-link-1.5s"); await sleep(4000); await shot(b, "g02r-B-link-5.5s"); log("INFO", "B room text", await text(b, 2000)); log("INFO", "B room inv", await inv(b));
await shot(a, "g02r-A-friend-joined"); log("INFO", "A room text", (await text(a, 900)));
// both ready
if (await b.getByTestId("start-room").isVisible().catch(() => false)) { await b.getByTestId("start-room").click(); await sleep(800); await shot(b, "g02r-B-ready"); log("INFO", "B after ready", (await text(b, 500))); }
await a.getByTestId("start-room").click(); await sleep(1500); await shot(a, "g02r-A-start-1.5s"); await sleep(5000); await shot(a, "g02r-A-battle"); await shot(b, "g02r-B-battle"); log("INFO", "A battle text", (await text(a, 500)));
// leave both
for (const [n, p] of [["A", a], ["B", b]]) { try { await p.getByTestId("menu-button").click(); await sleep(400); await p.getByTestId("menu-exit").click(); await sleep(400); await p.getByRole("button", { name: /yes, leave/i }).click(); await sleep(1500); log("INFO", n + " left", (await text(p, 300))); } catch (e) { log("WARNING", n + " leave failed", String(e).slice(0, 200)); } }
await shot(a, "g02r-A-after-leave");
// join by code path: B types a wrong code
await b.goto("about:blank"); await b.goto("https://clankodrome.com/?test=1", { waitUntil: "domcontentloaded" }); await sleep(4000);
await b.getByTestId("code-input").fill("ZZZZ"); await b.getByTestId("join-room").click(); await sleep(1500); await shot(b, "g12-wrong-code"); log("INFO", "wrong code text", (await text(b, 700)));
await browser.close();
