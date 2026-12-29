# Optimization experiments under measured noise (X-LAB packet 15)

`integrations/web/experiments.py` (standard library) decides whether a performance change is real. It runs paired, interleaved trials against measured noise, with a predeclared margin, held-out confirmation, a retest on the integrated head, and a spend ledger.

## Declaring an experiment

The spec is fixed when the experiment is declared. Its digest is what the owner approves in the project store (`approval.record`, subject `experiment:<id>`). Nothing runs without that approval, and a changed spec is a new experiment that needs its own.

| Field | Meaning |
|---|---|
| `metric` | The primary metric, `{name, direction: lower\|higher}` |
| `constraints` | At least one: `{output, equals: "baseline"}` (the candidate does the same work as its paired base trial) or `{output, max}` (for example, no errors) |
| `command` | The measurement command, an argument list with `{machine}`, `{revision}`, `{seed}`, `{trial}`; no shell |
| `min_effect` | The minimum relative gain that counts, for example 0.05 |
| `baseline_repeats` | Base-against-base pairs per development seed, to measure the noise |
| `repeats` | Pairs per seed per hypothesis |
| `dev_seeds`, `confirm_seeds`, `retest_seeds` | Development, confirmation (must not overlap development) and retest workloads |
| `machines` | Where trials run; every machine must report the same profile |
| `spend_limit_usd`, `trial_seconds_max` | The spending limit and one trial's longest time |
| `patience` | How many hypotheses in a row may bring no gain before selection stops |
| `base`, `hypotheses` | The base revision and the candidates (`{id, revision, description}`) |

## How it decides

1. **Calibrate.** Base against base on the development seeds. The spread of those paired differences is the measured noise.
2. **Select.** Each hypothesis is run against the base on the development seeds.
   - A candidate must keep every constraint in every pair.
   - The lower bound of its mean gain must clear the margin: mean − 2·max(own spread, measured noise)/√pairs.
   - The largest gain that clears is selected; every other hypothesis is logged with why it was discarded.
   - Selection stops early (plateau) after `patience` hypotheses in a row bring no gain of at least the margin over the best so far.
3. **Confirm, once.** The selected candidate runs on the confirmation seeds, which nothing has touched before. A second confirmation can never be attempted.
4. **Retest.** The integrated head runs against the base on the retest seeds.
   - A confident regression (upper bound below zero) blocks acceptance.
   - So does a broken constraint (lost work counts as a regression).
   - So does a gain that no longer clears the margin.

**Pairing and interleaving.** Each pair is the base and the candidate on one machine, back to back. The order alternates from pair to pair (AB, BA, …), so a slow drift of the machine cancels, and a seed's own workload is shared by both arms.

## The ledger

Every trial is recorded in the experiment's ledger and as a spend receipt in the project store, under one runner reservation for the spending limit. That covers base and candidate trials, discarded hypotheses, and missing measurements (charged at the trial's longest time). A trial that could take the spend past the limit is not started.

What is not spent yet stays held against the project's ceiling, trial after trial, so no other work can take it. The rest is given back once, when the experiment is over: at its result, after the retest when it was confirmed, or when the owner cancels it.

## Results

Each result has its own meaning:

| Result | Meaning |
|---|---|
| PROMOTED | Cleared on unseen seeds and kept on the integrated head. A recommendation: merging stays with people |
| CONFIRMED | Cleared on unseen seeds; waiting for the retest |
| NO_EFFECT | No hypothesis cleared the margin against the measured noise |
| PLATEAU | Stopped early, with several hypotheses in a row bringing no gain and none clearing |
| REJECTED_CORRECTNESS | Only candidates that broke a constraint (less work, errors) were faster |
| NOT_CONFIRMED | Selected on development seeds, not confirmed on unseen ones |
| REGRESSION_AFTER_INTEGRATION | The integrated head is worse, or breaks a constraint |
| IMPROVEMENT_LOST | The integrated head no longer clears the margin |
| BUDGET_EXHAUSTED | The next trial could have passed the limit |
| MISSING_MEASUREMENT | A measurement the decision needs is missing |
| CANCELLED | The owner cancelled (`cancel`); trials already run stay in the ledger |

## Fixtures

`lab_fixtures/perf/latency.json` (request latency, lower is better) and `cpu.json` (throughput per CPU second, higher is better) are synthetic. `sim.py` measures them deterministically, from a hash of fixture, machine, revision, seed and trial. Each fixture models:
- a per-seed workload;
- a small per-machine factor;
- slow drift;
- trial noise.

The latency variants are:
- base;
- a no-op;
- a faster change that drops a fifth of the work;
- a faster change that fails requests;
- a real 12% improvement;
- a real 8% improvement;
- a 2% improvement (under the margin);
- a change tuned to the development seeds;
- integrated heads that keep the gain or regress;
- a build whose benchmark prints nothing.

`python3 sim.py measure …` is a measurement command; `CommandRunner` runs such a command, and the tests use it on the CPU fixture.

## Not wired yet

- **No lab runner.** No runner executes the command on lab machines (packet 06's pools); only the in-process simulator and the local `CommandRunner` exist.
- **No coordinator link.** The integrated head is passed in by hand; the coordinator (packet 10) does not call `retest` yet.
- **No dashboard view.** Experiments are not shown on the dashboard yet.
