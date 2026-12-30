# The project store (X-LAB packets 03 and 04)

`integrations/web/project_store.py` keeps one long-lived engineering project. It outlives the BUILD and MASTER jobs that work on it. Nothing in PROCURATOR opens it yet: it is opt-in, and builds and master runs work without it.

## What a project holds

- **People and repositories:** an owner and the repositories (each with its base and sha).
- **Policy revisions.** They are never rewritten; a change is a new revision.
- **Goal revisions,** each bound to:
  - the approved plan digest;
  - the per-repository baseline shas;
  - the lab profile digest;
  - the grader version.
- **Work items,** each with:
  - kind: planning, implementation, scenario design, review, integration or release approval;
  - dependencies;
  - output contract;
  - read and write paths;
  - role;
  - retry ceiling;
  - verification requirements.
- **Records:** attempts, links to BUILD and MASTER job ids, decisions, approvals bound to a digest, spend receipts, and notes.

## How it stays consistent

- **One command, one event.** Each command becomes one event in an append-only table. The event is written in the same SQLite transaction as:
  - the projection;
  - the command record;
  - a snapshot (every 20 revisions);
  - any outbound message, with one idempotency key per delivery.
- **Expected revisions.** Every command names the revision it expects. A stale one is refused with the current revision.
- **Repeats.** A repeated event id, command id or spend receipt adds nothing. The same id carrying different content is refused. A different receipt under a key already used is quarantined, not counted.
- **Cycles.** Dependencies may not form a cycle.
- **Blocking.**
  - A parked prerequisite keeps every descendant blocked: they are never released.
  - An independent item stays ready.
- **Replay.** `rebuild` and `verify` replay the events from the start, and from the last snapshot. Both must match the stored state.
- **Notes and instructions.**
  - Notes are kept apart from the owner's instructions. Each is tagged with its source and visibility: `shared`, `roles` or `private`.
  - `context_for(state, role, work_id)` gives a role only what it may see, for that item's goal.
  - Private assessment data (hidden cases, expected outcomes) reaches only the owner and the grader, never a builder.
- **Archive.** It stops every change except restore. The events stay as the audit trail (`audit`).

## For the operator (read-only)

```
python3 integrations/web/project_store.py /var/lib/procurator-web/projects.sqlite3 verify <project>
python3 integrations/web/project_store.py /var/lib/procurator-web/projects.sqlite3 audit <project>
```

## Budgets, approvals and leases (X-LAB packet 04)

Off until the owner sets a budget and approves a goal: without both, nothing can be claimed or reserved.

- **Approval binds the goal as it stands.**
  - `binding(state, goal)` is a digest of the goal's revision, plan, base shas, allowed paths, lab digest and evaluation policy version, plus the project's ceiling, cleanup reserve, price table, unit limits and policy revision.
  - A claim or renewal needs an owner approval with subject `goal:<id>` and that digest.
  - Change any of them and work stops until the owner approves again.
  - A work item may only write inside its goal's allowed paths.
- **Role profiles.** Each role has a ceiling: lease length, dollars per reservation, and which paid categories it may use.
  - Builder: 1 h, $5, api and runner. Reviewer: 30 min, $2, api. Controller: 2 h, $50, all.
  - The owner's policy (`rules.capabilities`) can narrow a role, never widen it.
- **Reservations before work.**
  - api, runner and storage are reserved at their upper bound: units × the owner's price, before the work starts.
  - A reservation must fit in the ceiling less what is spent, what is already reserved and the cleanup reserve. It is checked and written in one transaction, so two $6 reservations against $10 cannot both succeed.
  - An unknown price, or a request with no bound within `max_units`, reserves nothing. It puts the work item on hold and tells the owner. A held item cannot be claimed.
  - Cleanup reserves dollars directly and may use the cleanup reserve, even while the project is paused or the item is held.
  - Subscription time is counted apart, in minutes (`usage.subscription`), never as dollars.
- **One account (packet S06).** Spent and held together never pass the ceiling when something is admitted.
  - A reservation holds its bound less what was charged to it. A charge moves money from held to spent.
  - A receipt is its reservation's last, and frees the rest, unless it says more will follow (`final: false`). `settle` ends such a reservation: only what was not used is given back, once. `release` is for one that was never used.
  - A worker that completes its lease gives the rest back. One that is cut off (cancelled, expired, replaced) does not: its last call may still be billed, so its reservation is `unsettled` and goes on holding until a last receipt, `settle` or `release`. The `cleanup` message names it.
- **Usage callbacks.** Counted once per key, however often they arrive. Three kinds need a look, and no new work is claimed or reserved until each has had it (`reconcile`, by the owner or the controller, with a reason; cleanup goes on). The owner is told.

  | Kind | Meanwhile | `reconcile` |
  |---|---|---|
  | late: the reservation was closed already (`settled_late`) | counted at once | says it was seen |
  | unknown: a call was made and its price never came (`usage(..., usd=None)`) | the whole rest of the reservation stays held, also when it had been closed | gives the amount. A receipt under the same key does it too |
  | disputed: a second receipt with another amount under a key already used | set aside, not charged; the difference is held | gives the right amount |
- **Leases.**
  - One live lease per work item. Each claim raises the item's generation; the lease id is `<work>#<generation>`. Two claims at once: one wins, the other gets a conflict.
  - A lease has an explicit deadline. Renew moves it; the role's lease length caps it.
  - Complete, renew, reserve and any write to the item need the current generation and a deadline not yet passed. An expired worker cannot overwrite the replacement's result.
  - Cancel (owner or controller) and expire (the controller's `sweep`) reopen the item and queue a `cleanup` message in the outbox. The lease's open reservations are kept as `unsettled` (above).
  - A child lease (`parent_lease`) gets no more than its parent: paths, categories, money, role and deadline.
- **Pause.** Stops claims, renewals and new paid reservations. Running leases may still complete. Cleanup goes on.

API on `ProjectStore`: `reserve`, `claim`, `renew`, `complete`, `cancel`, `expire`, `sweep`, `usage`, `settle`, `release`, `reconcile`. Each is one command, retried only when the project's revision moved underneath it.

## Next

- Packet 05 adds immutable lab plans (`lab.register`) and evidence records: see [lab-plans.md](lab-plans.md).
- Packet 13 adds the dashboard.
