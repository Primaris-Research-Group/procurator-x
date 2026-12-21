# Team roles, the shared register and recurring checks (X-LAB packet 14)

`integrations/web/team.py` (standard library) keeps its own `team.sqlite3` beside the project store. It changes the project store only through its normal commands. It is not wired into the dashboard or a timer yet; see the end of this page.

## Grants

A grant names exactly these things:
- one project;
- one principal;
- one role;
- the branches it covers (`*` for all);
- an optional expiry.

| Role | May |
|---|---|
| viewer | Read the project's register, jobs and runs |
| operator | The above, plus start a replay or regression job, and stop (disable) a schedule |
| maintainer | The above, plus write the register (decisions, failed approaches, incidents, supersession, adopting a proposal), and create and enable schedules |
| owner | The above, plus grants and revocations, the project's stop switch, the box's scheduler switch, and the sanitized audit export |

- **One project per check.** Every check names the project, so a branch with the same name in another project is unrelated. Jobs, register entries and runs are listed only within one project, and only for the branches the grant covers.
- **Revoked or expired grants count for nothing.** A schedule whose author's grant is gone has its runs held, never started.
- **The first owner.** The project store's owner gets the first owner grant (`bootstrap`). The last owner cannot be revoked.
- **Merging, deploying, releasing and publishing are not capabilities of any role.** Asking for them is refused, and the module has no code that does them: they stay with people.

## The register

**Kinds.** Decisions, failed approaches and incidents (maintainers and owners). Each records its source (`person:<who>`, or `person:<who>, adopting <proposal>`), an optional branch and expiry, and what it supersedes.

**Search.** `search` matches every word, within the project and the caller's branches. It marks each entry `current`, `superseded by <id>` or `expired`, and lists current entries first.

**Model proposals are a separate kind.** `propose` records them; a model can propose, never decide. A proposal cannot supersede anything or be superseded. A maintainer turns one into a decision with `adopt`, which cites it.

**Nothing in the register is policy.**
- Permissions come only from grants.
- Acceptance and verification rules come only from the project store's goals and work items.
- `agent_context(project, goal)` gives an agent the policy from the store. Separately, it gives the current, unexpired register entries, labelled as advisory data that never grants permission or changes acceptance rules.

## Recurring checks

A schedule is either a **regression** replay or a weekly **digest**.

| Setting | What it is |
|---|---|
| Target | A branch, a goal, and the cases to replay |
| When | A time (`HH:MM`) in an IANA time zone, daily or on one weekday |
| Missed-run rule | `latest`: after downtime, run once for the most recent missed slot. `skip`: run a slot only within an hour of it. Every other missed slot is recorded as `missed` |
| Per-run cost cap | US$0 to US$100 |

**Off by default.** Schedules are created disabled. Maintainers enable them; operators may disable them. Nothing ticks until the owner turns the box's scheduler switch on.

**One run per slot.** Each due slot is identified by its nominal local time.
- A time skipped by a spring-forward change runs at the shifted time, once.
- A time repeated by a fall-back change runs once, the first time.
- A run row is unique per schedule and slot, and is started by the one process that claims it. A claim left by a crash is taken over after ten minutes.
- So duplicate ticks, parallel processes and restarts start each slot once.

**Holds.** A run is held, and nothing is started, when any of these is true:
- its estimate (cases × minutes per case × the project's runner price) is over its cap;
- the project budget cannot cover it;
- there is no runner price;
- it needs more minutes than the project allows at once;
- the project is paused or archived;
- its author's grant is gone.

**What a run is.** A regression run is a work item for the grader role, writing nothing, with one runner reservation in the project store. A digest is a plain-text summary of the week (runs, holds, register changes, open incidents, spend), kept with the run. Sending it is left to the messenger.

**Stop controls.**
- An operator or maintainer disables a schedule.
- The owner's `stop_all` disables every schedule of the project and cancels its queued runs. It stays in force until `lift_stop`: enabling is refused meanwhile, and a schedule enabled by a race still does not tick.
- The box's switch stops everything.

## Audit

Every grant, revocation, register entry, schedule change, run (queued, held or missed), stop and export is appended to a hash-chained audit log.

The owner's `export_audit(project)` returns that project's entries. Tokens, keys and `password=`-style values are redacted, and every e-mail address appears as a stable pseudonym. The export also says whether the chain is intact, and where it breaks if an entry was edited or removed.

## Not wired yet

- **No dashboard screen and no timer.** `python3 team.py tick <team.sqlite3> <projects.sqlite3>` is one tick, for a systemd timer, and does nothing while the switch is off.
- **No dispatcher.** Nothing picks up a queued regression run yet; that belongs to the lab controller.
- **No delivery.** Digests are not sent to the messenger.
