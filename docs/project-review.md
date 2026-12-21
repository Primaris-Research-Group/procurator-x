# The project review page (X-LAB packet 13)

**Builds › Projects › a project** (`/builds/projects/<id>`), from `integrations/web/dashboard_projects.py`, is the owner's review surface for a project in the opt-in project store.

On a box without the store, the Builds tab is unchanged.

## What it shows, in this order

1. **Header.** The project's state (archived, paused, needs you, blocked, running, verified or idle), its revision, the elapsed time, its repositories, and one line per draft PR. Each PR line is the same sentence as that PR's report further down, built from the same function, so the two always agree.
2. **Waiting for you.** Things only the owner can decide:
   - pending decisions from PR feedback (a scope or intent question): Allow or Decline;
   - goals whose current binding is not approved, while work under them remains: approve with your passkey;
   - parked or held tasks: cancel, or change the budget or plan.
3. **Goals.** The text, the allowed paths, and approved or needs your approval.
4. **Budget.**
   - The ceiling, what is reserved, spent and available, the cleanup reserve, and the plan minutes.
   - You can change the ceiling and cleanup reserve with a fresh passkey.
5. **Tasks.** Each task's owner (the worker holding its lease, or its role), status, elapsed time, and what blocks it: a hold, dependencies, parked, or an unapproved goal. Each can be cancelled.
6. **Draft PRs.** The PR feedback router's report for each enrolled PR: the head, the mode, blockers, repairs and notes.
7. **Runs compared.** For each group of lab runs, the newest base, failing and repaired run side by side.
   - Each case gets a state per run, followed by its observed values.
   - An unexpected value (one that differs from the expected value, or from the base when nothing more is recorded) is marked. It links to the case row, the revision (a GitHub commit link), the trace artifact and a **Replay** button.
   - Without a base run or an expectation, nothing is marked unexpected.
8. **Unresolved risks.** These include:
   - flaky, blocked, stale, rejected or expired evidence;
   - a case that still fails after the repair, or already fails on the base;
   - runs on different lab versions;
   - a missing run role;
   - ignored run files;
   - quarantined spend receipts;
   - notes from PR feedback.

Each state has one wording everywhere, with its explanation in the chip's title:

| State | Chip | Meaning |
|---|---|---|
| approved | approved | Approved by you for this goal as it stands now. |
| blocked | blocked | No result: lab, timeout, grader or evidence trouble. Not a product verdict. |
| stale | stale | Evidence for another revision or lab version; does not count. |
| flaky | flaky | The same inputs both passed and failed. |
| rejected | rejected | Malformed evidence; never counts. |

Also used: needs your approval, passed, failed, no evidence and expired.

## Where the data lives

Everything is under `state/procurator-build/x-lab/`:

| Path | What it holds |
|---|---|
| `projects.sqlite3` | The project store (packets 03–04) |
| `pr-feedback.sqlite3` | The PR feedback router (packet 12) |
| `runs/<project>/*.json` | Lab run records, `procurator-x/run@1`: `{format, id, project, group, role: base\|failing\|repaired, revision, repo, lab_version, image, finished_at, goal, minutes, expected: {case: {field: value}}, envelopes: [evidence@1]}`, written by the lab controller |
| `artifacts/<sha256>` | Lab artifacts by content digest |
| `x-actions.sqlite3` | This page's receipts and replay keys |

## Actions

| Action | Route (`POST api/x/projects/<id>/…`) | Store commands |
|---|---|---|
| Pause / resume | `pause`, `resume` | `project.pause` / `project.resume` |
| Cancel a task | `cancel` | `lease.cancel` (if a lease is live), then `work.status cancelled` |
| Replay a case | `replay` | `work.add` (a review item for the grader role, writing nothing), then a runner `budget.reserve` |
| Answer a decision | `answer` | Through the PR feedback router (`decide`, owner only) |
| Change the budget | `budget/begin`, then `budget` | `budget.set`, after a fresh passkey assertion |
| Approve a goal | `approve/begin`, then `approve` | `approval.record` for the goal's current binding, after a fresh passkey assertion |

- **Sign-in.** Every action needs a passkey sign-in. A sign-in-link or Mini App session can read but not act. An expired or revoked session is refused before anything is read.
- **Revision checks.** Every write carries the revision the page showed. The store refuses a stale one, and the answer asks for a refresh. A decision answered elsewhere, or changed since the page loaded, also asks for a refresh.
- **Fresh passkey.** Budget changes and goal approvals need a fresh assertion bound to the project, the revision and a digest of the exact change. An approval must name the goal's current binding.
- **Receipts.** Each action gives a receipt: revision before and after, event ids, by whom and when. The same request id returns the same receipt, and reusing a request id for a different change is refused. `GET api/x/projects/<id>/receipts/<request id>` reads a receipt back.
- **One replay per case.** A replay is keyed by project, run, case and revision. The page renders one request id per intent, a second click gets "already reserved", and concurrent clicks reserve one run. Without a runner price or bound, the replay is put on hold and nothing is reserved. A paused project reserves nothing.

## Artifacts

`GET api/x/projects/<id>/artifacts/<sha256>` and the page `/builds/projects/<id>/artifacts/<sha256>` serve an artifact only when all of these hold:
- a signed-in session asks;
- a run of that project lists it in a well-formed envelope;
- it is within its retention;
- its file is directly under `artifacts/`;
- its bytes hash to the name.

Artifacts marked `"visibility": "private"` (assessment data) also need a passkey session.

Anything else is "Not found.", except an expired artifact, which says when it expired.

## Accessibility and layout

- **Structure.** Headings label each section. Every table has a caption and scoped header cells. Wide tables keep a readable width and scroll inside their own keyboard-focusable region, so the page never scrolls sideways. Each case row is a focusable anchor target. Messages are announced in a polite status region.
- **Browser check.** The test suite opens the page in Chrome at 390×844 and 1280×900 and checks:
  - the page does not overflow sideways;
  - every link, button, input and table region is reached with Tab alone and shows a focus ring;
  - the case link moves to its case.

  The check is skipped where Playwright or Chrome is missing.

## Not wired yet

- **Replays:** a reserved replay waits for the lab controller to pick it up (no dispatcher yet).
- **Run records:** these come from the lab controller, which does not write them yet.
- **Live data:** the page reads the router's report as last polled; nothing polls on a timer yet.
