# Toybox probe: GREEN

- code: `ec8eb36514` (ref origin/claude/fast-store-skip-waiting); report written 2026-11-29T03:28:27+00:00
- roles: stand-in (scripted, no model: products/toybox/standin.yaml)
- settings: product.template.yaml
- cycles: 1; scenarios: 4; passed: 4

| Scenario | Route | Task | Expected | Got | Verdict |
|---|---|---|---|---|---|
| S04 | developer, heavy run through the queue (team-heavy) | T-0001 | done; 1 run; the simulation went through team-heavy and was never refused | done; runs 1; results done | ok |
| S25 | outside the cycle, `team task prio` changes the priority of a waiting task | T-0002 | done; 1 run; the priority set from outside survives the cycle's own writes | done; runs 1; results done | ok |
| S26 | outside the cycle, `team task move` defers a waiting task before a seat takes it | T-0003 | deferred; 0 runs — the cycle does not start it from a stale «ready» | deferred; runs 0 | ok |
| S27 | outside the cycle, `team answer` closes the owner's question; the task comes back to ready and is done | T-0004 | done; 1 run; the question is answered | done; runs 1; results done | ok |

## Totals

| Measure | Value |
|---|---|
| Tasks accepted or closed after acceptance | 3 of 4 seeded (4 tasks in the store) |
| Executor runs / all role runs | 3 / 6 |
| Partial results | 0 (0.0 % of executor runs); unexpected: 0 |
| Idle minutes of developer seats inside cycles | 0 min (6.9 %) |
| Runs ended by a signal (exit 143 / 137) | 0 |
| dependency_dead on finished work | 0 |
| Cycle length, minutes | 0.5 (max 0.5, limit 45) |
| team-heavy calls | 1: waited 0, started past a full queue 0, refused 0 |
| Refused commands in role runs | 0, of them by the product's own rules: 0 |
| Phase errors | 0 |
| Spent (the CLI's own figure; stand-in runs report $0.01 each) | $0.06 |
| Wall time of the cycles | 0.5 min |

## Red

Nothing.
