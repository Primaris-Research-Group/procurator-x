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

Queued patches keep their leases renewed while they wait.

## Restart

Everything needed survives a restart:
- leases live in the project store;
- branches and worktrees have deterministic names;
- the queue, with its order, is a SQLite file.

`recover()` finishes an interrupted integration. If the patch is already on the target, it is marked applied, not applied again; otherwise it is requeued. It also sweeps attempts whose leases ended.

## Safety

The coordinator runs git only, with hooks and signing off. It never executes code from a repository: the host supplies `verify` and `lab`.

## Outstanding

- **Not wired yet.** No builder adapter dispatches attempts to the workbench yet: the tests use deterministic fake builders. The master run still works serially, and connecting it (one cycle per attempt, in the attempt's worktree) is the next wiring step.
- **Host-supplied checks.** On a box, `verify` would run the item's tests in the integration worktree, and `lab` would ask the controller for a T7 receipt (packet 09).
