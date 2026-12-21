# Lab plans and evidence (X-LAB packet 05)

A lab plan (`LAB.md`) says what a goal's lab runs: which synthetic store, which cases with which seeds, which graders, what
evidence to keep, and the limits. An evidence envelope records one attempt of one case. Neither runs anything yet: packets 06 and
07 provision labs and grade them. This packet fixes the formats, so that what the owner approves and what later counts as proof
cannot drift.

Example: [`config/LAB.example.md`](../config/LAB.example.md). Code: `integrations/web/lab_plan.py` and
`integrations/web/lab_evidence.py`, standard library only.

## LAB.md, version 1

- **One fenced JSON object, nothing to run.**
  - Exactly one fenced block, tagged `json`. Any other fenced block is refused. Prose around it is never read and is not part of the digest.
  - Strict fields: an unknown field, a missing mandatory one, a duplicate key, NaN, or a wrong type is refused.
  - A field that would carry something to run (`command`, `script`, `setup`, `run`…) is refused by name.
- **Everything by catalog name.** Template, provider, designer, scenarios, graders, drivers (the only executables), held-out suite and evidence kinds must be in the controller's approved catalog.
  - Each is checked against the others: the scenario belongs to the template, the grader and driver are approved for the scenario, the seed is inside the scenario's synthetic seed range, and predicates and thresholds are ones the grader offers.
  - Limits stay within the provider's and catalog's caps.
  - A deadline must not have passed.
- **Fixed safety values.** `data` is `synthetic-only`; `network` is `fixture-only` or `none`; `delivery` is `draft-pr`. Evidence must include a `cleanup-receipt`. At least one case is required, and a required case cannot be disabled.
- **Canonical bytes and digest.** `resolve()` pins every name to its catalog digest, writes every default out and sorts cases and lists. `canonical()` gives the bytes the controller keeps, and their sha256 is what the owner approves.
  - Equivalent inputs give one digest: key or case order, fence style, whitespace, `20` vs `20.0`, defaults written or omitted.
  - A changed seed, threshold, image, scenario, grader or driver gives a new digest.
  - `check_current()` reports when the catalog moved under an approved plan.
- **In the project store.** `lab.register` (owner or controller) keeps a plan's canonical bytes, once; a plan never changes, a new one has a new digest.
  - A goal whose `lab_digest` is a full 64-hex digest must name a plan registered for that goal.
  - The approval binding from packet 04 covers `lab_digest`, so a new plan needs a new approval.
  - A shorter digest is the earlier free-form label. It is accepted as before, and no lab can run under it.
- **What a builder sees.** `case_description()` gives the scenario's public summary and steps, the seed and the predicate names. It never gives the scenario's private expectations, grader thresholds or digests, or anything about the held-out suite.

### Version migration

- `version` is a whole number.
- A plan newer than this X reads is refused: update X first.
- An older plan is migrated one step at a time by pure functions (`MIGRATIONS`), up to the current version. A version with no step is refused.
- The digest is always taken over the current, resolved form. A migration that only restates keeps the digest and earlier approvals. One that changes meaning changes the digest and needs a new approval.

Version 1 is the first: there are no migrations yet.

## Evidence envelopes

Each envelope (`procurator-x/evidence@1`) holds:
- plan digest, case, scenario version, grader id and digest;
- which revision ran (`target`: base or candidate) and both source revisions;
- image digest, seed, attempt number and lab id;
- start and finish times;
- status (`passed`, `failed` or `blocked`) with reasons;
- artifacts (kind, reference, sha256, size);
- usage, cleanup (`done`, `pending` or `failed`) and retention days.

An optional review can mark an envelope rejected.

**Counted or set aside.** An envelope counts only when it is well formed, not rejected, recorded for the current plan, revisions, image, scenario version, grader and seed, and not past its retention. Everything else is listed under `inspectable` with the reason, and never counts. So stale, rejected or expired evidence cannot turn a run green.

### What a case can end as

| Result | Meaning |
|---|---|
| passed | Ran on the current revisions; the grader passed it, with no conflicting result for the same inputs. |
| failed | Ran on the current revisions; the grader failed it every time it gave a result. |
| flaky | The same inputs gave both a pass and a fail. Every attempt is kept; no best-of-N. |
| blocked | Attempts were made but none produced a result (lab, timeout, grader or evidence trouble). Not a product verdict. |
| missing | No usable evidence on the current revisions. |
| disabled | An optional case the plan switched off. A required case is never disabled. |

Every required case always ends as passed, failed, flaky, blocked or missing.

### The run verdict

`decide()` keeps every reason and reports the most severe:
- **NEEDS_CHANGES:** a required case fails on the candidate.
- **FLAKY:** the same inputs passed and failed.
- **BASELINE_FAILURE:**
  - a case fails on both revisions without the plan expecting it;
  - or the plan says the case passes on the base (`expect_baseline: pass`) and the base fails it.
- **BLOCKED:**
  - a case is blocked or missing;
  - it has fewer than `clean_rounds` consecutive passes on different labs;
  - its baseline did not reproduce an expected failure (an inability to launch never proves a fix);
  - the plan says it passes on the base, but the base gave no usable result: absent, blocked, rejected, expired, or both passed
    and failed. Only a passing baseline proves "passes on the base";
  - a counted result has lost its retained proof (checked by the lab controller; see below);
  - its cleanup is not confirmed.
- **STALE:** a case's only evidence, or a required passing baseline's only evidence, is for older inputs.
- **VERIFIED:** none of the above.

`expect_baseline: any` (the default) ignores the base's result, as before. Every reason is kept when several apply.

### One result counts once

A second usable envelope with the same case and target and the same attempt number, lab or trace bytes is a copy of a result
already counted. It is listed under `inspectable` as rejected and never counts again, so copies cannot make up the clean rounds.

### The evidence contract (S01)

`lab_grade.contract(plan)` separates three things:
- **Required:** the trace and the persisted store (`state-diff`). The grader reads both, so a result without either was never
  graded.
- **Optional:** any other kind the plan lists, such as `run-log`. A result that never listed one is fine.
- **Lifecycle:** the `cleanup-receipt`, the service's record of retiring the lab. It is judged through the envelope's `cleanup`.

On the controller, each round and each repair checks every graded result against the bytes it kept
(`lab_grade.proof_problems`): every required kind listed and non-empty, and every listed artifact still in the artifact store,
the same size and digest, inside the store. A result that fails this keeps counting as what it reported, so a failure stays a
failure, and its case is BLOCKED. The final receipt checks its round's bytes again just before it is issued.

The final receipt is the most severe of its round, its held-out variants and that check. A declared held-out suite that is
missing, unapproved or empty, or a variant that gave no result, is BLOCKED; only a variant that ran and failed is NEEDS_CHANGES.

Draft delivery is separate: a blocked run can still deliver a draft.

## Outstanding

- No catalog, image, grader or driver exists yet. The fixture catalog is synthetic, and its digests are of fixed strings.
- Packet 06 runs a plan's cases in disposable labs ([disposable-labs.md](disposable-labs.md)). Nothing grades them yet (packet 07), and master runs do not read evidence yet.
