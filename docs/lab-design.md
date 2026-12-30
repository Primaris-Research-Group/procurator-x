# Designed lab scenarios (X-LAB packet 08)

A model can propose new lab scenarios for a goal. Nothing it proposes counts until the controller has checked it independently:
the proposal must be well formed and use only approved images, capabilities and graders. A dry run in disposable labs must show
that it fails the owner's known-bad app and passes the known-good one. A promoted suite is a new, immutable version.

Code: `integrations/web/lab_design.py` (standard library). Example configuration: [`config/lab-design.example.json`](../config/lab-design.example.json).

## Providers

| Provider | When | Cost |
|---|---|---|
| off (default) | Nothing is proposed. Promoted suites and saved sessions still replay. | none |
| stub | Offline and deterministic. Tests and demonstrations. | none |
| carbon | Gemini 4 Carbon through Google's `generateContent` API. Needs the configuration, a key file on the server, and an owner opt-in receipt. | every call reserved first |

**The opt-in receipt** is an owner approval in the project store, with subject `lab-designer:carbon`. Its digest is `optin_digest(config)`, taken over the model, token limits and prices. A receipt for any other configuration does not count, and only the owner can record approvals.
- The key travels only in the request's `x-goog-api-key` header: never in the URL, the request body, a session file or a log.
- The model name in the example is a placeholder; confirm the exact model id before opting in.

The broker action `lab_design` (owner socket only) answers `status` (which designer is ready, and why) and `replay` (re-check a saved session, with no provider). Proposing runs on the controller's own schedule, not from a chat.

## What the designer is sent

`build_request` holds:
- the approved goal's text;
- sanitized interface contracts (method, path, field names, a summary);
- the lab's step vocabulary and seed range;
- the approved image and its capabilities;
- the approved graders by name and predicate;
- the public summaries of existing scenarios;
- the output schema.

E-mail addresses, URLs, phone-like numbers and credential-like strings are replaced in contract text.

`audit()` refuses to send a request that still carries:
- a credential;
- personal data;
- a hidden-answer field (`expect`, `private`, `holdout`, `calibration`, `thresholds`);
- any private text of the project: notes and decisions kept private or shared only with other roles (`forbidden_from`), which covers the task journal.

The designer never sees expectations, held-out suites or the calibration set.

## What it must answer

```
{"schema": "procurator-x/lab-design@1",
 "candidates": [{"id", "scenario": {"version", "steps": [...]}, "fixture_recipe": {"template", "capabilities": [...], "seed"},
                 "edge_cases": [...], "rationale", "grader",
                 "proposed_thresholds"?, "proposed_scope"?}]}
```

- An unknown schema version is rejected and not retried.
- Invalid JSON, duplicate keys or a wrong shape are retried, up to three attempts.
- A timeout is retried with backoff. Quota exhaustion stops at once.
- Each candidate is checked on its own, and rejected when:
  - it has unknown fields (an `expect` or a `command` included);
  - its steps are outside the vocabulary;
  - its image is not approved;
  - it lists a capability the image lacks, or uses one it did not declare;
  - its seed is out of range;
  - it names a grader that is not approved.
- Duplicates are dropped: the same id, the same script, seed and grader, or an existing scenario.
- A candidate that proposes thresholds or scope goes to owner review. It is promoted only once the owner approves its digest.

## Calibration and promotion

`calibrate` dry-runs a candidate in two disposable labs (packets 06 and 07). The base is the owner's known-bad app for the candidate's grader, and the candidate is the known-good one; `lab_cart/calibration.json` names them:
- `persisted-once.v1`: faulty against fixed;
- `cart-empty.v1`: orphans against fixed.

A candidate is calibrated only when the good app passes and the bad app fails. A trivial always-passing test fails calibration, and so does one that always fails.

`SuiteStore.promote` writes calibrated, approved candidates as the next version of a designed suite: one read-only file per version, created once, with a digest over:
- the scenarios and their scripts;
- the calibration outcomes;
- the calibration set's digest;
- the source session.

`load` refuses a version that no longer matches its digest.

## Sessions, costs and cancellation

- **Sessions:** each is saved whole, with the request, every answer and the attempts, plus a redacted log. `replay()` re-checks a saved answer with no provider, so the same answer gives the same candidates.
- **Costs:** a Carbon session reserves its upper bound first (packet 04, category `api`): every attempt at the configured token limits. With no price, the session is held; without room under the ceiling, it is blocked. Either way, nothing is called. Each answer is charged once from its usage.
- **Several answers:** each is charged to the same reservation; the rest stays held until the session ends.
- **Release:** a reservation that no answer used is released (`budget.release`): after a cancellation, quota exhaustion or timeouts.
- **Cancellation:** stops before the next attempt.

## Outstanding

- **Carbon has never been called.** It needs the model id confirmed, a key file on the controller, the owner's opt-in receipt and an API price in the project budget.
- **Proposals are not scheduled from the master run yet.**
- **The lab image and pool adapter from packets 06 and 07 are still needed** for real dry runs.
