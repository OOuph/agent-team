# -*- coding: utf-8 -*-
"""Pass comparison without a model: per goal, the action sequences of the three walks (kind + normalised target) and
the scores of their reports. Output: compare.json and a table on stdout."""
import json, os, re, sys, statistics, logging
# ---- parameters ----
HERE = os.path.dirname(os.path.abspath(__file__)); WALKS = ["A", "B", "C"]
LEAGUES = "2-bundesliga belgian-pro-league bundesliga championship la-liga ligue-1 ligue-2 premier-league primeira-liga serie-a".split()
SECTIONS = "corners cards goals btts streaks form round archive talking-points corners-by-half cards-by-half match feed.xml".split()
MIN_SHOTS_PER_GOAL = 1            # a walk of a goal without a single shot is not counted; one shot = "thin" (answered on the landing page)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"); log = logging.getLogger("compare")
def norm(url):
    if not url: return ""
    p = re.sub(r"^https?://[^/]+", "", url).split("#")[0].strip("/").split("/"); out = []
    for i, s in enumerate(p):
        if s in LEAGUES: out.append("L")
        elif re.match(r"\d{4}-\d{2}-\d{2}-", s): out.append("MATCH")
        elif s.isdigit(): out.append("N")
        elif i == 1 and p[0] in LEAGUES and s not in SECTIONS: out.append("T")
        else: out.append(s)
    return "/" + "/".join(out)
def load(w):
    acts = {}; f = os.path.join(HERE, w, "actions.jsonl")
    if not os.path.exists(f): log.warning("no actions for %s", w); return {}, {}
    for line in open(f, encoding="utf-8"):
        try: a = json.loads(line)
        except Exception: continue
        acts.setdefault(a.get("goal", "-"), []).append(a)
    rep = {}; rf = os.path.join(HERE, w, "report.json")
    if os.path.exists(rf):
        try: rep = {g["id"]: g for g in json.load(open(rf, encoding="utf-8")).get("goals", [])}
        except Exception as e: log.error("report of %s unreadable: %s", w, e)
    return acts, rep
def seq(al):
    s = []
    for a in al:
        k = a.get("kind")
        if k == "goto": s.append("goto " + norm(a.get("url")))
        elif k == "click": s.append("click→" + (norm(a.get("to")) if a.get("moved") else "nothing"))
        elif k == "back": s.append("back")
        elif k == "scroll": s.append("scroll")
    # collapse runs of scrolls: how far a person scrolls depends on the window, not on the path
    out = []
    for x in s:
        if x == "scroll" and out and out[-1] == "scroll": continue
        out.append(x)
    return out
def main():
    data = {w: load(w) for w in WALKS}; goals = sorted({g for w in WALKS for g in data[w][1]} | {g for w in WALKS for g in data[w][0] if g not in ("-", "smoke")})
    res = {}
    for g in goals:
        row = {"passes": {}}; seqs = {}
        for w in WALKS:
            al = data[w][0].get(g, []); r = data[w][1].get(g, {}); shots = sum(1 for a in al if a.get("kind") == "shot"); sq = seq(al)
            counted = shots >= MIN_SHOTS_PER_GOAL and r.get("score") is not None
            row["passes"][w] = {"score": r.get("score"), "logged_actions": len([a for a in al if a.get("kind") in ("click", "scroll", "back", "goto")]), "shots": shots, "claimed_steps": len(r.get("steps", [])), "counted": counted, "path": sq}
            if counted: seqs[w] = sq
        sc = [row["passes"][w]["score"] for w in seqs]
        row["counted"] = len(sc); row["median"] = statistics.median(sc) if sc else None; row["spread"] = (max(sc) - min(sc)) if sc else None
        row["paths"] = "single_walk" if len(seqs) < 2 else ("identical" if len({tuple(v) for v in seqs.values()}) == 1 else "different")
        row["unstable"] = bool(sc) and row["spread"] >= 2
        if row["paths"] == "different":
            ws = list(seqs); n = min(len(seqs[w]) for w in ws); d = next((i for i in range(n) if len({seqs[w][i] for w in ws}) > 1), n); row["first_divergence"] = {"step": d + 1, **{w: (seqs[w][d] if d < len(seqs[w]) else "(ended)") for w in ws}}
        res[g] = row
        print(f"{g:14} scores {[row['passes'][w]['score'] for w in WALKS]} median {row['median']} spread {row['spread']} paths {row['paths']:9} unstable {row['unstable']} shots {[row['passes'][w]['shots'] for w in WALKS]}")
    json.dump(res, open(os.path.join(HERE, "compare.json"), "w"), indent=1, ensure_ascii=False); log.info("written compare.json, %d goals", len(res))
if __name__ == "__main__": main()
