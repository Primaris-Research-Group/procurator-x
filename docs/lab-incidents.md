# Lab failures as repair tasks (X-LAB packet 09)

For a project enrolled in the lab (`## Rigor` `- lab: required` in its MASTER.md), every rigor pass of a master run has a
seventh check, **T7 the lab**. Projects that are not enrolled are unchanged: T7 is disabled and not required.

Code:
- `integrations/web/lab_incidents.py`, on the controller.
- `lab_outcome` and the T7 phase in `integrations/builder/master.py`, on the box.
- The `lab` request in `integrations/web-plugin/master.mjs` and `master_orchestrator.py`.

## How T7 runs

1. The box asks the controller, through the orchestrator relay, with the candidate commit, the run's base commit, the rigor round and the incidents it believes it repaired. The plugin relays this only for an enrolled run, and only as commits and incident ids.
2. The controller (`box_round`) does three things:
   - It checks each claimed repair (`check_repair`).
   - It runs every case of the approved plan on the base and the candidate in fresh labs, each twice, so a failure is reproduced before it is reported (`evaluate`).
   - When that round is clean, it makes a fresh receipt for the final integrated head (`final_receipt`): every case, the kept regression cases and the held-out variants.
3. The answer, at most 2,000 characters, carries the verdict for **that exact candidate**, the product incidents as repair objectives, and the other incidents by kind. Its format is protocol 2 (next section).
4. On the box, `lab_outcome` decides T7 from that answer:

| Answer | T7 |
|---|---|
| none, an error (no lab, or an incomplete lab configuration, on this controller), or a receipt for another commit | incomplete: never a pass |
| VERIFIED, with a resolved final block for this run, project, base and head, and no open incident | passed |
| VERIFIED without a final, with a bare final reference (protocol 1), the round's own reference, or a final for another run, project, base or head | incomplete: never a pass |
| product incidents, including earlier ones of this lineage whose repair is not verified yet | failed; each becomes one repair objective |
| NEEDS_CHANGES from the final (a held-out variant failed on the head) | failed |
| an incident parked after its repairs | failed; its objective is parked |
| BLOCKED or STALE (lab trouble, or a final the controller could not resolve) with no product incident | incomplete; no code edit |

## The T7 answer, protocol 2 (S02)

The answer is one JSON object in the relay note `ORCH <r> <json>`, at most 2,000 characters. `fit_answer` shortens repair details, then paths, then the other incidents, but never the `lab` block or the list of objectives.

```
{"protocol": "procurator-x/lab@2",
 "lab": {"candidate": "<40 hex>", "verdict": "VERIFIED|NEEDS_CHANGES|FLAKY|BASELINE_FAILURE|BLOCKED|STALE",
         "receipt": "<16 hex: the round>", "why": "<when the controller withheld a final>",
         "final": {"protocol": "procurator-x/lab@2", "kind": "final", "ref": "<16 hex>", "verdict": "...",
                   "run": "...", "project": "owner/name", "base": "<40 hex>", "head": "<40 hex>",
                   "plan": "<16 hex>", "config": "<16 hex>"}},
 "incidents": [...], "other": [...], "repairs": {...}}
```

**How a final is made.**
1. The controller makes a final receipt only after a clean round, and only when no product incident of this lineage is still open or repairing.
2. It binds the receipt to:
   - the request: the run and the project (repository);
   - the approved plan, the base and the head;
   - the lab configuration's digest: plan, catalog, graders, held-out suite, image and provider.
3. It records the receipt in its incident store (`finals`). Rows are never changed.
4. It reads the receipt back with `resolve_final`, which checks the stored row's digest and every binding against the request in hand.

Only a resolved final reaches the box. An unknown, malformed, altered or stale reference (another head, plan, configuration, run, project or base) is withheld: the lab says BLOCKED with `why`.

**What the box checks.** The final block itself:
- the protocol;
- `kind: final`;
- a 16-hex reference that is not the round's receipt;
- the head, against the candidate;
- the run, base and project, against the run's own values;
- a verdict equal to the lab's.

The block holds no held-out variant, seed, expectation or reason. Version 1 sent `final` as a bare 16-hex string: a box at version 2 never passes on it.

## Incidents

Each failing required case is classified:

| Kind | When | Code edit |
|---|---|---|
| product | the candidate fails a case the base passes, or one the plan expects the change to fix, reproduced the same way twice | one repair objective |
| baseline | both revisions fail a case the plan did not expect to fail | none: labeled apart, for the owner |
| infrastructure | the lab produced no result | none: for the operator |
| flaky | the same inputs passed and failed, or a failure did not reproduce the same way | none: investigated |

**Deduplication.** An incident's key is its case, scenario version, normalized failure (the failed predicates and what they expected) and lineage (the base commit). A repeated report joins the incident: its report count grows, no new objective appears, and on the box the existing objective is reopened.

**What never changes.** An incident's record holds:
- its id and the parent revision;
- the public reproduction (case, scenario, seed, public steps, the normalized transitions of the public run);
- the expected and actual behavior;
- the log references, the owner and the allowed files.

Only its status, attempt count and outcome change.

**The repair task** (`repair_task`) gives the implementer those public facts only: never held-out variants or their expectations. On the box, a cycle on a repair objective that changes files outside the incident's allowed files is discarded.

## Repairs

`check_repair` runs, in fresh labs:
1. the same failing case on the proposed fix (on its parent revision as base), twice;
2. the whole regression set (every case of the plan);
3. the held-out variants, recorded only as which checks failed.

All three must pass. When a project store is given, each attempt first reserves its lab time within the parent goal's budget (`runner`). With no budget, the attempt is refused and not counted.

- **Success:** the incident is verified, with **before and after receipts**:
  - before is the original failing round on the parent revision, kept as it was;
  - after is the passing run on the fix.

  The reproduction joins the append-only regression set (a new digest-checked version).
- **Failure:** the attempt is counted. After `max_attempts` (two by default), the incident is **parked** with the last attempt's evidence, and its work item in the project store is parked. Other work items stay ready, and the master run goes on with its other objectives. The run cannot be verified while an incident is parked.

A repair that makes only the public case pass fails the held-out variant and stays unverified. In the tests, `overfit.py` keeps the request id only for the public SKUs.

## Outstanding

- The box binds a final to its own run id, base and project, not to the lab plan or configuration, which it never sees: those are checked on the controller, which it trusts through the owner relay.

- The controller's lab needs a pool ([disposable-labs.md](disposable-labs.md); one for DigitalOcean ships from 0.3.15), plus a configuration (`PROCURATOR_LAB_CONFIG`) with:
  - the ledger, the pool socket and the plan's canonical file;
  - the catalog, the graders and the incident store;
  - the private directory;
  - read-only mirrors of the repositories, for `git archive`.
- Until then, an enrolled run's T7 is incomplete, so it hands off a draft that is NOT verified.
- Kept regression cases outside the current plan are recorded, but not yet run as variants. Today the reproductions are plan cases.
