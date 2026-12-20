# The project store (X-LAB packet 03)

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

## Next

- Packet 04 adds leases, budgets and approvals on top.
- Packet 13 adds the dashboard.
