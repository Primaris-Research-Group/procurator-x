# Parallel builders and serialized integration (X-LAB packet 10)

The coordinator (`integrations/web/coordinator.py`, standard library) sits above the existing build jobs. It works from the
project store's work items (packet 03), which form a directed acyclic graph:
- each item has its owner role, its tests (`verification`), its dependencies (whose outputs it builds on) and its write set;
- leases come from packet 04;
- the lab is packets 06–09.

Master runs are unchanged. One builder is serial mode, with the same rules.

## Builders

`schedule(target)` starts up to `builders` attempts at once (two by default). It takes ready items in id order:
- only items whose dependencies are integrated;
- only items whose write set overlaps nothing in flight. Overlapping writes wait their turn.

Each attempt gets:
- a lease, with a generation and a deadline;
- its own git worktree on its own branch, `procurator/<target>/<item>-g<generation>`, started from the target's latest head. So a dependent item builds on its dependency's output.

`submit(lease, worker, commit)` accepts an attempt's commit only:
- from a live lease of the item's current generation, held by that worker (a cancelled, expired or replaced worker cannot publish);
- when the commit changes something, and only files inside the item's write set.

A parked item keeps every descendant blocked, while its siblings go on. Dependency edges are never dropped.

## Integration

There is one queue per target. `integrate_next(target)` takes the oldest queued patch:

1. **Fresh head.** If the target moved outside the coordinator, it integrates fresh on the new head. A verdict made on an old head is never reused. If the project's policy says `approve_moved_target`, the target pauses until the owner approves the new head (`approve_head`, an owner approval `target:<name>`); nothing new starts on a paused target.
2. **Dropped entries.** A patch whose lease was cancelled or replaced is dropped and never published.
3. **No double apply.** A patch already on the target (same `git patch-id`) is marked applied, not applied again.
4. **Apply and check.** The patch is cherry-picked onto the target head in an integration worktree, then checked on the combined result: its tests (`verify`), then the lab (`lab`, which must say VERIFIED).
5. **Advance.** The target advances by compare-and-swap (`git update-ref new old`). If it moved during the checks, the patch is requeued and integrated fresh.
6. **Reject.** A patch that does not apply, or whose combined result fails, is rejected and goes back to its owner (the attempt counts toward the item's retry ceiling). Its candidate stays at `refs/procurator/rejected/<target>/<item>-g<n>`, with the evidence in the queue. So two changes that are each green but break the combination cannot both advance.
7. **Hold.** A patch that could not be checked is held: the target stays, and nothing is said to have failed. Its candidate stays at `refs/procurator/held/<target>/<item>-g<n>`. `requeue(seq)` takes it up again, and it is checked afresh.

Queued patches keep their leases renewed while they wait. One integration runs per target at a time: a second caller gets `busy`.

## What lets a target advance

**Validators are required.** The set is frozen when the coordinator is made: `policy={'validators': ['tests', 'lab'], 'lab_plan': <digest>}`, or else every validator it was given. With none, or with a required one taken away later, nothing is integrated.

**An answer is a receipt for one commit.** It counts only when it names the exact temporary merge:

| Validator | Counts when | Otherwise |
|---|---|---|
| `verify` (tests) | `head` is the combined commit and `passed` is `true` | `passed: false` on that commit: rejected. Another commit, no commit, no clear answer: held |
| `lab` | `candidate` (and `head`, where given) is the combined commit; verdict VERIFIED with `receipt` and `final`; the pinned `plan`, when the policy pins one; `base`, where given, is the target's head | NEEDS_CHANGES, FLAKY or BASELINE_FAILURE on that commit: rejected. BLOCKED, STALE, no verdict, another head, plan or base, no final receipt, no answer: held |

A receipt for the parent, or for the worker's own commit, is a receipt for another commit. A validator that raises is a missing answer.

**The decision is kept** with the queue entry (`evidence.checks`): the candidate, the target's head before and after, the policy's digest, the decision (`promoted`, `rejected`, `held`, `dropped`, `requeued`, `blocked`), and for each receipt whether it was accepted, the commit it names, and the reason.

**The plan cannot change underneath.** The digest covers the coordinator's policy, the project's policy, the approved goal (plan, bases, limits) and the item as it was handed out. It is taken when checking starts and again just before the target moves. A difference drops the patch: the decision was made for something else.

## Cancelling and promoting

They exclude each other (one gate, held for moments, never while a validator runs).

- **Cancelled first:** `cancel(item)` returns `{'cancelled': True}`. The attempt can no longer move the target, also when its checks had already passed; its queue entry is dropped and its lease is never used again.
- **Promoted first:** `cancel(item)` returns `{'cancelled': False, 'integrated': <head>}`. History is not rewritten.
- **A lease that ran out, was replaced, or belongs to an older generation** cannot publish, whatever its checks said.

## Restart

Everything needed survives a restart:
- leases live in the project store;
- branches and worktrees have deterministic names;
- the queue, with its order, is a SQLite file.

`recover()` finishes an interrupted integration. If the patch is already on the target, it is marked applied, not applied again; otherwise it is requeued. It also sweeps attempts whose leases ended.

The move itself is written down first, as an intent (the ref, its head before, its head after), then made. After a restart:

| The target is at | Then |
|---|---|
| the head after (or a later commit built on it) | recorded as applied, once |
| the head before | requeued and integrated fresh |
| any other commit | **blocked**: the target pauses, the patch is held, and nothing starts until the owner approves that head (`approve_head`). Then `requeue(seq)` |

## Safety

The coordinator runs git only, with hooks and signing off. It never executes code from a repository: the host supplies `verify` and `lab`.

## Outstanding

- **Not wired yet.** No builder adapter dispatches attempts to the workbench yet: the tests use deterministic fake builders. The master run still works serially, and connecting it (one cycle per attempt, in the attempt's worktree) is the next wiring step.
- **Host-supplied checks.** On a box, `verify` would run the item's tests in the integration worktree, and `lab` would ask the controller for a T7 receipt (packet 09).
