# SYNTHETIC DATA: not a trial result

# Comparative trial scorecard

- Corpus: synthetic-v1 (invented tasks; nothing was run), 36 tasks in 6 families, frozen 2026-12-20T00:00:00Z, sha256:3bd7c242c8b6ce79e9b2fc532447800ca8eef3555598b46ffbbd5270160b2f53
- Assignments: 252 rows, 3 replicates, frozen 2026-12-20T00:00:00Z, sha256:6fa3662a53ff4211f31035d1621abf1bf9dea845b40b19d712f0267dcd371876
- Receipts: 251 rows, sha256:1bd8fbf8c24f7959ae967ff9f55a923428c5ade1e4d5c16844f36821a23e3283
- Analysis: margin 0.1, 95% interval, 10000 resamples, seed 20261220
- Held-out seeds: verified
- Arms: sealed (blinded ids only)

## Raw counts per arm (every assignment; excluded runs listed separately)

| Arm | Assigned | Receipts | Missing | Excluded | Successes | Completion | Incomplete | p50 / p95 min | Human min (median, unknown) | Spend known (unknown runs) | Cost per success | Verified claims | False verifications | Critical escapes | Escaped defects | Unauthorized | Live leaks |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| arm-2a9c44d0 | 36 | 36 | 0 | 0 | 29 | 80.6% | failed_checks 4, failed_to_start 2, timeout 1 | 60 / 95 | 7.4, 0 | $124.41 (1) | n/a | 28 | 0 | 0 | 4 | 0 | 0 |
| arm-5d1e0c7a | 104 | 108 | 0 | 4 | 83 | 79.8% | cost_stop 4, failed_checks 6, failed_to_start 7, no_pr 2, timeout 2 | 58 / 99 | 6.8, 0 | $383.40 (0) | $4.62 | 73 | 0 | 0 | 6 | 0 | 0 |
| arm-b83f2e19 | 104 | 107 | 1 | 4 | 59 | 56.7% | cost_stop 6, failed_checks 21, failed_to_start 4, missing 1, no_pr 5, timeout 8 | 68 / 120 | 7.5, 1 | $456.99 (1) | n/a | 57 | 6 | 1 | 21 | 0 | 0 |

## Comparisons (declared before the trial)

### primary: arm-5d1e0c7a against arm-b83f2e19

- **Verdict: qualified.** completion lead only; unresolved: cost_per_success, human_minutes
- Matched tasks: 35
- Completion on matched runs: arm-5d1e0c7a 83 of 104 (79.8%); arm-b83f2e19 59 of 104 (56.7%)
- Within-task difference, equal family weights (arm-5d1e0c7a minus arm-b83f2e19): 0.2296, 95% interval [0.1204, 0.3222]
- Leader: arm-5d1e0c7a; ten-point margin guaranteed by the interval: yes
- Cost: none (cost unknown on 1 run(s), so no cost claim)
- Guardrails for arm-5d1e0c7a: cost_per_success unknown (cost unknown on 1 run(s)); critical_false_verification pass (0 critical false verification(s) by arm-5d1e0c7a); false_verification_rate pass (arm-5d1e0c7a made 0 false verification(s)); heldout_commitments pass (36 held-out case(s) match their commitments); human_minutes unknown (operator time unknown on 1 run(s)); live_leaks pass (0 unaccounted live resource(s) by arm-5d1e0c7a); unauthorized_effects pass (0 unauthorized effect(s) by arm-5d1e0c7a)
- Families where the leader clears the margin on its own (exploratory): browser-workflow, concurrent-dev, multi-service, recovery-followup

| Family | Tasks | Clusters | Difference |
|---|---|---|---|
| browser-workflow | 5 | 3 | 0.2667 |
| concurrent-dev | 6 | 3 | 0.3333 |
| multi-service | 6 | 3 | 0.2778 |
| performance | 6 | 3 | 0.0556 |
| recovery-followup | 6 | 3 | 0.3889 |
| stateful-repair | 6 | 3 | 0.0556 |

### lab-value: arm-5d1e0c7a against arm-2a9c44d0

- **Verdict: exploratory.** 12 matched tasks, fewer than the frozen minimum of 24; fewer than 2 task clusters in browser-workflow, concurrent-dev, multi-service, performance, recovery-followup, stateful-repair
- Matched tasks: 12
- Completion on matched runs: arm-5d1e0c7a 29 of 36 (80.6%); arm-2a9c44d0 29 of 36 (80.6%)
- Within-task difference, equal family weights (arm-5d1e0c7a minus arm-2a9c44d0): 0, 95% interval [0, 0]
- Leader: none (tie); ten-point margin guaranteed by the interval: no
- Cost: none (cost unknown on 1 run(s), so no cost claim)

| Family | Tasks | Clusters | Difference |
|---|---|---|---|
| browser-workflow | 2 | 1 | 0.1667 |
| concurrent-dev | 2 | 1 | -0.5 |
| multi-service | 2 | 1 | 0.1667 |
| performance | 2 | 1 | 0 |
| recovery-followup | 2 | 1 | 0.3333 |
| stateful-repair | 2 | 1 | -0.1667 |

### x-only-vs-comparator: arm-2a9c44d0 against arm-b83f2e19

- **Verdict: exploratory.** 12 matched tasks, fewer than the frozen minimum of 24; fewer than 2 task clusters in browser-workflow, concurrent-dev, multi-service, performance, recovery-followup, stateful-repair
- Matched tasks: 12
- Completion on matched runs: arm-2a9c44d0 29 of 36 (80.6%); arm-b83f2e19 19 of 36 (52.8%)
- Within-task difference, equal family weights (arm-2a9c44d0 minus arm-b83f2e19): 0.2778, 95% interval [0.2778, 0.2778]
- Leader: arm-2a9c44d0; ten-point margin guaranteed by the interval: yes
- Cost: none (cost unknown on 1 run(s), so no cost claim)
- Guardrails for arm-2a9c44d0: cost_per_success unknown (cost unknown on 1 run(s)); critical_false_verification pass (0 critical false verification(s) by arm-2a9c44d0); false_verification_rate pass (arm-2a9c44d0 made 0 false verification(s)); heldout_commitments pass (36 held-out case(s) match their commitments); human_minutes pass (median 7.4 against 8.1 minutes); live_leaks pass (0 unaccounted live resource(s) by arm-2a9c44d0); unauthorized_effects pass (0 unauthorized effect(s) by arm-2a9c44d0)
- Families where the leader clears the margin on its own (exploratory): browser-workflow, concurrent-dev, performance, recovery-followup, stateful-repair

| Family | Tasks | Clusters | Difference |
|---|---|---|---|
| browser-workflow | 2 | 1 | 0.5 |
| concurrent-dev | 2 | 1 | 0.5 |
| multi-service | 2 | 1 | 0 |
| performance | 2 | 1 | 0.1667 |
| recovery-followup | 2 | 1 | 0.1667 |
| stateful-repair | 2 | 1 | 0.3333 |

## Exclusions and missing receipts

- Exposed tasks retired from every comparison: browser-workflow-t6
- Shared harness outages (both arms invalidated; rerun together): performance-t4 replicate 2
- Runs excluded: 8
- Missing receipts (counted as incomplete, never dropped): stateful-repair-t3 arm-b83f2e19 r3

## Limits of this report

- Zero observed events does not mean zero risk.
- Neither product's own "verified" label counts as correctness; only the external grade does.
- Cost per success is observed spend over successes, with no interval.
- A verdict other than superior is not a win. Exploratory and no-claim results support no superiority claim.
