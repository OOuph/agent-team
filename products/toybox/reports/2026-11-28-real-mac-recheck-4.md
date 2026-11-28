# Toybox probe: GREEN

- code: `a2e2ede6b9` + uncommitted changes; report written 2026-11-28T20:18:15+00:00
- roles: real (the claude CLI)
- settings: product.template.yaml + profiles/mac.yaml
- cycles: 1; scenarios: 4; passed: 4

| Scenario | Route | Task | Expected | Got | Verdict |
|---|---|---|---|---|---|
| S04 | developer, heavy run through the queue (team-heavy) | T-0001 | done; 1 run; the simulation went through team-heavy and was never refused | done; runs 1; results done | ok |
| S05 | game-designer, design document from the read-only checkout | T-0002 | accepted/done; 1 run; no partial | done; runs 1; results done | ok |
| S17 | analyst task | T-0003 | accepted/done; 1 run | done; runs 1; results done | ok |
| S18 | developer, a defect with a test (second seat at the same time) | T-0004 | done; 1 run | done; runs 1; results done | ok |

## Totals

| Measure | Value |
|---|---|
| Tasks accepted or closed after acceptance | 4 of 4 seeded (4 tasks in the store) |
| Executor runs / all role runs | 4 / 7 |
| Partial results | 0 (0.0 % of executor runs); unexpected: 0 |
| Idle minutes of developer seats inside cycles | 1 min (29.2 %) |
| Runs ended by a signal (exit 143 / 137) | 0 |
| dependency_dead on finished work | 0 |
| Cycle length, minutes | 2.3 (max 2.3, limit 45) |
| team-heavy calls | 6: waited 0, started past a full queue 0, refused 0 |
| Refused commands in role runs | 0, of them by the product's own rules: 0 |
| Phase errors | 0 |
| Spent (the CLI's own figure) | $0.92 |
| Wall time of the cycles | 2.3 min |

## Red

Nothing.
