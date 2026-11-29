# Toybox probe: GREEN

- code: `d52d339957` (ref origin/claude/refill-until-idle); report written 2026-11-29T04:39:16+00:00
- roles: stand-in (scripted, no model: products/toybox/standin.yaml)
- settings: product.template.yaml + profiles/throughput.yaml + profiles/throughput-b.yaml
- cycles: 2; scenarios: 48; passed: 48

| Scenario | Route | Task | Expected | Got | Verdict |
|---|---|---|---|---|---|
| Q01 | throughput: run 84 s, review 17 s | T-0001 | done; 1 run | done; runs 1; results done | ok |
| Q02 | throughput: run 99 s, review 15 s | T-0002 | done; 1 run | done; runs 1; results done | ok |
| Q03 | throughput: run 96 s, review 16 s | T-0003 | done; 1 run | done; runs 1; results done | ok |
| Q04 | throughput: run 98 s, review 29 s | T-0004 | done; 1 run | done; runs 1; results done | ok |
| Q05 | throughput: run 75 s, review 30 s | T-0005 | done; 1 run | done; runs 1; results done | ok |
| Q06 | throughput: run 63 s, review 15 s | T-0006 | done; 1 run | done; runs 1; results done | ok |
| Q07 | throughput: run 87 s, review 15 s | T-0007 | done; 1 run | done; runs 1; results done | ok |
| Q08 | throughput: run 101 s, review 24 s | T-0008 | done; 1 run | done; runs 1; results done | ok |
| Q09 | throughput: run 61 s, review 21 s | T-0009 | done; 1 run | done; runs 1; results done | ok |
| Q10 | throughput: run 62 s, review 26 s | T-0010 | done; 1 run | done; runs 1; results done | ok |
| Q11 | throughput: run 116 s, review 28 s | T-0011 | done; 1 run | done; runs 1; results done | ok |
| Q12 | throughput: run 98 s, review 16 s | T-0012 | done; 1 run | done; runs 1; results done | ok |
| Q13 | throughput: run 118 s, review 20 s | T-0013 | done; 1 run | done; runs 1; results done | ok |
| Q14 | throughput: run 81 s, review 17 s | T-0014 | done; 1 run | done; runs 1; results done | ok |
| Q15 | throughput: run 106 s, review 23 s | T-0015 | done; 1 run | done; runs 1; results done | ok |
| Q16 | throughput: run 77 s, review 15 s | T-0016 | done; 1 run | done; runs 1; results done | ok |
| Q17 | throughput: run 77 s, review 25 s | T-0017 | done; 1 run | done; runs 1; results done | ok |
| Q18 | throughput: run 68 s, review 21 s | T-0018 | done; 1 run | done; runs 1; results done | ok |
| Q19 | throughput: run 95 s, review 29 s | T-0019 | done; 1 run | done; runs 1; results done | ok |
| Q20 | throughput: run 91 s, review 20 s | T-0020 | done; 1 run | done; runs 1; results done | ok |
| Q21 | throughput: run 73 s, review 29 s | T-0021 | done; 1 run | done; runs 1; results done | ok |
| Q22 | throughput: run 72 s, review 24 s | T-0022 | done; 1 run | done; runs 1; results done | ok |
| Q23 | throughput: run 86 s, review 23 s | T-0023 | done; 1 run | done; runs 1; results done | ok |
| Q24 | throughput: run 101 s, review 15 s | T-0024 | done; 1 run | done; runs 1; results done | ok |
| Q25 | throughput: run 82 s, review 22 s | T-0025 | done; 1 run | done; runs 1; results done | ok |
| Q26 | throughput: run 92 s, review 16 s | T-0026 | done; 1 run | done; runs 1; results done | ok |
| Q27 | throughput: run 80 s, review 25 s | T-0027 | done; 1 run | done; runs 1; results done | ok |
| Q28 | throughput: run 78 s, review 15 s | T-0028 | done; 1 run | done; runs 1; results done | ok |
| Q29 | throughput: run 91 s, review 27 s | T-0029 | done; 1 run | done; runs 1; results done | ok |
| Q30 | throughput: run 80 s, review 20 s | T-0030 | done; 1 run | done; runs 1; results done | ok |
| Q31 | throughput: run 101 s, review 25 s | T-0031 | done; 1 run | done; runs 1; results done | ok |
| Q32 | throughput: run 103 s, review 28 s | T-0032 | done; 1 run | done; runs 1; results done | ok |
| Q33 | throughput: run 103 s, review 20 s, waits for Q02 | T-0033 | done; 1 run | done; runs 1; results done | ok |
| Q34 | throughput: run 77 s, review 27 s, waits for Q28 | T-0034 | done; 1 run | done; runs 1; results done | ok |
| Q35 | throughput: run 87 s, review 30 s, waits for Q19 | T-0035 | done; 1 run | done; runs 1; results done | ok |
| Q36 | throughput: run 67 s, review 19 s, waits for Q11 | T-0036 | done; 1 run | done; runs 1; results done | ok |
| Q37 | throughput: run 104 s, review 23 s, waits for Q03 | T-0037 | done; 1 run | done; runs 1; results done | ok |
| Q38 | throughput: run 119 s, review 24 s, waits for Q26 | T-0038 | done; 1 run | done; runs 1; results done | ok |
| Q39 | throughput: run 101 s, review 29 s, waits for Q20 | T-0039 | done; 1 run | done; runs 1; results done | ok |
| Q40 | throughput: run 110 s, review 25 s, waits for Q11 | T-0040 | done; 1 run | done; runs 1; results done | ok |
| Q41 | throughput: run 78 s, review 24 s, waits for Q13 | T-0041 | done; 1 run | done; runs 1; results done | ok |
| Q42 | throughput: run 107 s, review 23 s, waits for Q41 | T-0042 | done; 1 run | done; runs 1; results done | ok |
| Q43 | throughput: run 79 s, review 25 s, waits for Q02 | T-0043 | done; 1 run | done; runs 1; results done | ok |
| Q44 | throughput: run 106 s, review 19 s, waits for Q06 | T-0044 | done; 1 run | done; runs 1; results done | ok |
| Q45 | throughput: run 62 s, review 19 s, waits for Q31 | T-0045 | done; 1 run | done; runs 1; results done | ok |
| Q46 | throughput: run 89 s, review 25 s, waits for Q10 | T-0046 | done; 1 run | done; runs 1; results done | ok |
| Q47 | throughput: run 71 s, review 23 s, waits for Q04 | T-0047 | done; 1 run | done; runs 1; results done | ok |
| Q48 | throughput: run 87 s, review 19 s, waits for Q16 | T-0048 | done; 1 run | done; runs 1; results done | ok |

## Totals

| Measure | Value |
|---|---|
| Tasks accepted or closed after acceptance | 48 of 48 seeded (48 tasks in the store) |
| Executor runs / all role runs | 48 / 96 |
| Partial results | 0 (0.0 % of executor runs); unexpected: 0 |
| Idle minutes of developer seats inside cycles | 5 min (6.8 %) |
| Runs ended by a signal (exit 143 / 137) | 0 |
| dependency_dead on finished work | 0 |
| Cycle length, minutes | 13.3, 12.7 (max 13.3, limit 45) |
| team-heavy calls | 0: waited 0, started past a full queue 0, refused 0 |
| Refused commands in role runs | 0, of them by the product's own rules: 0 |
| Phase errors | 0 |
| Spent (the CLI's own figure; stand-in runs report $0.01 each) | $0.96 |
| Wall time of the cycles | 26.1 min |

## Red

Nothing.

## Throughput (the eight numbers of the note «cycles against a continuous queue»; minutes of the probe, scale 1:20)

| Number | Value |
|---|---|
| 1. Seat minutes without a run | 7.0 of 78.6 (9.0 %): 3 seats × 26.2 min of the probe, developer runs took 71.6 |
|    … `execute.left` events (ready tasks left at the end of an execute phase) | 1 events, 23 task entries |
| 2. Developer runs per hour of the probe | 109.9 (48 runs) |
| 3. Tasks merged / finished per hour | 109.9 / 109.9 (48 merged, 48 accepted or done, of 48) |
| 4. From «startable» to «taken», median / 90th percentile | 7.17 / 19.58 min |
| 5. From «merged» to «accepted», median / 90th percentile | 0.42 / 0.52 min |
| 6. Cycles; length, median / longest | 2; 13.35 / 13.35 min; between cycles 0.1 min in all |
| 7. PO runs | 0 |
| 8. Rules И1–И14 and the lifecycle table | not checked here: `violations()` needs the cycle object and runs in the dispatcher's tests. The probe's own checks are in «Red» above |
