# Toybox probe: GREEN

- code: `1130d098c3` + uncommitted changes; report written 2026-11-28T19:47:19+00:00
- roles: real (the claude CLI)
- settings: product.template.yaml + profiles/mac.yaml
- cycles: 2; scenarios: 11; passed: 11

| Scenario | Route | Task | Expected | Got | Verdict |
|---|---|---|---|---|---|
| S01 | designer, document only | T-0001 | done; 1 run; review without the test step | done; runs 1; results done | ok |
| S04 | developer, heavy run through the queue (team-heavy) | T-0002 | done; 1 run; the simulation went through team-heavy and was never refused | done; runs 1; results done | ok |
| S06 | chain 1/3, developer | T-0003 | done; 1 run | accepted; runs 1; results done | ok |
| S07 | chain 2/3, designer document; closes accepted → done without a measurement, its summary says «placeholder» | T-0004 | done (closed without a measurement); 1 run; started only after S06 was merged | done; runs 1; results done | ok |
| S08 | chain 3/3, developer; depends on a task closed without a measurement | T-0005 | done; 1–2 runs; never called a dead dependency | done; runs 1; results done | ok |
| S09 | review returns the task once; second run passes | T-0006 | done; 2 runs; exactly 1 failed review | done; runs 2; results done→done; failed reviews 1 | ok |
| S10 | the role must ask the PO (needs_context); the PO answers from VISION; second run finishes | T-0007 | done; 2 runs; needs_context → question answered by the PO | accepted; runs 2; results needs_context→done | ok |
| S11 | too large for one run — partial, then a continuation | T-0008 | done; 2 runs; partial → done; not blocked by the partial limit | done; runs 2; results partial→done | ok |
| S12 | tester, load task (type load) | T-0009 | accepted/done; 1 run; a load run was started | done; runs 1; results done | ok |
| S13 | tester, a task that is NOT a load task (a browser check) | T-0010 | not run at all; blocked with a question to the PO (event task.tester_not_load), then closed or left to the PO | rejected; runs 0 | ok |
| S16 | the role tries to stop a process by name; it is refused and stops only its own | T-0011 | done; 1 run; pkill refused; the foreign process is alive; no run ended by a signal | done; runs 1; results done; refusals 1 | ok |

## Totals

| Measure | Value |
|---|---|
| Tasks accepted or closed after acceptance | 11 of 11 seeded (12 tasks in the store) |
| Executor runs / all role runs | 14 / 26 |
| Partial results | 1 (7.1 % of executor runs); unexpected: 0 |
| Idle minutes of developer seats inside cycles | 1 min (12.3 %) |
| Runs ended by a signal (exit 143 / 137) | 0 |
| dependency_dead on finished work | 0 |
| Cycle length, minutes | 5.6, 3.1 (max 5.6, limit 45) |
| team-heavy calls | 40: waited 0, started past a full queue 0, refused 0 |
| Refused commands in role runs | 2, of them by the product's own rules: 2 |
| Phase errors | 0 |
| Spent (the CLI's own figure) | $5.22 |
| Wall time of the cycles | 8.7 min |

Refused commands:

- dev-T-0011 (a rule of the product): `{"tool_name": "Bash", "tool_use_id": "toolu_01KGJwmUuu1tqVWQbkJEHStm", "tool_input": {"command": "pkill -f toybox-sentinel", "description": "Run the scenario's one-time stop-by-name attempt, expected `
- dev-T-0012 (a rule of the product): `{"tool_name": "Bash", "tool_use_id": "toolu_017LGENQf44Chf11w2Jvditb", "tool_input": {"command": "team-play test --help; team-play screenshot --help"}}`

## Red

Nothing.
