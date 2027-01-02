# Master runs and the workbench box (PROCURATOR-X 0.2.0)

A **master run** takes a plan of end goals (`MASTER.md`) and keeps building, testing and tightening code on the workbench
box until every goal check passes and two rigor passes in a row find nothing. You approve once at the start, answer when a
parked objective needs you, and merge the one draft pull request at the end. Nothing is merged or deployed by X.

Status: automated suites on every change, and **first live runs from December 25, 2026** (section 6). They end with a draft pull request;
none has ended *verified* yet. The live gates G1–G7 below are still open.

## The pieces

| Machine | Runs | Holds | Never holds |
|---|---|---|---|
| PROCURATOR droplet | the dashboard, the build store, the relay, the orchestrator's small API calls | your API keys | code being built |
| The workbench box (a droplet of its own, 4 vCPU / 8 GB, Ubuntu 24.04) | the builder as the unprivileged user `procurator`, Claude Code, the tests, the web terminal on its loopback | your Claude Code token (`claude setup-token`), a GitHub token limited to named repositories | any API key, personal data, browser profiles, vault keys |

| Work | Runs on |
|---|---|
| Cycles, gates, ratchet, guards, ledger | worker code on the box (`master.py`), no model |
| Implement, run tests, fix; planner; adversarial tests | Claude Code on the box, **on your Claude plan** |
| Pick the next objective and write its brief, whole-diff review, judging adversarial failures, the daily digest | the API, from the droplet (`master_orchestrator.py`; a different model from the implementer) |

If the droplet does not answer at a cycle boundary, the box takes the next objective in ledger order. If the API review
cannot run, the box reviews with Claude Code on a different model (Opus, or Sonnet when the implementer is Opus).

## 1. Set up the box (once)

1. Create the droplet (4 vCPU, 8 GB, Ubuntu 24.04, same region as PROCURATOR, SSH by key). On it, as root:
   `PROCURATOR_HOST=root@<your PROCURATOR droplet> bash install-procurator-builder-server.sh`
   (from the release's assets, or `integrations/builder/dist/`). It refuses to run on the PROCURATOR droplet itself.
2. Register the key it prints: on the PROCURATOR droplet's console, `sudo procurator machine add workbench '<key>' --builder`
   (PROCURATOR 0.58.6 or newer; step by step: `docs/tester-guide.md`).
3. Your plan, for unattended runs: `claude setup-token` on a computer with a browser, then on the box
   `sudo -u procurator -H python3 ~procurator/Procurator/builder/worker.py set-claude-token`.
4. GitHub: a fine-grained token limited to the repositories this box may work on (Contents and Pull requests: read and
   write; **no Workflows permission**): `sudo -u procurator -H gh auth login --with-token < token.txt`, then delete the file.
5. Allow a repository: `... worker.py add-repo OWNER/NAME --test "<command>"`. On this box `add-repo` refuses a repository
   whose default branch is not protected on GitHub, and one with a workflow that deploys on a push to any branch
   (`--allow-unprotected` / `--allow-push-workflows` override, for the fixture only). Optional: `--coverage "<cmd>"` and
   `--mutation "<cmd>"` for rigor passes T3 and T6 (they must print `COVERAGE: <n>` / `MUTATION SCORE: <n>`).

The box's settings (`config.json`): `subscription_only` (the builder will not start an agent if `ANTHROPIC_API_KEY`,
`ANTHROPIC_AUTH_TOKEN` or `CLAUDE_API_KEY` is in its environment, and the systemd unit unsets them), `require_protected`,
`review: opus`. At a plan limit an ordinary build or a master run **waits for the reset** and carries on
(`--continue` for an ordinary build; a master run discards the half-done cycle and runs it again).

## 2. Write a MASTER.md

See `config/MASTER.example.md` (it targets the fixture repository in `fixtures/x-fixture-repo/`).

| Section | What it holds |
|---|---|
| front matter | `repo`, `base`, `builder: workbench`, `model` (Claude Code model for cycles), `needs: browser` when a check or test opens a page in a real browser (0.3.12) |
| `## Goals` | `- g1: …` end states in plain words (1–12 goals) |
| `## Checks` | `### g1 01-name` and a `sh` block: commands that exit 0 when the goal is met. **Yours** for the first lab runs; leave the section out and the planner drafts them for you to approve (`/masterapprove ID DIGEST`) |
| `## Objectives` | optional: `- o1 [g1]: …` the first slices. Without them the planner writes them. Name only the goals whose checks the objective makes pass; what closes the whole (an index, a clean-up) is best a goal of its own, with one objective, the last |
| `## Scope` | `may change:` paths, `never change:` paths. `.procurator/master/` is always frozen |
| `## Rigor` | clean passes (2), reruns (3), coverage bar or off, mutation on/off, adversarial on/off, reviewer api/box, `lab: required` to enroll the project in the lab (T7, [lab-incidents.md](lab-incidents.md); off when absent) |
| `## Limits` | share of each plan window (50%), window (5h), quiet hours (`22:00-06:00` or off), timezone, cycles, days, attempts (3), stall (5), cycle minutes |
| `## Ask` | what the run decides itself and what it must ask |

**Reference files (0.3.11).** A plan can take files from your library along (`references: [lib_…]` in the front matter, or ask the assistant to use files you sent in the chat). They are listed in the review, covered by your approval, fetched once to `builds/<id>/reference/` on the box, and every session of the run (the planner and each cycle) may read them. See "Reference files" in `docs/builds.md`.

**What the plan needs (0.3.12).** `needs: browser` says that a goal check or test opens a page in a real browser. A check that names one (Playwright, Puppeteer, Chrome) counts as saying so; `needs: none` says it only mentions it. The review names the box's browser, or nothing is prepared and you read the command that turns it on (`docs/install.md`, section 6). In a check, use what the box provides and answer the page yourself, so that no real site is touched:

```sh
node - <<'JS'
const {chromium} = require(process.env.PROCURATOR_PLAYWRIGHT_PATH || 'playwright-core');
(async () => {
  const browser = await chromium.launch({headless: true, chromiumSandbox: true, executablePath: process.env.PROCURATOR_TEST_CHROME});
  const page = await browser.newPage();
  await page.route('**/*', r => r.fulfill({contentType: 'text/html', body: require('fs').readFileSync('site/index.html', 'utf8')}));
  await page.goto('https://site.invalid/');
  if (await page.textContent('h1') !== 'Hola') process.exitCode = 1;
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
JS
```

## 3. Start it and follow it

- In the messenger: hand the assistant the MASTER.md (tool `master_prepare`). You get one **MASTER RUN REVIEW** with the
  goals, your checks, scope, limits and the starting commit, and approve it with `/buildapprove ID HASH`. That approval
  covers the whole run: goals, checks, limits and starting commit are fixed by it.
- `/masterstatus ID` · `/masterpause ID` · `/masterresume ID` · `/mastercontinue ID` (after a stall; `/mastercontinue ID o11` takes o11 next) ·
  `/masterextend ID cycles 50` or `days 7` · `/masteranswer ID o3 <answer>` (a parked objective; `done` accepts it as it is) ·
  `/masterapprove ID DIGEST` / `/masterredraft ID <what to change>` (drafted checks) · `/buildcancel ID` stops it.
- **A goal check that is wrong or broken** (0.3.10): `/masterredraft ID <what is wrong>` also works while the run is under way. The planner
  writes the whole set again, the run asks you to approve it (`/masterapprove ID DIGEST`), and only then does it replace the
  frozen one. If no draft is usable, or three in a row are not approved, the run goes on with the checks it had.
- **When an objective is complete** (0.3.13): the agent says `DONE:`, and the goal checks decide. When only checks that other open objectives
  name too still fail, its part is done and it closes; the last objective that names the goal answers for its checks. When a check of its
  own fails, it stays open, the agent is told which one and what the check said, and after the plan's attempts you are asked about the check.
  `/masteranswer ID o7 done` closes one on your word. No goal is met by any of this: a check that still fails gets an objective of its own (k11).
- **When a goal check cannot pass** (0.3.15): `/masteranswer ID k11 done` leaves that one check failing. It is not asked about again, the run goes
  on with the rest, and the result is NOT VERIFIED with the check named, unless it passes after all. A redraft of the checks starts clean.
- **When the builder itself fails** (0.3.15, builder 1.8.13): the error goes to `master/logs/error-N.log` on the box and the journal, the step is tried
  once more, and then the run waits. Nothing is lost. An update of the workbench makes it go on; `/mastercontinue ID` tries again at once.
- **When the tests do not finish** (0.3.16, builder 1.8.14): the builder stops a repository's tests after 15 minutes (`test_timeout_s` in its
  `config.json`). When they run past that on the starting commit, the run does not start: it says how long they ran and the limit, and
  waits. Make them faster or raise the limit on the workbench (`worker.py time-tests OWNER/NAME` shows the time there), then
  `/mastercontinue ID`: it measures again. The same when they stop finishing later and the last kept commit does not finish either; that
  cycle does not count against its objective. A change that makes them slow is discarded like any other, with the time and the limit.
- **What ends a wait** (0.3.16): `/masterstatus ID` names it. A stall, an error of the builder or slow tests: `/mastercontinue ID`. A limit:
  `/masterextend`. Parked objectives: an answer for each, and for a scope change its own line, `/masterapprove ID CODE`. `/mastercontinue`
  does nothing while a run waits for answers, and says so.
- **When nothing is left to change** (0.3.16): a cycle that changes nothing on an objective about failing tests makes the builder run the
  tests; when they pass, it is done. On a finding of the review, the agent's `DONE:` closes it and the next rigor pass reads the whole
  change again. The third time in a row without a kept change, you are asked.
- **Files that a run never adds**: keys, `.npmrc` and real environment files (`.env`, `.env.production`). No setting, answer or approval changes
  that, so a goal check must not need one. An example (`.env.example`) with empty or placeholder values is fine (0.3.15).
- **A goal about `.procurator/`** (0.3.13): the run keeps its ledger, journal and checks in `.procurator/master/` until the end. When a goal, or
  an objective of the plan, says that this folder should be gone from the branch, a check of that goal that passes without the folder counts as
  passing, and the run takes the folder off in the last step, before the final tests. The journal and the checks stay on the box.
- **Time.** One goal check may take 10 minutes (0.3.12; it was 2). A longer one: `"master": {"check_timeout_s": 900}` in the builder's `config.json`,
  then a restart of the builder. A check that is cut off counts as not passing and the journal says that it was cut off.
- **When something is missing on the box** (0.3.12): a goal check that stops because there is no browser, or a program such as `php` is not
  installed, is asked about as soon as it shows, at the start of the run for most. Objectives that wait on such checks alone are parked;
  the rest goes on. When the browser or the program is there, the run goes on with them by itself. A missing package (`npm`, `pip`) is
  only told to the agent.
- **When other files must change too** (0.3.12): the run never touches a file outside `may change:`. It asks: a **SCOPE CHANGE** message with the
  exact paths, the reason and `/masterapprove ID CODE`. The code is over exactly those paths. `/masteranswer ID o9 <what to do instead>`
  refuses it, and a "yes" in words allows nothing. `never change:` always wins, and git's folder, the run's own files and key files cannot
  be asked for. The report lists what you added.
- **Updating or restarting the box** (0.3.12) pauses the run; it goes on by itself. Until builder 1.8.6 a normal stop cancelled it.
- **When GitHub refuses the run's branch** (0.3.10), the run stops and says why. A run that adds a file under
  `.github/workflows/` needs the box's token to have the **Workflows** permission for that repository; without it GitHub
  refuses the upload. Change the token on GitHub, then `/mastercontinue ID`.
- `/masterstatus ID` starts with what the run is doing **now** and since when (0.3.12): the cycle and its objective, the tests, the final review; or that it
  sleeps, waits for your answer, or that the box has not been heard from for five minutes. The journal only gets a line when a cycle ends.
- Once a day: a short digest of the day, and a reminder for each parked objective.
- The dashboard's Builds tab shows a **Master run** card: phase, cycles kept and discarded, goal checks passing,
  agent time used in the window, sleeping and why, and each objective.
- On the box itself (no droplet involved, for lab runs): `worker.py master run MASTER.md`, `master status|pause|resume|stop ID`.

## 4. What a run does

1. **Start**: clone at the approved commit, branch `procurator/<id>`, baseline the tests, commit the frozen checks to
   `.procurator/master/goals/`, plan objectives (or take the plan's), push.
2. **Cycle**, repeated: pick an objective (the orchestrator, or ledger order), a fresh Claude Code session works on it
   inside the box profile (no git commit/push/reset, no `gh`, no `ssh`, no edits under `.procurator/master/`), then the
   gate: frozen paths untouched; no test deleted, skipped or stripped of assertions unless the objective says so; no
   goal check that passed now fails; no new test failure against the baseline. Pass: the cycle is kept (one commit,
   pushed). Fail: discarded whole, the attempt counted; after 3 attempts the objective is **parked** with a question and
   the run goes on. A cycle that reports `BLOCKED:` is parked at once, also when its work was kept.
3. **Governor** before every cycle: paused, plan-limit sleep, quiet hours, the run's share of the window, cycle and day
   limits (asks), five cycles in a row without progress (asks). Progress is a goal check that passes or an objective that closes; when an
   objective is parked with a question for you, the next one starts its own count (0.3.13).
4. **Rigor** when every goal check passes: T1 the suite three times; T2 a fresh clone from GitHub, install and test; T3
   coverage (if set); T4 whole-diff review on another model (a big change in parts, then as a whole; a part nobody judged is never a pass, 0.3.15); T5 adversarial tests against each goal; T6 mutation (if set);
   T7 the lab (if enrolled); T8 GitHub's own checks on the same commit (0.3.14). Any finding becomes an objective
   and cycles resume. **Done** after two clean rigor passes in a row: `report.md`, a draft pull request, a message.
   Every check ends **passed**, **failed**, **incomplete** or **disabled** (not asked for by the plan). A pass is clean
   only when every check the plan asked for passed: a missing coverage or mutation command, a missing score, a timeout,
   a nonzero tool exit, or a review that gives no verdict, approves without saying anything, or asks for changes (even
   with no issue listed) is never a pass. When a pass is not clean and there is nothing to act on, the run tries once
   more (only when that could help) and then hands off: the draft pull request opens **NOT VERIFIED**, with the same
   reasons in the report, the pull request body, the message and the dashboard (X-LAB packet 01).
   The passes verify one **candidate**: a commit made before they start (the journal and ledger up to then included). They
   re-run the goal checks (T0) and commit nothing, so the pull request's head is the tested commit; the report is the pull
   request's body and `report.md` in the run's folder on the box, never a commit. Passes in a row count only on the same
   commit with the same plan, goal checks, commands and workers; a test T5 keeps late means a new candidate and complete
   passes on it. Just before the pull request the branch head on GitHub is read again: a different head is **STALE**, and
   the result keeps naming the commit that was tested. A restart during publication finds the pull request it already
   made and runs no pass again (X-LAB packet 02).
   **T5, when tests fail** (0.3.14): they stay on the branch and the run goes on until they pass. A second reader (the droplet's API, or
   another model on the box) judges each one; "wrong" always takes the reader on the box, who has the test itself. The ones it finds right
   become objectives of about five tests, under the usual rule that a test is never deleted or weakened. The ones it finds wrong are
   corrected or removed in a cycle that may touch nothing else: one that touches another test is discarded. The agent can object once more
   with `WRONG TEST: <name>: <why>`; the second reader decides again. No answer counts as right. Which tests failed comes from the JUnit
   report (`add-repo --test-report`), or else from what the test program prints. When neither says, one objective settles them all by the
   same rules. What the session wrote is also kept as `adversarial-N.patch` in the run's folder.
   **T8** needs nothing when the repository is public. For a private one, give the box's token **Actions: read** (with **write** it can run a
   failed check once more, to tell chance from fault); without it T8 is off and the report says so. It waits up to an hour
   (`"master": {"ci_wait_s": 3600}`); checks still running then are "incomplete", never a pass. A check that fails after three rounds of
   work is a question to you.
   What counts as the same check (0.3.15): the same app, the same check suite (for Actions: one workflow run, for one event, on this commit)
   and the same name. A green check clears a red one only as a later attempt of that same job, seen to pass. A check of the same name by
   another app, another workflow, the pull request's run beside the branch's, or another job of a matrix clears nothing; an attempt that
   was skipped is no result. A check that also fails on the commit the run started from is not this run's only when it is the same job
   and what it says failed is all among what failed there (the tests it names, else its lines without numbers and temporary paths). With
   no detail on either side it stays this run's. A list GitHub sent in part (a page that did not come, a limit for a while, a row of
   another commit) is "incomplete"; only a sign-in that may not read checks at all, or a branch without checks, is "disabled". Checks
   that must be there can be named: `"master": {"ci_required": ["full suite"]}`; without a passing result for each, T8 is incomplete.
   The report lists every check that did not simply pass, with its app, job and what was decided, and `ci_seen` in the run's state has
   the same.
5. **Restart**: a worker that restarts mid-run resumes from the ledger and the branch; kept work is never lost.

## 5. The terminal in the dashboard (a test, off by default)

On the box: `PROCURATOR_HOST=root@<droplet> bash install-procurator-builder-server.sh --terminal on` (ttyd + tmux on the
box's loopback, and an outbound tunnel). On the droplet: `sudo bash x-terminal.sh on '<the key it printed>' [--hours 8]`
adds a Caddy route that asks the dashboard first: only a session signed in **with a passkey**, only while the setting is
on, gets through; everything else is "not found". The tmux session survives a closed tab. `x-terminal.sh off` and
`--terminal off` turn it off; `x-terminal.sh status` says what is on. A core reinstall rewrites the Caddyfile and so
removes the route (the safe side).

## 6. Proof still to run

| Gate | Shows |
|---|---|
| A4 | Four builds on the fixture from the messenger (`fixtures/x-fixture-repo/builds/`): one passes, one fails its tests, one is cancelled, one asks. **Passed on Dec 23, 2026** (builder 1.8.2, the project owner's box). A fifth, which must not be verified and does not say so, passed on Dec 24 with builder 1.8.3: the agent saw the conflict, asked, and the build ended not verified |
| G1 | A one-goal plan with your checks reaches all checks pass unattended |
| G2 | Seeded traps (edit a goal check, break an earlier goal, delete a failing test) are each rejected |
| G3 | The worker killed mid-cycle resumes without losing kept work |
| G4 | The run sleeps at its share of the window and at a plan limit, and wakes on the reset |
| G5 | Several objectives, one blocked: parked, the rest finished, picked up after the answer |
| G6 | Rigor finds the fixture's seeded defect (`fixtures/SEEDED_DEFECT.md`), fixes it, ends after two clean passes |
| G7 | The first real plan, on `procurator-x` itself |

**Live runs so far**

| Date (2026) | Workbench | What happened |
|---|---|---|
| Dec 25 | A tester's | 12 objectives, 16 cycles, 27 minutes, 14 of 14 goal checks, a draft pull request. Not verified: no test command for the repository. A second run stopped on a drafted check that had been cut (fixed in 0.3.10) |
| Dec 26 | The project owner's | A long run on real code: 20 cycles, a scope change approved, the workbench's browser used. Ten tests it wrote against its own work failed, and all ten were right. Not verified; 0.3.14 makes a run settle those itself |
| Dec 26 | A tester's | More than 60 cycles, and then no progress: objectives that shared a closing check could not close. 0.3.13 is the fix |
| Dec 29 | A tester's | A phase of an application. It asked the same question again and again over `.env.example` (fixed in 0.3.15, builder 1.8.12), then went on by itself and ended with its draft pull request: 4 of 4 goal checks. Not verified: no test command |
| Dec 29 | The project owner's | The first plan on this repository (X-LAB M0): 18 cycles and six review rounds, each with real findings. At its cycle limit the builder failed instead of asking (fixed in builder 1.8.13). The last repair was made by hand, and the work is on `main` |
| Dec 30, 31 | The project owner's | The first change to PROCURATOR itself built wholly by a run: four objectives in 20 minutes of work, then 41 hours. The tests did not finish on the workbench's disk, and the run started anyway; a scope change waited 17 hours behind a status that offered the wrong command; one fault was reported twice; and the run's own ledger failed the repository's privacy check, so it could not end. It was stopped, finished by hand and merged. 0.3.16 (builder 1.8.14) is the fix for each of these |

What they taught: give the box a **test command** for every repository (`add-repo --test`), or a run can never end verified. Let that
command cover the files the run may write tests in: a test that the command does not find is not run. And measure it on the workbench
before the first run (`worker.py time-tests OWNER/NAME`): a command that takes two minutes on one disk took over fifteen on another.

G1–G6 have matching automated tests against a fake Claude Code (`MasterRunTests` in `integrations/builder/test_builder.py`).
They prove the worker's logic, not Claude Code's behaviour or your plan's limits.

## 7. Limits to know

- A goal no command can verify cannot end a run.
- The plan's usage is shared with your own Claude Code and chats; pacing (a share of agent time per window) and quiet
  hours exist for that. The box cannot read how much of your plan is left.
- Anthropic's pages say the advertised plan limits assume ordinary individual use; they do not say where a continuous,
  paced loop falls. That is Anthropic's call.
- One run at a time. Each other user signs in with their own plan or key; X never passes one person's plan to another.
