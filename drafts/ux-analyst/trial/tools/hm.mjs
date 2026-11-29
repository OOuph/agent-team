// Before/after mock-ups of Hit the Line: the LIVE page is loaded, its copy in this browser is edited (DOM/CSS), a screenshot is taken. The site is not touched.
import { open, log, sleep, SHOTS, SIZE } from "./lib.mjs";
import { join } from "node:path";
const PHONE = SIZE[0] < 500;
const { ctx, page } = await open(PHONE ? { isMobile: true, hasTouch: true, deviceScaleFactor: 2 } : {});
const H = "https://hittheline.com";
const snap = async (name, y = 0) => { await page.evaluate((y) => scrollTo(0, y), y); await sleep(250); await page.screenshot({ path: join(SHOTS, `ba-${name}-${SIZE[0]}x${SIZE[1]}.png`) }); log("INFO", "ba", name); };
const NAV_CSS = `header.site .wrap{display:flex;align-items:center;gap:16px;padding-top:8px;padding-bottom:8px;flex-wrap:nowrap}
 nav.leagues{flex:1;min-width:0} nav.leagues ul{display:flex!important;flex-wrap:nowrap!important;overflow-x:auto;gap:2px;grid-template-columns:none!important;scrollbar-width:none}
 nav.leagues li{flex:0 0 auto} nav.leagues a{white-space:nowrap;padding:8px 10px!important;font-size:14px!important;min-height:0!important}`;
const NEXT = `<a class="mock-next" href="/championship/match/2026-12-05-norwich-city-vs-wrexham/" style="display:flex;align-items:center;justify-content:space-between;gap:12px;margin:14px 0 4px;padding:12px 14px;border:1px solid #0f5c44;border-radius:10px;background:#eaf3ee;text-decoration:none;color:#14231c">
 <span><b style="font-family:inherit">Next match · Sat 5 Dec · Norwich City v Wrexham (home)</b><br><span style="font-size:14px;color:#4a5a52">Against equals: over 9.5 corners in 7 of 15. Both teams on every line →</span></span><span style="font-weight:700;color:#0f5c44;white-space:nowrap">Match preview ›</span></a>`;
if (!PHONE) {
  // A: team page, first screen: the answer above the photo, one-row league nav
  await page.goto(H + "/championship/norwich-city/corners/", { waitUntil: "load" }); await snap("hA-team-first-before");
  await page.addStyleTag({ content: NAV_CSS });
  await page.evaluate(() => { const a = document.querySelector("section.answer"); const f = a.querySelector("figure.ph-hero"); a.appendChild(f); f.style.marginTop = "16px"; });
  await snap("hA-team-first-after");
  // B: next match link near the answer
  await page.goto(H + "/championship/norwich-city/corners/", { waitUntil: "load" });
  const y = await page.evaluate(() => Math.round(document.querySelector(".equals-teaser").getBoundingClientRect().top + scrollY - 420)); await snap("hB-next-before", y);
  await page.evaluate((html) => { document.querySelector(".equals-teaser").outerHTML = html; }, NEXT); await snap("hB-next-after", y);
  // C: league page: teams first, rounds folded
  await page.goto(H + "/championship/", { waitUntil: "load" }); await snap("hC-league-before");
  await page.evaluate(() => {
    const boxes = [...document.querySelectorAll("section.box")]; const sum = boxes.find(b => b.querySelector("h2")?.innerText === "Summaries"); const teams = boxes.find(b => b.querySelector("h2")?.innerText === "Teams");
    const g = document.createElement("section"); g.className = "box"; g.innerHTML = `<header><h2>Teams</h2><p class="note">24 · pick a team</p></header><div style="display:grid;grid-template-columns:repeat(4,1fr);gap:6px;padding:12px 16px 16px"></div>`;
    for (const li of teams.querySelectorAll("li")) { const t = li.querySelector(".team"); const href = li.querySelector("a").getAttribute("href"); const a = document.createElement("a"); a.href = href; a.style.cssText = "display:flex;align-items:center;gap:8px;padding:7px 8px;border:1px solid #dfe6e1;border-radius:8px;text-decoration:none;color:#14231c;font-weight:600;font-size:15px;background:#fff"; a.innerHTML = t.innerHTML; g.querySelector("div").appendChild(a); }
    sum.parentNode.insertBefore(g, sum); teams.remove();
    const lis = [...sum.querySelectorAll("li")]; const rounds = lis.filter(li => /round \d+$/.test(li.innerText.trim())); const d = document.createElement("li"); d.innerHTML = `<a href="#rounds">Championship: all 20 rounds</a>`; rounds[0].parentNode.insertBefore(d, rounds[0]); rounds.forEach(r => r.remove());
    const ul = sum.querySelector("ul"); const keep = [...ul.children]; const order = keep.filter(li => !/round/.test(li.innerText)).concat(keep.filter(li => /round/.test(li.innerText))); // stats first, rounds after
    order.forEach(li => ul.appendChild(li));
  });
  await snap("hC-league-after");
  // D: home: upcoming matches + find a team, before the photo
  await page.goto(H + "/", { waitUntil: "load" }); await snap("hD-home-before");
  await page.addStyleTag({ content: NAV_CSS });
  await page.evaluate(() => {
    const h = [...document.querySelectorAll("h2,h3,p")].find(e => /Ground of the day/.test(e.innerText) && e.innerText.length < 30);
    const s = document.createElement("section"); s.className = "box"; s.style.marginBottom = "16px";
    const m = [["Sat 5 Dec", "Norwich City v Wrexham", "/championship/match/2026-12-05-norwich-city-vs-wrexham/", "over 9.5 corners: 9 of 18 · 7 of 18"], ["Sat 5 Dec", "Middlesbrough v Derby County", "/championship/match/2026-12-05-middlesbrough-vs-derby-county/", "both teams on every line"], ["Sat 5 Dec", "Watford v Millwall", "/championship/match/2026-12-05-watford-vs-millwall/", "both teams on every line"]];
    s.innerHTML = `<header><h2>Next matches</h2><p class="note">Championship · <a href="/championship/">all leagues above</a></p></header><ul class="links">${m.map(x => `<li><a href="${x[2]}"><span><span style="color:#4a5a52;font-weight:400">${x[0]} · </span>${x[1]}<span style="color:#4a5a52;font-weight:400"> — ${x[3]}</span></span></a></li>`).join("")}</ul>
      <div style="padding:10px 16px 14px;border-top:1px solid #e6ece8"><b>Find a team:</b> <a href="/championship/#teams">Championship</a> · <a href="/premier-league/#teams">Premier League</a> · <a href="/la-liga/#teams">La Liga</a> · <a href="/serie-a/#teams">Serie A</a> · <a href="/bundesliga/#teams">Bundesliga</a> · <a href="/leagues/">all 10 leagues</a></div>`;
    h.parentNode.insertBefore(s, h);
  });
  await snap("hD-home-after");
  // E: match page: human date, linked teams, jump links
  await page.goto(H + "/championship/match/2026-12-05-norwich-city-vs-wrexham/", { waitUntil: "load" }); await snap("hE-match-before");
  await page.addStyleTag({ content: NAV_CSS });
  await page.evaluate(() => {
    document.querySelector(".lede").innerHTML = `Championship · <b>Saturday 5 December 2026</b> · Carrow Road (Norwich City at home)`;
    const j = document.createElement("p"); j.style.cssText = "display:flex;gap:8px;flex-wrap:wrap;margin:10px 0 4px"; j.innerHTML = ["Key lines", "Runs on the line", "Against equals", "Runs at stake", "All lines"].map(t => `<a href="#" style="padding:6px 12px;border:1px solid #cfdad3;border-radius:999px;background:#fff;text-decoration:none;font-weight:600;font-size:14px;color:#0f5c44">${t}</a>`).join(""); document.querySelector(".pagehead").appendChild(j);
    const ths = document.querySelectorAll("section.box table thead th"); const c = (slug, name) => `<a href="/championship/${slug}/corners/" style="display:inline-flex;align-items:center;gap:8px;color:#0f5c44"><img src="/img/crests/championship/${slug}-64.png" width="24" height="24" alt="">${name} ›</a>`;
    ths[1].innerHTML = c("norwich-city", "Norwich City"); ths[2].innerHTML = c("wrexham", "Wrexham");
  });
  await snap("hE-match-after");
} else {
  // F: phone: the nav takes half of the first screen; the answer is on the second
  await page.goto(H + "/championship/norwich-city/corners/", { waitUntil: "load" }); await snap("hF-phone-before");
  await page.addStyleTag({ content: NAV_CSS + ` header.site .wrap{flex-direction:column;align-items:stretch;gap:6px}` });
  await page.evaluate((html) => { const a = document.querySelector("section.answer"); const f = a.querySelector("figure.ph-hero"); a.appendChild(f); f.style.marginTop = "16px"; document.querySelector(".equals-teaser").outerHTML = html; }, NEXT.replace("justify-content:space-between", "justify-content:space-between;flex-wrap:wrap"));
  await snap("hF-phone-after");
}
await ctx.close();
