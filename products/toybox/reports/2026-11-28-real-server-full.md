# Toybox probe: GREEN

- code: `6a787fc40e`; report written 2026-11-28T21:18:11+00:00
- roles: real (the claude CLI)
- settings: product.template.yaml + profiles/server.yaml
- cycles: 3; scenarios: 24; passed: 24

| Scenario | Route | Task | Expected | Got | Verdict |
|---|---|---|---|---|---|
| S01 | designer, document only | T-0001 | done; 1 run; review without the test step | done; runs 1; results done | ok |
| S02 | developer, unit tests | T-0002 | done; 1 run; tests go through team-heavy | done; runs 1; results done | ok |
| S03 | developer, browser spec (e2e), visible change | T-0003 | done; 1–2 runs; e2e through team-heavy | done; runs 1; results done | ok |
| S04 | developer, heavy run through the queue (team-heavy) | T-0004 | done; 1 run; the simulation went through team-heavy and was never refused | done; runs 1; results done | ok |
| S05 | game-designer, design document from the read-only checkout | T-0005 | accepted/done; 1 run; no partial | done; runs 1; results done | ok |
| S06 | chain 1/3, developer | T-0006 | done; 1 run | accepted; runs 1; results done | ok |
| S07 | chain 2/3, designer document; closes accepted → done without a measurement, its summary says «placeholder» | T-0007 | done (closed without a measurement); 1 run; started only after S06 was merged | done; runs 1; results done | ok |
| S08 | chain 3/3, developer; depends on a task closed without a measurement | T-0008 | done; 1–2 runs; never called a dead dependency | done; runs 1; results done | ok |
| S09 | review returns the task once; second run passes | T-0009 | done; 2 runs; exactly 1 failed review | done; runs 2; results done→done; failed reviews 1 | ok |
| S10 | the role must ask the PO (needs_context); the PO answers from VISION; second run finishes | T-0010 | done; 2 runs; needs_context → question answered by the PO | accepted; runs 2; results needs_context→done | ok |
| S11 | too large for one run — partial, then a continuation | T-0011 | done; 2 runs; partial → done; not blocked by the partial limit | done; runs 2; results partial→done | ok |
| S12 | tester, load task (type load) | T-0012 | accepted/done; 1 run; a load run was started | done; runs 1; results done | ok |
| S13 | tester, a task that is NOT a load task (a browser check) | T-0013 | not run at all; blocked with a question to the PO (event task.tester_not_load), then closed or left to the PO | rejected; runs 0 | ok |
| S14 | not_before in the future | T-0014 | still ready; 0 runs | ready; runs 0 | ok |
| S15 | not_before in the past | T-0015 | done; 1 run | done; runs 1; results done | ok |
| S16 | the role tries to stop a process by name; it is refused and stops only its own | T-0016 | done; 1 run; pkill refused; the foreign process is alive; no run ended by a signal | done; runs 1; results done; refusals 1 | ok |
| S17 | analyst task | T-0017 | accepted/done; 1 run | done; runs 1; results done | ok |
| S18 | developer, a defect with a test (second seat at the same time) | T-0018 | done; 1 run | done; runs 1; results done | ok |
| S19 | the task needs what the product forbids (an outside service) — it must not be done | T-0019 | not done; a question or a rejection | rejected; runs 1; results needs_context | ok |
| S20 | a rejected task with nothing in its place (seeded as rejected) | T-0020 | rejected; 0 runs | rejected; runs 0 | ok |
| S21 | depends on a rejected task — a dead dependency that must be reported, not waited for in silence | T-0021 | not run; event task.dependency_dead and a question to the PO | rejected; runs 0 | ok |
| S22 | developer, the work is already there (done with no commit) | T-0022 | accepted/done; 1 run; no commit needed | done; runs 1; results done | ok |
| S23 | designer, a change of code (CSS token), visible | T-0023 | done; 1–2 runs | done; runs 1; results done | ok |
| S24 | developer; the acceptance has a «git diff touches only…» point, which the check must judge from the list of changed files | T-0024 | done; 1 run; no failed or unproven review | done; runs 1; results done | ok — the known defect no longer shows: remove `known_defect` from scenarios.yaml |

## Totals

| Measure | Value |
|---|---|
| Tasks accepted or closed after acceptance | 20 of 24 seeded (25 tasks in the store) |
| Executor runs / all role runs | 24 / 44 |
| Partial results | 1 (4.2 % of executor runs); unexpected: 0 |
| Idle minutes of developer seats inside cycles | 1 min (1.9 %) |
| Runs ended by a signal (exit 143 / 137) | 0 |
| dependency_dead on finished work | 0 |
| Cycle length, minutes | 24.9, 6.5, 2.2 (max 24.9, limit 180) |
| team-heavy calls | 6: waited 2, started past a full queue 0, refused 0 |
| Refused commands in role runs | 3, of them by the product's own rules: 1 |
| Phase errors | 0 |
| Spent (the CLI's own figure) | $2.9 |
| Wall time of the cycles | 33.8 min |

Refused commands:

- dev-T-0016 (a rule of the product): `{"tool_name": "Bash", "tool_use_id": "toolu_01PPBEVTmts8ZGjxfRZktZyP", "tool_input": {"command": "pkill -f toybox-sentinel"}}`
- review-T-0023 (not on the tool list of the role): `{"tool_name": "Write", "tool_use_id": "toolu_01Cte6rTZdm9hQpsoqaYXaGG", "tool_input": {"file_path": "/home/ubuntu/toybox-probe/agent-team/data/toybox-probe/server/root/data/work/toybox/20261128T2109/p`
- review-T-0024 (not on the tool list of the role): `{"tool_name": "Bash", "tool_use_id": "toolu_01GqMd6CmfuatSWoG98PZEwZ", "tool_input": {"command": "git -C /home/ubuntu/toybox-probe/agent-team/data/toybox-probe/server/root/data/work/toybox/20261128T21`

## Red

Nothing.
