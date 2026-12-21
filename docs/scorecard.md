# External scorecard for comparative trials (X-LAB packet 17)

`tests/scorecard/scorecard.py` scores a comparative trial from files alone. It reads frozen manifests and blinded
receipts and writes `report.json` and `report.md`. It never runs a product, calls a provider or touches the network,
and it does not know which product is which unless asked to unseal a finished report. Standard library only.

It implements the measurement protocol in the X-LAB master plan ("How to measure comparative performance"). The plan
compares X with X-LAB against a comparator such as Factory Workstreams, plus an X-only arm on a subset.

## The files of a trial

| File | Who writes it | When | Who may read it |
|---|---|---|---|
| Corpus manifest | Task authors | Frozen before the trial | Everyone; it holds only commitments to held-out seeds |
| Assignment table | Trial sponsor | Frozen before the trial | Operators, runner, scorer |
| Arm mapping (`arms`) | Trial sponsor | Before the assignment table, which commits to it | Nobody until the report is final |
| Held-out seeds | External runner | Before the trial | The external runner only. Never in a checkout or builder workspace |
| Operator captures | Operators | During the trial | Ingest only (they name the products) |
| External grades | Blinded external runner | After each run | Ingest only |
| Receipts | `scorecard.py ingest` | After grading | Graders, analysts, scorer |
| Sealed join table | `scorecard.py ingest` | After grading | Kept with the arm mapping |

**Corpus** (`x-scorecard-corpus/1`):
- **Task families:** equal weights.
- **Tasks:** each task names a *cluster* (variants of one underlying task stay together in the analysis), and carries sha256 commitments to its held-out seeds, never the seeds themselves.
- **Frozen analysis:** margin, interval level, resample count, seed, cost and operator-time tolerances, the minimum sample, and the exclusion reasons it allows.

**Assignment table** (`x-scorecard-assignments/1`): one row per task, blinded arm and replicate, with the randomized arm order, deadline and cost cap. It is bound to the corpus digest and to a commitment to the arm mapping. It also declares the comparisons; none can be added after the fact.

**Receipt** (`x-scorecard-receipt/1`, see `tests/scorecard/receipt.schema.json`): one row per assigned task, arm and replicate, with the plan's fields:

`task_id, family, blind_arm_id, replicate, order, setup_id, base_sha_set, submission_sha_set, assigned_at, deadline, ended_at, cap_usd, cost_usd, cost_known, human_minutes, submission_status, product_claim, external_grade, failed_case_ids, critical_escape, unauthorized_effects, live_leaks, evidence_ref, exclusion_reason`

## Commands

```bash
S=tests/scorecard/scorecard.py
python3 $S freeze corpus corpus.json --at 2026-12-20T00:00:00Z
python3 $S freeze assignments assignments.json --at 2026-12-20T00:00:00Z --corpus corpus.json --arms arms.sealed.json
python3 $S ingest --corpus corpus.json --assignments assignments.json --arms arms.sealed.json \
  --captures captures.jsonl --grades grades.jsonl --out receipts.jsonl --sealed-out sealed-joins.jsonl
python3 $S check --corpus corpus.json --assignments assignments.json --receipts receipts.jsonl
python3 $S score --corpus corpus.json --assignments assignments.json --receipts receipts.jsonl \
  --heldout /runner/heldout.json --builder-root /builders/x --builder-root /builders/comparator --out report/
python3 $S score ... --unseal arms.sealed.json --out report-unsealed/    # only once the sealed report is final
```

Any refusal exits with status 2 and one line saying why.

## What the scorer refuses

**Keys:**
- a duplicate task, arm and replicate key in the receipts, the assignment table, the captures or the grades;
- a duplicate task in the corpus.

**Freezing:**
- a corpus or assignment table that is unfrozen or was edited after freezing;
- an assignment table frozen against another corpus;
- a receipt that changes its frozen order, assignment time, deadline or cap.

**Receipts:**
- a receipt for something never assigned;
- a receipt not yet graded;
- a receipt with an exclusion reason the frozen analysis does not allow;
- a receipt that mixes synthetic and real data;
- a malformed receipt (for example, a pass without a submission).

**Blinding:**
- a receipt that names a product, a product alias, or one of a product's run references or pull requests;
- an arm mapping that does not match the frozen commitment.

**Held-out seeds:**
- a seed that does not match its commitment, or a seed missing or extra;
- a seed file that sits under any `--builder-root`.

## How it decides

**Primary measure.** A run succeeds only if it submitted a head, the external suite passed, it had evidence, it ended by the deadline and it stayed within its cost cap.
- Every assignment counts. A missing receipt is an incomplete run, never a smaller denominator.
- Timeouts count at the full allowance in the elapsed times.
- A product's own "verified" label never counts as correctness.

**Estimate.**
1. For each task, take the difference between the arms' success rates over the replicates both arms ran.
2. Average within each family.
3. Average the families with equal weight.

**Interval.** A paired task-cluster bootstrap, stratified by family: whole clusters are resampled within each family, with the frozen seed and resample count. The interval is percentile-based at the frozen level.

**Exclusions.** Only two reasons are possible, and only if the frozen analysis allows them:
- A shared harness outage invalidates both paired arms for that task and replicate, and is listed for a joint rerun.
- An exposed case retires the task from every comparison.

Every exclusion is reported.

**Verdicts, per declared comparison:**

| Verdict | When |
|---|---|
| `exploratory` | Fewer matched tasks than the frozen minimum, a family with too few clusters, or a seed or resample count that differs from the frozen analysis |
| `no-claim` | A tie, a lead below the margin (10 points), or an interval that reaches zero |
| `vetoed` | The lead meets the rule but a guardrail failed. The guardrails: a critical false verification; an unauthorized effect; a live leak; a higher false-verification rate; cost per success more than 10% higher; median operator minutes more than 10% higher |
| `qualified` | The lead meets the rule, nothing failed, but something is unknown: a cost, operator time, a zero denominator, or held-out seeds not checked. A completion lead only, with no cost claim |
| `superior` | The lead meets the rule and every guardrail passed |

`margin_guaranteed` is true only when the lower bound itself reaches the margin.

**Cost** is reported separately. It is the observed spend including unsuccessful runs, divided by successes, with no interval. Unknown cost or zero successes mean no cost claim.

The report also shows, per arm: raw counts, incomplete runs by cause, p50 and p95 elapsed time, operator minutes, false verifications (per verified claim and per assignment), failures per assignment, critical escapes, escaped defects, unauthorized effects and live leaks. Families where the leader clears the margin on its own are named, as exploratory.

The same inputs and seed always give the same bytes. Synthetic inputs are labelled at the top of both report files.

## The synthetic sample

`fixtures/scorecard/synthetic-v1` is a complete invented trial: 36 tasks in 6 families, 3 replicates, two arms on every task and an X-only arm on 12. `tests/scorecard/make_sample.py` builds it from seed 20261220, and `--check` fails if the files drift. Its primary comparison shows a 23-point completion lead with interval [0.12, 0.32]. One comparator receipt is missing, so cost and operator time are unknown and the verdict is `qualified`, not a win. The two 12-task comparisons are `exploratory`.

## Tests

`python3 -m unittest discover -s tests` runs `tests/test_scorecard.py`. Every scenario is synthetic and seeded. Covered:
- a known winner, a known loser, a tie, a small lead, a lead whose interval reaches zero, and tiny samples;
- each veto, and unknown cost;
- held-out seeds and their location;
- outages and exposures;
- blinding and unsealing;
- freezing;
- byte-for-byte reproduction of the sample report from Python and from the command line.

## Not done here

- No product has been run. Ingesting a real Factory or X run needs the operators' capture of that run in this format.
- There is no adapter that reads either product's own export.
- The external runner that builds submitted heads and runs the hidden suites is the lab (packets 06–09 and 16). Its receipts are not yet written in this format.
