# Cart retry demo: a repeatable review

`tools/xlab_demo.py` replays one of the invented cart apps in this repository, loses the acknowledgment of an add, lets the
client retry, and grades what was really persisted. All data is synthetic. It needs Python 3.12 or newer and nothing else:
no model, service, VM or credential.

## Run it

Run these from the repository root. `--out` must not exist yet, its parent must, and it may not lie inside an earlier result
(a directory with a `receipt.json`, or with both raw files).

```sh
work=$(mktemp -d)
python3 -B tools/xlab_demo.py run --fixture faulty --case retry --seed 17 --out "$work/faulty"    # FAIL, exit 1
python3 -B tools/xlab_demo.py run --fixture fixed  --case retry --seed 17 --out "$work/fixed"     # PASS, exit 0
```

Each run prints one JSON summary. The faulty app shows one line (`ui_lines` 1) but holds two rows (`rows` 2). The fixed app,
on identical inputs, holds one. Keep the printed `receipt_sha256` somewhere other than the result directory, then recheck:

```sh
python3 -B tools/xlab_demo.py check --dir "$work/faulty" --digest HEX_SHA256_OF_RECEIPT
```

| Case | What happens |
|---|---|
| `retry` | One add; its acknowledgment is lost and the client sends it again. |
| `restart` | The same, with the app reloaded between the commit and the retry. It is not a new process ([Limitations](#limitations)). |
| `twice` | Two intended adds of one SKU under distinct request ids; the first acknowledgment is lost. |

Expected outcomes, with the number of stored rows:

| Fixture | Seed | retry | restart | twice |
|---|---|---|---|---|
| `fixed` | 17 and 4242 | PASS, 1 | PASS, 1 | PASS, 2 |
| `faulty` | 17 and 4242 | FAIL, 2 | FAIL, 2 | FAIL, 3 |
| `overfit` | 17 | PASS, 1 | PASS, 1 | PASS, 2 |
| `overfit` | 4242 | FAIL, 2 | FAIL, 2 | FAIL, 3 |

`overfit` is a repair that only works for some public inputs. One passing seed does not show a repair: run another.

## What a result holds

| File | Content |
|---|---|
| `trace.jsonl` | Requests, commits, the lost acknowledgment, the retry, restarts and what the page showed. |
| `store.sqlite3` | The cart's database after the run. |
| `receipt.json` | Written last: verdict, counts, `outcome_digest`, the fixture, case and seed, digests of the source, scenario, driver, grader and tool, and the size and SHA-256 of the two files above. |

`PASS` also needs the store to hold exactly what was asked for: one row of one unit of the seed's SKU for each distinct
request. In the summary this is part of the `one_effect_per_request` predicate, so a wrong SKU or quantity is a `FAIL` even
with the right number of rows. `units` is the total quantity stored.

A verdict also needs the two raw files to agree. The trace must hold exactly the case's events, in order, under one run id and
one non-empty id per request, each event with only the fields the lab writes, with non-negative row counts, no row changed by
the view and each response matching its commit. What the lab writes without
asking the app must be what the case and seed give: the header (scenario, version, script digest, variant flag, seed, run id),
the synthetic clock, the retry's attempt number and the driver's request ids. The page it recorded must
show the stored SKUs and quantities. Each row change in the trace must be a stored row; where an add changed a row already
there, the store must hold more units than were asked for (a `FAIL`). Otherwise the result is `BLOCKED`, also for an app that
rewrites a row unchanged on a retry or merges two intended adds into one row: this demo cannot grade those.

The store is also read as it is, beside the grader's reading. A quantity or SKU the grader would change (1.5 units read as 1)
is `BLOCKED`. So is a row whose `request_id` is not in this trace, which is how a store from another execution is told apart,
and so is a table without that column. A `PASS` also needs one row under each request id. Rows with no request id (what
`overfit` writes when it fails) are accepted in a `FAIL`; being alike in every execution, they do not show which one they are
from.

## Failed app or unavailable proof

A result counts only when the exit code **and** the `status` in the JSON summary agree.

| Exit | `status` | Meaning | What to do |
|---|---|---|---|
| 0 | `PASS` | The app persisted one effect per distinct request, on this case and seed. | Record it, with its digest. |
| 1 | `FAIL` | The app ran and was observed to break that rule. | Treat it as an app defect. Keep the directory and digest. |
| 2 | `BLOCKED` | No verdict. This says nothing about the app, good or bad. | Read `reason`, remove the cause, repeat. |
| any other, or no JSON | none | No verdict: interrupted, Python or the tool not found, or `--help`. | Same as `BLOCKED`. |

An exit code of 1 without a `FAIL` summary is not a failed app. A `BLOCKED` `check` may still print `receipt_sha256`; that
is not a verdict either. A `run` blocked after it wrote its raw files leaves a directory without `receipt.json`, which is
not evidence: keep it for diagnosis and use a new `--out`. A write that fails (a full disk, say) leaves no half-written
file under any of the three names; only a run killed outright can leave a `.part` file beside them.

| `reason` | Usual cause |
|---|---|
| `--out already exists` | Results are never overwritten. Choose a new directory. |
| `--out is inside a previous result` | An added entry would stop that result from rechecking. Choose a directory outside it. |
| `the store holds`, `the store does not hold` | The store is another run's, was edited, or the app stores what this demo cannot grade. |
| `the replay did not finish`, `TimeoutExpired` | The app or driver crashed or hung. |
| `a request in the trace did not succeed`, `the trace and the store do not match`, `the trace does not show`, `a view in the trace changed rows`, `an event in the trace does not have` | The run cannot be graded. An app that errors lands here, not in `FAIL`. |
| `the driver is not the one the catalog pins`, `the grader is not the approved one`, `the grader cannot be loaded` | The checkout is changed or incomplete. |
| `the directory must hold exactly` | A file is missing, or something was added (also by an archive tool or an editor). |
| `receipt.json does not have the supplied digest` | Wrong digest, or the receipt changed. |
| `is not the file the receipt lists` | A raw file changed. |
| `differs in` | The receipt disagrees with its files or with this checkout. `tool_sha256` or `grader` there usually means the reviewers are on different commits. |

## How two reviewers compare outcomes

Both use the same commit, and agree on fixture, case and seed.

1. Reviewer A runs the case, sends B the result directory, and sends `receipt_sha256` separately.
2. B rechecks A's directory. The exit code and status must be the ones A reported.

   ```sh
   python3 -B tools/xlab_demo.py check --dir A_DIRECTORY --digest A_DIGEST
   ```

3. B replays the same inputs, without using A's files, and records B's own digest.

   ```sh
   python3 -B tools/xlab_demo.py run --fixture faulty --case retry --seed 17 --out B_DIRECTORY
   ```

4. B compares the two receipts. It prints `same outcome` and exits 0, or names the differing keys and exits 1. It reads the
   receipts without verifying them, so do it only after step 2 and step 3 gave a `PASS` or a `FAIL`.

   ```sh
   python3 -c 'import json,sys; a,b=[json.load(open(d+"/receipt.json")) for d in sys.argv[1:]]; d=sorted(k for k in a.keys()|b.keys() if k not in ("run","files") and a.get(k)!=b.get(k)); print("differs in: "+", ".join(d) if d else "same outcome"); sys.exit(bool(d))' A_DIRECTORY B_DIRECTORY
   ```

Two replays always differ in `run`, in `files` (the raw files carry the run id) and therefore in the receipt digest. Everything
else, `outcome_digest` included, must be equal. `outcome_digest` alone is not enough: an overfitted repair has the same digest
as the fixed app on a seed where both behave alike, so `fixture` and `source_sha256` are compared too.

## Tests

```sh
python3 -m unittest discover -s tests                              # every test file in tests/
python3 -m unittest discover -s tests -p 'test_xlab_demo*.py'      # this tool only
(cd integrations/web && PROCURATOR_NO_KEYS=1 python3 -B -m unittest test_lab_grading test_lab_incidents)   # lab incidents
```

The first command does not reach `integrations/`. The third runs the lab's grading and incident tests there; the other
suites under `integrations/` are not part of this demo ([README.md](../README.md), Tests).

The tool's tests use only the standard library and temporary directories. They cover positive controls (`fixed`), negative
controls (`faulty`, `overfit` on 4242) and refused evidence. Some tests elsewhere in `tests/` skip when their environment is
missing (a `procurator-core` checkout, or a machine that is not a PROCURATOR box).

## Limitations

- Synthetic, public inputs and three shipped fixtures only. The tool takes no source path and runs no uploaded code.
- It certifies no live deployment, and a public exercise is not a blind trial.
- `restart` is not a process restart. The lab driver runs `cart/app.py` again and builds a new app object inside the same
  Python process, over the same database connection. The app's own module globals and object attributes are lost, but what it
  put elsewhere in process memory (on `sys`, say) or on the connection (a temporary table named after a request id, say)
  survives. A repair that remembers request ids only there can `PASS` `restart` and would repeat the add after a real
  restart. A `PASS` does not rule that out: review the source for it.
- The receipt is not signed. `check` shows that a directory is intact and regrades the same way, not who produced it or that
  a replay happened. The separately kept digest and a second reviewer's own replay are what add confidence.
- `check` runs no fixture, and needs the same tool, grader, driver and fixture files as the run. After any of them changes, run again.
- The replay runs in a separate isolated Python process, not in a VM or container. That is acceptable only because the
  fixtures are trusted files of this repository.
- This is a demonstration before the real lab is connected. An enrolled canary must use `lab: required`
  ([lab-incidents.md](lab-incidents.md)).

## Rollback

Revert this tool alone: remove `tools/xlab_demo.py`, `tests/test_xlab_demo.py`, `tests/test_xlab_demo_adversarial.py` and
`docs/xlab-demo.md`, all together. Both test files load the tool, so neither may stay behind. Nothing else depends on these
four files, and no preview switch changes.
