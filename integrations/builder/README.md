# PROCURATOR builders (code builds on the owner's Windows PC and Mac)

Built Nov 5, 2026. PROCURATOR writes a build packet, and the owner approves the exact packet in Telegram. A builder then runs Claude Code or Codex using their own subscriptions and opens a **draft** pull request. The builders are:

- **windows**: the owner's always-on desktop (Ryzen 5, 16 GB), running inside WSL2 Ubuntu
- **mac**: the owner's Mac

Nothing is merged or deployed automatically.

```
Telegram ──▶ main agent: build_prepare ──▶ BUILD REVIEW (who can run it) ──▶ /buildapprove ID CODE
                                                             │ queue/<id>.json (droplet)
builder worker (Windows PC in WSL / Mac) ──ssh, its own restricted key──▶ build-relay.py --builder NAME: hello · pull · report
      │ fresh clone → branch procurator/<id> → claude -p / codex exec → checks → repo tests (that machine's config)
      └▶ git push branch → gh pr create --draft ──▶ report(done, PR link) ──▶ Telegram "BUILD READY"
```

## Live builds (worker 1.4.0, Nov 8)

A build is no longer a black box. While the agent works:

- **Progress streams back.** Claude Code runs with `--output-format stream-json --input-format stream-json`; Codex with `codex exec --json`. Every few seconds (`progress_s`) the worker reports what the agent said, which files it touched and which commands it ran; the relay appends it to `progress/<id>.jsonl` and the plugin turns it into Telegram digests, `/buildlog` and the dashboard's live log.
- **The owner steers.** `/buildnote ID text` is queued by the plugin under `notes/<id>/`; the relay hands each note to the worker once, with the answer to its next report; the worker sends it to the agent as a user message that starts with `OWNER:` (Codex: a new `codex exec resume --last` round). A note that comes with any report, the checks' included, is kept until the agent has it (1.8.3).
- **The agent can ask.** The prompt tells it to reply with one line `QUESTION: …` and wait when it needs a decision. The worker reports `waiting_owner` with the question, in every report until it is answered, the owner gets a BUILD QUESTION message at the server's next look (every 30 s), and their note resumes the agent. Waiting does not count against the time limit; after `wait_minutes` (default 60) a message that begins with `PROCURATOR:` tells the agent to use its judgement, and that the owner has not decided. Questions and answers go to the reviewer and into the pull request (`Job.said`, 1.8.4).
- **The packet may name the model** (`model`), passed as `claude --model` / `codex -m`. The builder can restrict it (`models`) and set defaults (`default_models`) in `config.json`.

Config keys: `live` (true; false restores the one-shot run), `wait_minutes`, `progress_s`, `max_rounds`, `models`, `default_models`. Nothing about pushing, path or secret checks changed: the agent still cannot push, and every change is checked before the branch leaves the machine.

## Verified pull requests (worker 1.5.0, Nov 8)

When the agent says it is done, `Job.verify` runs three gates and sends failures back to it as `VERIFICATION:` messages (up to `verify_rounds`, default 2):

1. **Acceptance checks**: the prompt makes the agent write `.procurator/checks/NN-<slug>.sh` for each DONE WHEN item; `run_checks` runs them (timeout `check_timeout_s`); failed or missing → feedback.
2. **Tests**: the repo's test command from this machine's config; failure → feedback.
3. **Independent review** (`review_diff`): the other installed agent (`review: auto`), or the one the packet names, reads the staged diff read-only (Claude Code: `--permission-mode default`, Read/Grep/Glob/git diff only; Codex: `--sandbox read-only`) and answers one JSON object (`approve` | `request_changes`, summary, issues). From 1.8.11 a change over 60,000 characters is read in parts (`split_change`, `review_change`; at most `review.parts`, 20), a session each and one for the whole; a part without a verdict makes the review `incomplete`, which is never a pass. `request_changes` → feedback once; then the review stands.

After the gates: the usual path/secret/size checks, commit, optional **screenshots** (`screenshots`: the repo's `preview` config starts the app, `url_up` waits for it, headless Chrome from `tools.chrome` or a common path captures each `paths` entry into `.procurator/evidence/<id>/`, committed), push, draft PR whose body (`pr_body`) opens with a Verification section. The report carries a size-limited `verification` object (checks, review, rounds, unresolved, screenshots, passed) which the relay validates and the plugin shows.

**Long-horizon packets:** `track_pr` records every PR this builder opens in `prs.json`; `pr_states` re-checks open ones with `gh pr view` every 5 minutes for 21 days and the result rides in `hello` (`prs`); the relay writes `pr_state` / `merged_at` into the build's report, the plugin tells the owner about merges, and packet steps `awaiting merge:<build id>` become eligible.

## Honest test results (worker 1.6.0, Nov 21)

PROCURATOR-X build plans, Plan 5 Part A. A test result now says what it can be trusted for:

- **How long the tests take here** (1.8.14). `worker.py time-tests OWNER/NAME` clones the repository's branch, runs its install and test commands once with the environment and the time limit a build's tests get (`test_timeout_s`, 900 seconds), and says what the time means. `add-repo` does the same when it is given a test command (`--no-time` leaves it out). A result that timed out says how long the tests ran and the limit. Tests that did not finish on the base commit excuse no later failure: "already failing" needs a base commit whose tests ran to their end and failed.
- **Per-test results.** Tell the builder where the test command writes its JUnit XML: `worker.py add-repo OWNER/NAME --test "npm test" --test-report "reports/*.xml"`. pytest (`--junitxml=reports/py.xml`), `node --test --test-reporter=junit --test-reporter-destination=reports/node.xml` and Playwright write it themselves; Jest and Go need a reporter. Without a report the suite is judged by its exit code, as before. Report files the repo neither tracks nor ignores are removed after reading, so they never reach the pull request. Reports with a DOCTYPE or an entity are refused.
- **Baseline.** Before the agent starts, the tests run once on the base commit (`baseline: true`, kept per base commit for 14 days in `~/Procurator/builder/baselines/`). Each failure is then **new**, **already failing** (it failed on the base commit too) or, without a baseline, just **failing**. The agent is told which tests already failed and to leave them alone; only new failures (and timeouts, or a failing exit code with every test passing) go back to it as `VERIFICATION: TESTS`.
- **Flaky tests.** A run with a failure that might be new is repeated (`test_reruns`, default 1, at most 2). A test that passes on the repeat is **flaky**: listed, never sent back, and never counted as a pass.
- **Five states.** passed · failed · not run (no test command) · could not run (the command could not start) · stale (the pull request's head moved past the tested commit; the builder now reads `headRefOid` when it re-checks open PRs).
- **Honest "verified".** Verified only when the tests passed at the commit, every acceptance check passed, and the review (when on) approved. Otherwise the report carries `gaps`, one sentence each, shown in the PR, BUILD READY and the dashboard. Before 1.6.0 a build with no test command and a reviewer that could not run was "all gates passed".
- **Results describe the final code.** Each verification round resets the results, and a gate that fails with no round left no longer skips the gates after it.
- **No credentials in checks and tests.** `scrub_env: true` (default): acceptance checks, the test command and the preview server get PATH, HOME, locale and terminal variables, `PROCURATOR_BUILD`, and the repo's own `test_env` (`--test-env NAME=value`; values that look like real keys are refused). `isolate_home: true` also gives them an empty HOME inside the build folder. **Limit:** this removes credentials from the environment, not from the disk — a script can still read files in your home folder, and the coding agent's own Bash calls still run with its environment. Keep personal builders on repos you trust until the on-demand test machine (Plan 2) runs this work in containers.

Config keys: `baseline`, `test_reruns`, `scrub_env`, `isolate_home`; per repo `test_report`, `test_env`. Update the relay before the worker (`bash bin/setup-builder.sh` does both, in that order); a 1.6.0 worker's extra fields are dropped by an older relay, and a 1.5 worker's reports are still accepted.

## Pinned starting commit (worker 1.7.0, Nov 21)

A 1.7.0 worker reports, with each heartbeat (refreshed every five minutes, through this machine's `gh` sign-in), the commit
each allowed repo's default branch points at, and `contract: 2`. When the droplet prepares a build it pins that commit into
the plan, so the approval code and the dashboard's passkey approval cover it. The worker clones the branch, checks out exactly
that commit (fetching it if the branch moved), reports it before the agent starts, and fails without running anything if the
commit is gone. A pinned build is never handed to an older worker. Acceptance items about the existing suite as a whole are
judged by the test gate against the base commit (a check script whose first line is `# procurator: test-gate`); the tests that
already failed on the base commit are listed in the file named by `$PROCURATOR_BASE_FAILING`.

## The workbench box and master runs (worker 1.8.0, Dec 19)
- `dist/install-procurator-builder-server.sh` installs the builder on a server of its own (Ubuntu 24.04) as the user
  `procurator` with a systemd service, Claude Code, gh, tmux and ttyd, and a firewall that lets SSH in and nothing else.
  It embeds `worker.py` and `master.py` (`bundle.py` builds it from `install-server.sh.in`). `--terminal on|off` runs the
  web terminal on the box's loopback with an outbound tunnel; `--remove` takes the builder off.
- `subscription_only` (set on the box): no agent starts with an API key in the environment; Claude Code runs on the owner's
  plan through `CLAUDE_CODE_OAUTH_TOKEN` (`worker.py set-claude-token`) or its own sign-in.
- Plan limits: a run that stops at "usage limit reached" waits until the reset (reported as running, "Paused until ..."),
  then continues the same conversation (`--continue`); a master run drops the half-done cycle and runs it again.
- `require_protected` (set on the box): `add-repo` refuses a repository whose default branch is not protected, or that has
  a workflow deploying on a push to any branch.
- `master.py`: the master-run loop (contract 3: a builder with it says so in `hello`, and only such a builder gets master
  runs). See `docs/master-runs.md` at the top of this repository.

## Which builder runs a build

The packet's `builder` field decides:

- **`any`** (the default): the first builder that is online and has the repo on its own allow-list. That is normally the Windows PC, which is always on.
- **a builder name** (`"windows"` or `"mac"`): used when the owner asks for a specific machine.

The BUILD REVIEW shows which machines can run the build and whether they are online. An approved build waits up to 24 hours for a builder and then expires.

## Safety design

- **Builders pull work; the droplet never pushes it.** Each builder's `authorized_keys` line is `restrict,command="…/build-relay.py --builder NAME"`.
  - Its identity comes from the key, not from anything the builder sends.
  - A builder can only claim builds meant for it (or for `any`) whose repo is on its own list.
  - A builder can only report on builds it claimed.
- **Each machine's own allow-list decides.** The repos and test commands live in `~/Procurator/builder/config.json` on each machine, never in the packet.
- **Exact approval.** `/buildapprove ID CODE` binds to a hash of the packet. A packet waits 30 minutes for approval; an approved build waits 24 hours for a builder.
- **The agent cannot push.**
  - While the agent works, the push URL points nowhere.
  - Claude Code runs with `acceptEdits` and a short Bash allow-list. It is denied `git push`, `git remote`, `git config`, `ssh`, `scp`, `curl`, `wget`, `gh` and WebFetch.
  - Codex runs with `--full-auto`, which keeps it in its workspace sandbox with no network.
- **Checks before any push.** The change is blocked if:
  - it touches a file outside the allowed paths;
  - it adds a secret file (`.env*`, keys, `.npmrc`, `credentials*.json`, …). An example (`.env.example`, `.sample`, `.template`, `.dist`) is allowed when no value in it looks real (1.8.12);
  - it adds anything that looks like a key or token;
  - it changes more than 200 files or 20,000 lines.
- **The builder's own commits are plain.** They run without signing, and repository hooks never run.
- **Restarts and duplicates are handled.**
  - A build that was running when its machine restarted is reported as failed, not left hanging.
  - Only one worker runs per machine (a lock file enforces this).
- **WSL uses Linux tools only.** The builder ignores Windows programs that are visible from WSL (`/mnt/c/...`).

## Files

| Where | File | Role |
|---|---|---|
| Builder | `~/Procurator/builder/worker.py` | Background loop and CLI: `check`, `add-repo`, `remove-repo`, `list` |
| Builder | `~/Procurator/builder/config.json` | Name and label, allowed repos (branch, test command, agents), tool paths, relay command |
| Mac | `~/Library/LaunchAgents/org.primaris.procurator-builder.plist` | Keeps the Mac worker running while the owner is logged in |
| Windows | Task Scheduler entry "PROCURATOR builder" | At sign-in, runs `wsl.exe … worker.py run` hidden and restarts it if it stops. Fallback if Task Scheduler refuses: a hidden starter in the Startup folder |
| Builder | `~/Procurator/builds/<id>/` | Clone, `prompt.md`, `agent.log`, `tests.log`, `pr-body.md` (kept 7 days) |
| Droplet | `/opt/procurator/bin/build-relay.py` | Forced command, one key line per builder |
| Droplet | `state/procurator-build/` | Plugin: `jobs.json`, `queue/`, `cancel/`. Relay: `claims/`, `reports/`, `builders/<name>.json` |
| Gateway | `integrations/web-plugin/builds.mjs` | Tools `build_prepare` (with `builder`), `build_status`, `build_cancel`; commands `/buildapprove`, `/buildcancel`, `/buildstatus`, `/buildreview`; 30-second sweep sends Telegram notices and expires stale builds |
| Repo | `integrations/builder/dist/install-procurator-builder-wsl.sh` | One-file Windows installer with worker.py embedded. Rebuild it with `python3 integrations/builder/bundle.py` |
| Box | `~procurator/Procurator/builder/master.py` | Master runs (1.8.0): the cycle loop, guards, ratchet, governor, rigor phase. State in the plan branch under `.procurator/master/` and in `~/Procurator/builds/<id>/master/` |
| Box | `/etc/systemd/system/procurator-builder.service` (+ `procurator-terminal*.service` when the terminal is on) | The builder as the user `procurator`; API key variables unset |
| Repo | `integrations/builder/dist/install-procurator-builder-server.sh` | One-file workbench-box installer with worker.py and master.py embedded (same `bundle.py`) |
| Gateway | `integrations/web-plugin/master.mjs` | `master_prepare`, the master review, `/masterstatus` and the other `/master…` commands, answering the box's orchestrator requests |
| Droplet | `integrations/web/master_orchestrator.py`, `x-terminal.sh` | The master run's API calls (broker action `master_orchestrate`, owner socket only); the terminal's route and tunnel user |

## Setup

A builder is registered on the PROCURATOR server with one line on its console, which each installer prints
(PROCURATOR 0.58.6 or newer): `sudo procurator machine add NAME 'ssh-ed25519 …' --builder`. It writes one restricted key
line (the relay in builder mode; no shell, no forwarding) and waits for the builder's first check-in.
`sudo procurator machine list` shows builders; `sudo procurator machine remove NAME --builder` removes one.

The Mac builder still uses `bin/setup-builder.sh`, PROCURATOR Core's: run it from a clone of procurator-core on a computer
that can SSH to your PROCURATOR droplet as root, with `PROCURATOR_HOST=root@<your droplet>` set (or in that clone's
`config/local.env`). On PROCURATOR 0.58.5, `bin/setup-builder.sh --enroll NAME 'KEY'` registers the other builders the same way.

**Mac** (in your procurator-core clone):
```
bash bin/setup-builder.sh
python3 ~/Procurator/builder/worker.py add-repo OWNER/NAME --test "npm test"
```

**Windows PC:**
1. If WSL isn't installed yet, open PowerShell as Administrator and run `wsl --install -d Ubuntu`, restart the PC, then open Ubuntu and create your Linux user.
2. Inside Ubuntu, install Claude Code and/or Codex and sign in. Also run `gh auth login` and set `git config --global user.name` and `user.email`.
3. Inside Ubuntu, run `bash /mnt/c/Users/<you>/Downloads/install-procurator-builder-wsl.sh`. It prints a command.
4. On the PROCURATOR server's console, paste the printed line: `sudo procurator machine add windows 'ssh-ed25519 …' --builder`. It waits for the PC's first check-in.
5. Inside Ubuntu, allow repos: `python3 ~/Procurator/builder/worker.py add-repo OWNER/NAME --test "npm test"`.

**Droplet side** (once): on the PROCURATOR droplet, `sudo bash install-x.sh` from a checkout of this repository (see the README).

**Remove:**
- Windows: inside Ubuntu, `bash install-procurator-builder-wsl.sh --remove`; then on the server's console, `sudo procurator machine remove windows --builder`.
- Workbench box: on the box, `sudo bash install-procurator-builder-server.sh --remove`; then on the server's console, `sudo procurator machine remove workbench --builder`.
- Mac: `bash bin/setup-builder.sh --uninstall`.

## Tests

- `cd integrations/builder && python3 -m unittest -q` runs 10 end-to-end tests using a fake gh, fake agents and a local git remote. They cover:
  - the relay contract;
  - Claude and Codex builds;
  - blocked changes never being pushed;
  - unknown repos never handed out;
  - per-builder isolation;
  - restart recovery;
  - the single-instance lock;
  - cancel;
  - the CLI.
- `cd integrations/web-plugin && node --test builds.test.mjs` runs 8 tests. They cover:
  - validation with one and two builders;
  - review, approval and expiry;
  - the queue file handed to the relay;
  - Telegram notices;
  - forged PR links being ignored;
  - 24-hour expiry;
  - cancel;
  - owner-only commands.

## Limits

- **When builders run:**
  - The Windows builder runs while Windows is signed in; a locked screen is fine. After a Windows Update restart, sign in once.
  - The installer sets "sleep when plugged in" to never.
- **One build at a time per machine.**
- **CLI flags:** the `claude_args` and `codex_args` values in `config.json` match the 2026 CLIs. If a CLI changes, edit them there; no redeploy is needed.
- **Failing tests:** if tests fail, the build still opens a draft PR marked "tests FAILED". Set `push_when_tests_fail: false` to stop that.
