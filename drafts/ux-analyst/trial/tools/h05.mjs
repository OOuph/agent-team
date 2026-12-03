import { open, shot, text, log, sleep, SIZE } from "./lib.mjs";
const { ctx, page } = await open(SIZE[0] < 500 ? { isMobile: true, hasTouch: true, deviceScaleFactor: 2 } : {});
const visit = async (path, name, tmax = 3000) => { const t = Date.now(); const r = await page.goto("https://hittheline.com" + path, { waitUntil: "load" }); await sleep(300); await shot(page, name); await shot(page, name + "-full", { full: true }); const d = await page.evaluate(() => ({ sh: document.documentElement.scrollHeight, sw: document.documentElement.scrollWidth, iw: innerWidth, h1: document.querySelector("h1")?.innerText, h1top: Math.round(document.querySelector("h1")?.getBoundingClientRect().top), h2: [...document.querySelectorAll("h2,h3")].map(h => `${h.innerText.slice(0, 50)}@${Math.round(h.getBoundingClientRect().top + scrollY)}`).slice(0, 40), n: document.querySelectorAll("a[href]").length, small: [...document.querySelectorAll("a[href]")].filter(a => { const r = a.getBoundingClientRect(); return r.height > 0 && r.height < 32; }).length })); log("INFO", `${path} status=${r.status()} ms=${Date.now() - t}`, d); if (tmax) log("INFO", "text", await text(page, tmax)); };
const full = false;
await visit("/championship/match/2026-12-05-norwich-city-vs-wrexham/", "h04-match-next", full ? 5000 : 0);
await visit("/championship/match/2026-11-28-preston-north-end-vs-norwich-city/", "h04-match-last", full ? 1500 : 0);
await visit("/championship/corners/", "h05-league-corners", full ? 1800 : 0);
await visit("/championship/streaks/", "h06-streaks", full ? 1500 : 0);
await visit("/championship/round/20/", "h07-round", full ? 1800 : 0);
await visit("/leagues/", "h08-leagues", full ? 1200 : 0);
await visit("/about/", "h08-about", full ? 2500 : 0);
await visit("/championship/form/", "h09-form", full ? 1200 : 0);
if (!full) { await visit("/", "h01-home", 0); await visit("/championship/", "h02-league", 0); await visit("/championship/norwich-city/corners/", "h03-team-corners", 0); }
const r = await page.goto("https://hittheline.com/championship/norwich-city/", { waitUntil: "load" }); log("INFO", "team root status", r.status()); await shot(page, "h03-team-root");
const r2 = await page.goto("https://hittheline.com/championship/norwich-city/corners-over-9-5/", { waitUntil: "load" }); log("INFO", "line page status", r2.status());
await ctx.close();
