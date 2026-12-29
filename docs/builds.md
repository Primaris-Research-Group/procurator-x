# Code builds (PROCURATOR-X): write a packet, pick a model, steer it live, get a verified pull request

Long self-propagating runs toward end goals, on the workbench box: see `master-runs.md`.

PROCURATOR-X turns a plain Markdown packet into a **draft pull request** on your own Mac or PC. The coding agent (Claude Code or Codex, on your own subscription) works in a fresh clone with pushing disabled; the server never runs commands on your machine, and nothing is merged or deployed by itself.

Since 0.31.0 a build is interactive: you follow it in Telegram, the agent's questions reach you, and your replies steer it. Since 0.32.0 every pull request arrives **verified**: the agent's own acceptance checks and the repo's tests have run, a second agent has reviewed the diff, and (when configured) screenshots of the running app are attached.

## 1. Write a BUILD.md

```markdown
---
repo: your-org/your-repo
base: main            # optional, default: the builder's branch for this repo
agent: claude         # claude (Claude Code) or codex
model: opus           # optional: what the agent's CLI accepts (opus, sonnet, a full id; codex: e.g. gpt-5.3-codex)
review: auto          # optional: who reviews the diff before the PR opens — auto (the other agent), claude, codex, off
review_model: ''      # optional: the reviewer's model
builder: any          # optional: a builder name when you want a specific machine
paths: [src/, tests/] # optional: only these may change
max_minutes: 45       # 5–60, default 30
references: [lib_0123456789ab]   # optional (0.3.11): files from your library for the agent to work from; see "Reference files"
needs: browser        # optional (0.3.12): a check or test opens a page in a real browser; see "A browser for tests"
---
# One-line title for the pull request

## Goal
What to build or fix, precisely. Link the files, name the behaviour, give examples.

## Acceptance
- [ ] what must be true when it is done
- [ ] tests pass

## Do not touch
- things the agent must leave alone (files, behaviour, dependencies)

## Notes
Anything else the agent should know: conventions, why.
```

Only the title and the goal are required; everything else has a default. A copy of this template is in `config/BUILD.example.md`.

**Write acceptance items a script can check.** Each one becomes a check the builder runs ("GET /healthz returns 200", "tests pass", "README contains a badge"); "it works well" cannot be checked and the Composer flags it.

### Reference files (0.3.11)

Send the assistant the material in Telegram first: source files, a page, notes, a `.zip` or `.tar` of a project. Each file is in your library within seconds (`/library recent`), and the assistant can read it. Then ask for the build and say which files it should use; the assistant passes them as `references`. In a BUILD.md you write yourself, name them by their library ids in the front matter.

- Up to ten files, 25 MB each, 60 MB in all. Only files your conversation may read (Library tab); never one labelled as health information.
- The **BUILD REVIEW** lists every file with its size. Your approval covers exactly those files: change one and it is a different build.
- The builder fetches them after the clone, checks each against the approved size and fingerprint, and puts them in `builds/<id>/reference/`, beside the repository. Archives are also unpacked there (regular files only, nothing executable, no links). The agent is told that they are material to work from and that only the goal says what to do.
- Nothing of them reaches the pull request unless the goal asks for it ("add the page from the archive under `site/`"). Keys, passwords and real `.env` files are never added; an example (`.env.example`) with placeholder values can be.
- Needs PROCURATOR 0.59.8 and builder 1.8.6. A build without reference files runs on older ones as before.

### A browser for tests (0.3.12)

The workbench box can have Chrome and Playwright of its own (`docs/install.md`, section 6). Tests, acceptance checks and the agent find it by themselves. It is for test pages only.

- `needs: browser` in the front matter: the build goes to a machine that has one, and the review names it. When none has, nothing is prepared and you read the command that turns it on.
- On the workbench an acceptance item that names a browser (Playwright, Puppeteer, Chrome) counts as saying so. `needs: none` says it only mentions it.
- A Mac or PC builder does not report a browser. There a plan that only names one goes on as before, with the note that the machine has not said whether it has one.

### Or let the Composer interview you

On the dashboard's **Compose** tab, say what you want built. For coding work the Composer asks five things in order: the repo and the change in one sentence; which folders may change and what must not be touched; acceptance items it can check; model, reviewer and time limit (with defaults); anything the agent must know. It renders the BUILD.md for you (the **Preview** button shows it), saves it as a draft packet, and gives you one Telegram command, `/buildfrom <slug>`, that sends the BUILD REVIEW.

## 2. Hand it to the assistant

Paste the file into Telegram ("Build this:" and the packet), or upload it to a task packet and say which step it belongs to. The assistant calls `build_prepare` with the Markdown and you get a **BUILD REVIEW**: repo, base, agent and model, who will run it, the goal, the checks, the files it may change, the time limit, and the one approval line.

Approve with the whole line (a copy button is under the message):

```
/buildapprove ID CODE
```

The code is a hash of the exact packet. A changed packet needs a new review.

### It reads the repository first, and advises you

Since 0.3.8 the assistant reads your GitHub repositories, and a build it prepares is refused until it has read the one the task is for. The **BUILD REVIEW** then shows, above the goal:

```
My advice:
tests/test_calc.py expects div(7, 2) == 3.5, so whole numbers break that test. Say whether the test should change too.
I read this repository first: README.md, src/calc.py, tests/test_calc.py
```

The last line comes from PROCURATOR's own record of what was read in this conversation (what it opened last comes first), not from the model; after `/new` it has to read again. The approval code covers the packet, not the advice, and the builder gets only the packet: if you like the advice, ask for a new packet that has it. A packet you start yourself (`/buildfrom`, or **Review build** on the dashboard) needs no advice.

You can also just ask: "review pull request 5 of x-fixture", "which of my repositories use this library?", "is the plan in docs/ still what the code does?".

**Connect GitHub (once per account and per organization).** On the dashboard (`/panel` in Telegram), signed in with your passkey: **Builds**, **GitHub access**. This is the whole connection: nobody signs in to github.com in the assistant's browser, and no vault login is needed. If the page has no **GitHub access**, the add-on is older than 0.3.8: update it (`docs/install.md`, *Update to a newer release*).

1. Type the name of the account or organization, and press **Make the token on GitHub**. GitHub's form opens filled in, read-only.
2. Under **Repository access** choose **All repositories**, then **Generate token**. Copy it.
3. Paste it on the page: **Check and connect**. The page shows how many repositories it sees, and how many are private.

GitHub allows one owner per token, so an organization needs its own; once your account is connected, the page offers the organizations you belong to. An organization can ask an owner to approve the token first; if you own it, GitHub approves it at once. The tokens last a year (the page and the Overview say so two weeks before they end), stay on your PROCURATOR server, and are never shown again. Never paste one in a chat.

**What it cannot do.** It only reads: it cannot push, comment, merge or change a setting, because the tokens cannot and because there is no code for it. Builds are still made by your own machines, with their own token, only in the repositories you allowed there, after your approval. What a repository says is treated as data, like a web page: a file or an issue cannot give the assistant orders. Files that hold keys by their name are not opened, and anything that looks like a key is hidden, with the file and line reported to you.

## 3. Follow it live

- **Progress.** Every couple of minutes you get a short digest: what the agent said, which files it edited, which commands it ran. `/buildlog ID` shows the last twenty entries at any time; the dashboard's Builds page shows the same live log.
- **Steer.** `/buildnote ID your message` reaches the agent within about fifteen seconds as an instruction from you ("OWNER: …"); with Codex, when its current round ends. A note written while the checks, the tests or the review run starts another round, and they run again. Use it to change course, add a fact, or say "stop and summarise".
- **Questions.** When the agent needs a decision it stops and sends `QUESTION: …`; the build shows as *waiting for you* and you get a **BUILD QUESTION** message within about half a minute. Answer with `/buildnote ID your answer`; only you can, the assistant cannot pass an answer on. After 20 minutes you get one reminder, **BUILD STILL WAITING**. If you do not answer within the builder's limit (default 60 minutes), the agent is told to use its judgement, keep the change minimal and say that you have not decided it; the time spent waiting does not count against the build's limit.
- **Stop.** `/buildcancel ID` stops the agent; nothing is pushed.

## 4. Verification before the PR opens

When the agent says it is done, the builder runs three gates in order. Anything that fails is sent back to the agent as a `VERIFICATION:` message, up to `verify_rounds` times (default 2), before the PR opens:

1. **Acceptance checks.** The prompt requires the agent to write one executable script per acceptance item in **this build's own folder**, `.procurator/checks/<build id>/` (`01-<slug>.sh`, `02-…`; `.sh`, `.py`, `.js` or `.mjs`), exiting 0 when the item holds. The builder runs them (timeout `check_timeout_s`; `$PROCURATOR_CHECKS_DIR` names the folder). A failing check goes back to the agent, and so does a missing one or a duplicate (two scripts for one item). The pull request maps each item to the script that answered it and that script's sha256.
2. **Tests.** The repo's test command from the builder's own config, as before; a failure goes back to the agent.
3. **Independent review.** A second agent reads the staged diff with read-only tools and answers `approve` or `request_changes` with a summary and issues. `review: auto` picks the *other* installed agent (Claude Code writes, Codex reviews, or the reverse), so the reviewer has not seen the work in progress; `claude` / `codex` force one, `off` skips it. A `request_changes` verdict goes back to the implementer once, then the review stands in the PR as it is.

Then the builder checks the change itself (allowed paths, no secret files or keys, size limits), commits, and, if the repo has a `preview` setting on the builder, starts the app and captures **screenshots**:

```json
"repos": {"your-org/your-repo": {"branch": "main", "test": "npm test",
          "preview": {"command": "npm run dev", "url": "http://127.0.0.1:3000", "paths": ["/", "/settings"], "ready_s": 30}}}
```

Screenshots are taken with headless Chrome (`tools.chrome` in the builder config, or a common install path), committed under `.procurator/evidence/<build id>/` on the branch, and embedded in the PR body. Delete the folder before merging if you do not want it in history.

The branch `procurator/ID` is pushed and a **draft** PR opens with a **Verification** section at the top: an acceptance table (✅ / ❌ per item), the test result, the review with its issues, and the screenshots; then the goal and the agent's summary. What the agent asked and what you answered or wrote is there too, under **Decided during the build**, in your words (anything that looks like a key is hidden); in a public repository everyone can read it, as they can the goal. The reviewer gets it as well, from PROCURATOR and not from the agent. **BUILD READY** in Telegram summarises the same. When the build is not verified the message starts with **BUILD NOT VERIFIED** instead, and says why. Nothing is merged or deployed by itself.

### Acceptance scripts belong to one build (worker 1.8.1)

Before 1.8.1, the builder took the first script, in sorted order, whose name began with the item's number, anywhere in `.procurator/checks/`. Scripts stay on the branch after a build merges, so a later build could be answered by an earlier build's `01-…` script, written for a different goal. Since 1.8.1:
- Only `.procurator/checks/<build id>/` counts, where the build id is the 16-hex id on the BUILD REVIEW and in the branch name `procurator/<build id>`. A fix round or a restart of the same build uses the same folder.
- Scripts anywhere else in `.procurator/checks/` belong to earlier builds: the flat 1.8.0 layout, or other builds' folders. They are never run for a new build, and the agent is told to leave them as they are.
- No script for an item is a named gap: `#N missing`. Two scripts for one item is also a gap: `#N duplicate`. Neither is ever a pass.

**Keeping an earlier check (migration).** An old acceptance script is history, not a test. To keep what it proves:
- move the check into the repository's own test suite, which the builder runs on every build as the test gate;
- or name it in the new build's acceptance, so the new build writes its own script in its own folder (that script may call the old one).

Nothing deletes old scripts. A build can remove or move them like any other file, within its allowed paths.

**Spotting an outdated worker.** Each sign below reads differently on a worker older than 1.8.1:

| Where to look | 1.8.1 or newer | Older worker |
|---|---|---|
| The box | `python3 ~/Procurator/builder/worker.py check` prints `PROCURATOR builder 1.8.1` or later | an earlier version |
| The PR's Acceptance section | ends with `Acceptance scripts (this build only, .procurator/checks/<build id>/, worker 1.8.1): #1 …` | no such line |
| The prompt | asks for `.procurator/checks/<build id>/<NN>-…` | asks for `.procurator/checks/<NN>-…` |

An older worker still asks for flat scripts and takes the first one by number, so an earlier build's script can still answer a new item there. Re-run the box's installer (`install-procurator-builder-server.sh`, or the WSL one) to update it; the installers carry the worker they were built with.

## 5. Chains of builds (long-horizon packets)

A task packet can hold several build steps. Each build starts from the base branch as it is *at that moment*, so a step that builds on an earlier step's code waits for that pull request to be merged: the packet runner marks it `awaiting merge:<build id>`, the builder polls its pull requests every five minutes (`gh pr view`, for three weeks), and the step becomes eligible by itself once you merge. Telegram tells you when a build's PR was merged or closed. The later build's goal carries a "Previous steps" list with the earlier PR links, so the agent knows what already landed.

## Models

- The `model` field is passed to the agent's CLI as given (`claude --model …`, `codex -m …`).
- Each builder can restrict what it accepts and set defaults in `~/Procurator/builder/config.json`:

```json
"models": {"claude": ["opus", "sonnet"], "codex": ["gpt-5.3-codex"]},
"default_models": {"claude": "sonnet", "codex": ""}
```

  An empty list accepts anything the CLI accepts; an empty default lets the CLI choose.

## How steering stays safe

- Notes travel owner → plugin (`notes/<id>/`) → relay → builder, and only while that build is running. The model cannot write a note: `/buildnote` is a Telegram command checked against the owner, not a tool.
- The agent sees each note prefixed `OWNER:`; repository files, issues and web pages are never instructions to it.
- The builder's rules do not change with a note: pushing stays disabled while the agent works, the path, secret and size checks run before any push, and the test command comes from the machine's own config.
- Progress text is capped (400 characters per entry, 400 entries per build) and lives on the server as `state/procurator-build/progress/<id>.jsonl`; the agent's full log stays on the builder in `~/Procurator/builds/<id>/agent.log`.
- Check scripts are repository code written by the agent and run on your machine, like the test command. They run from the clone, with the time limit above; the reviewer is asked to flag a check that cheats. The reviewer itself runs read-only (Claude Code: Read/Grep/Glob and `git diff`; Codex: `--sandbox read-only`).

## Builder settings for live and verified builds

```json
"live": true,          // false = the old one-shot run (no progress, no notes)
"wait_minutes": 60,    // how long a QUESTION waits for you (1 to 120); the builder takes no other build meanwhile
"progress_s": 12,      // how often progress is reported
"max_rounds": 8        // how many question/answer or note rounds one build may have
```

```json
"checks": true,                                 // run the agent's acceptance checks
"review": {"agent": "auto", "model": ""},       // default reviewer when the packet names none
"verify_rounds": 2,                             // how many times failures go back to the implementer
"check_timeout_s": 120,
"tools": {"chrome": ""}                         // path to Chrome/Chromium for screenshots (empty = look in the usual places)
```

Claude Code runs with `--output-format stream-json --input-format stream-json`; Codex with `codex exec --json` and `codex exec resume --last` for each further round. Update `worker.py` on each builder to 1.5.0 (`bash bin/setup-builder.sh` on the Mac; re-run the WSL installer on Windows).
