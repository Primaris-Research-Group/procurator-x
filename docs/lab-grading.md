# Replay and server-state grading (X-LAB packet 07)

The first lab fixture: an invented cart service (`integrations/web/lab_fixtures/cart/`) and its fixture adapter. It is split the way Core's
browse_bench lab is split: a lab server plays the site side, a replay drives it, and grading reads what the site ended up holding.

| Part | Where it runs | File |
|---|---|---|
| Lab server: resettable datastore, synthetic clock, a network that can lose a response after the commit, the trace | in the lab | `integrations/web/lab_cart/server.py` |
| Replay: the test client plays the case's script with its seed | in the lab | `integrations/web/lab_cart/replay.py`, `scenarios.py` |
| Grader: reads the persisted store and the lab's trace | on the controller | `integrations/web/lab_grade.py`, `lab_cart/graders.json` |
| Expectations for held-out variants | on the controller, in a private directory, never in git | `<private>/cart-private-v1.json` |

## How one case runs

1. `lab_service.run_case` leases two labs (packet 06), one for the base and one for the candidate. Each job carries the case's scenario, seed and driver, a run id and a clock origin.
2. In each lab, `replay.py` takes the script from `scenarios.py`, which is part of the lab image. It never takes the script from the repository under test, so a worker cannot change a case by editing its own tree.
3. The app (`cart/app.py` from the read-only source archive) sees only `store.execute` and `clock()`. The lab commits each request, then answers it or loses the answer. On a lost answer, the client retries with the same request id.
4. The lab hands back the raw SQLite datastore, the trace and a log.
5. On the controller, `lab_grade.grade` opens the datastore read-only and immutable, with the schema untrusted, outside the app's process. It judges what the store holds and what the lab saw committed, never the page.

A page that shows one line while the store holds two rows fails.

**Normalized outcomes.** The run id, the clock origin and request ids (which include the run id) are taken out, and times become offsets from the start of the case. Two runs that differ only in run id or clock origin give the same outcome digest. A grade keeps the normalized transitions and the expected-versus-observed differences. It is saved beside the lab's artifacts and referenced from the evidence envelope (packet 05).

**Blocked, never passed.** A grade is blocked when:
- there is no readable store or trace;
- the trace names a script other than the approved one (pinned in `catalog.json`);
- the seed differs;
- the grader spec is not the approved one (its digest is pinned too).

A lab that did not run is not graded; its envelope is blocked.

**Repetitions.** A case whose repetitions on the same inputs pass and fail is FLAKY (packet 05's decision); no best-of-N.

**Baselines.** A case that fails on both revisions is labeled BASELINE_FAILURE, apart from regressions. `lost-ack` and `restart` expect the baseline to fail, and the candidate passes only after the baseline reproduced the failure.

## Held-out variants

A held-out suite lives in the controller's private directory as `<suite>.json`: variants with their own script, seed and expectation. Its digest is pinned in the controller's catalog (`holdout_suites`), so a changed or missing file is blocked.

`run_holdout` runs every variant on both revisions in separate labs. A builder sees only which checks failed: never the expectation, the seed or the script. The case descriptions given to builders never mention the suite.

## The cart lab's files

- `lab_cart/LAB.md`: the plan, with three required cases: `lost-ack`, `edit-remove` and `restart`.
- `lab_cart/catalog.json`: written by `lab_cart/make_catalog.py`. Every scenario, grader and driver digest is that of the files the lab really runs. The image's digest is that of its manifest (`lab_image.py`); the pool builds it, and every lab checks its own files against it.
- `integrations/web/lab_fixtures/cart/`: the app's versions: faulty, fixed, with orphan rows, both bugs, and flaky. The tests commit them into synthetic repositories as base and candidate.

## Outstanding

- **At DigitalOcean the lab has run once** (Dec 29, 2026, [disposable-labs.md](disposable-labs.md)): the cart case with a real repair and with a false one, both graded right. In real virtual machines under QEMU it runs on every change (`.github/ci/lab_vm_gate.py`).
- **The app shares the guest's Python process with the lab server**, as browse_bench's pages share the browser. The store is graded on the controller, outside the app, but a hostile app could still disturb the trace inside the guest. Moving the app into its own process in the guest is a later hardening step.
- **Not yet wired into master runs** (packet 08).
