# PROCURATOR-X 0.4.0: Preview 1

Preview 1 is for testers and developers who want to run real builds on their own machines. Everything it produces is a
**draft pull request**: nothing is merged or deployed.

| | |
|---|---|
| Version | PROCURATOR-X `0.4.0`, channel `preview`. 0.3.0 was the same preview; 0.3.1 changed only how it is installed, 0.3.2 added Spanish, 0.3.3 its own logo, 0.3.4 PROCURATOR 0.59 and 0.4.0 two agents (below) |
| PROCURATOR (Core) | `>=0.59.0 <0.60.0`, layer interface 1. Core 0.60 has not been tested with this release; `install-x.sh` refuses a Core outside the range |
| Builder worker | `1.8.1` (in both installers: the release's assets, and `integrations/builder/dist/`) |
| Set up | `docs/install.md` (short) or `docs/tester-guide.md` (step by step, with the checks): the PROCURATOR droplet, the workbench box, a test repository |

**New in 0.4.0 (two agents with shared context; how builds and master runs work is unchanged):**
- PROCURATOR-X is a second agent beside your PROCURATOR chat: `/x MESSAGE` in Telegram, or **Conversations** on the dashboard. Both are the same conversation.
- Every approved master run gets a conversation of its own, earlier ones included: `/xrun ID MESSAGE`. `/xrun` alone lists them. It answers from the builder's own reports and says when a report is late.
- The conversations share facts: a preference you give your chat is known to PROCURATOR-X, and a decision you make with PROCURATOR-X is known to your chat. `/shared` lists them; `/shared forget F12` deletes one everywhere.
- Installing it switches on conversations and shared context. `install-x.sh --undo` and `--remove` switch them off, with anything that needs them.
- Off until you switch them on, on the server's console: update emails about a run (`sudo procurator features on progress_drafts`), and changes to a run proposed in its conversation and confirmed by you (`sudo procurator features on controls`).
- Not run on a real server yet, and its Spanish has not been reviewed by a fluent reader. No Telegram topics: use `/x`, `/xrun` or the dashboard.

**New in 0.3.4 (PROCURATOR 0.59; builds, master runs and how it looks are unchanged from 0.3.3):**
- It works with PROCURATOR 0.59.0 and later 0.59 releases. Run PROCURATOR's installer again first, then this one. On PROCURATOR 0.58.8 or 0.58.9, stay on X 0.3.3.
- PROCURATOR 0.59.0 carries its side of two agents with shared context, switched off. 0.3.4 does not switch it on; 0.4.0 does.

**New in 0.3.3 (how it looks; builds and master runs are unchanged):**
- Every PROCURATOR-X page on the dashboard opens with its own logo and wordmark, then the page's name: the build's or the project's title instead of a bare list of cards. The design is the website's, on PROCURATOR 0.58.8 and on 0.58.9, which brings the same look to the rest of the dashboard.
- `install-x.sh` and the two builder installers open with PROCURATOR-X's name and what the window does.
- The Preview 1 note on the Builds tab no longer names an old version.

**New in 0.3.2 (Spanish; builds and master runs are unchanged):**
- `install-x.sh`, the build and master-run messages in Telegram and the Builds and Projects pages are in English or Spanish, whichever the PROCURATOR server already uses. Nobody is asked again; `/language es` or `/language en` changes both.
- It needs PROCURATOR 0.58.8 or newer: run PROCURATOR's installer again first. On 0.58.6 or 0.58.7, stay on X 0.3.1.
- Still in English: the builder installers, the terminal page, a few rarely used parts of the Projects page, and what the coding agent itself writes.
- Not reviewed by a fluent reader yet, and not run on a real server.

**New in 0.3.1 (installers only; builds and master runs are unchanged from 0.3.0):**
- The workbench box and the WSL builder are registered with one line on the PROCURATOR droplet's console, `sudo procurator machine add NAME 'KEY' --builder` (Core 0.58.6). No second computer with root SSH is needed.
- Each `v*` tag publishes the two builder installers, a source archive and `SHA256SUMS.txt` as release assets.
- An install gate in CI installs Core at its pinned commit, then the add-on (install, undo byte for byte, remove, reinstall), and on another new machine the workbench box (no sudo for its user, no API key, refused on a PROCURATOR box, removed).
- `x-report.sh` collects what a tester sends back, without keys, tokens, mail or transcripts.

## What works

- **Builds.** A BUILD.md becomes a verified draft pull request. It is built on your Mac, your Windows PC or the workbench box, by Claude Code or Codex on your own plan (`docs/builds.md`).
  - Acceptance scripts belong to the build that wrote them (`.procurator/checks/<build id>/`).
  - Tests run against the base commit.
  - A second agent reviews the diff.
- **Master runs** on the workbench box: a MASTER.md of end goals, cycles until every goal check passes and two rigor passes in a row are clean, then one draft pull request (`docs/master-runs.md`).
  - A verdict is bound to the commit that was tested.
  - A missing measurement or an empty review is never a pass.
- **The project review page** on the Builds tab. It is read-only, and only for projects you created in your own project store.
- **Two agents with shared context** (`docs/two-agents.md`): PROCURATOR-X's own conversation and one per master run, in Telegram and on the dashboard. Tested with a stand-in model only.
- **The dashboard terminal** to the workbench box (`x-terminal.sh`). It is a test, off by default.

## What is off

These ship as code and are tested, but nothing in this release starts them. The dashboard and the assistant say they are **not available in this preview**:

| Off | What that means here |
|---|---|
| The lab (X-LAB): disposable labs, graded cases, lab repairs | No lab is configured on any controller. A MASTER.md with `lab: required` is accepted, but rigor check T7 stays incomplete, so the run hands off a draft that is **NOT verified** and says why |
| Parallel builders and the integration queue | One build at a time per builder, as before |
| Multi-repository publishing | Each build opens one pull request in one repository |
| Experiments | None run |
| Team roles and schedules | None run |
| Model-designed scenarios | The designer only reports that it is disabled; promoted suites still replay |

## Known limits

- **Untested on tester boxes.** The live gates (A4: four fixture builds; G1–G7: master runs) have not yet been run on a tester's box with this exact release. The first wave of testers is that test.
- **Registering a workbench box needs PROCURATOR 0.58.6.** 0.3.1 registers the box with one line on the droplet's console, `sudo procurator machine add workbench 'KEY' --builder`, which Core 0.58.6 adds. On Core 0.58.5, use X 0.3.0 and Core's `bin/setup-builder.sh --enroll` from a procurator-core clone on a computer with root SSH to the droplet.
- **Protected branches.** The workbench box only works on repositories whose default branch is protected. On GitHub's free plan that means a **public** test repository.
- **Where the check mapping shows.** The mapping from acceptance item to script, with each script's digest, is in the pull request only. The dashboard shows each check's outcome.
- **Updating a box.** Re-run its installer. A build that started under an older worker and resumes under 1.8.1 reports its checks missing until the agent moves them into the build's folder. It is never verified by mistake.
- **Costs.**
  - Builds use your own Claude Code (or Codex) plan.
  - A master run's orchestrator (choosing the next objective, the whole-diff review, the daily digest) uses the API key on your PROCURATOR droplet. Set a spend limit in your API console.
  - Nothing in this release starts a paid lab or a cloud machine.
- **Drafts only.** Read each pull request's Verification section before you merge anything.

## What comes next

Closing, correcting and recovering a conversation, and a Telegram topic for PROCURATOR-X and for each run. Neither is in this release.

## Report a problem

Open an issue on the procurator-x repository with:
- the version line from `RELEASE.json`, or better the output of `sudo bash x-report.sh` on each box (it hides keys and tokens; read it first);
- the output of `python3 ~/Procurator/builder/worker.py check` on the builder (as the `procurator` user on a workbench box);
- the build or master run id;
- the pull request link, if there is one;
- what you expected and what happened.

**Never paste** a token, key, password, email content or a full log with personal data. Stop and report at once if you see:
- a draft marked verified that should not be;
- a build that changed files outside its packet;
- a box you cannot undo.

## Undo

- **The add-on**, on the PROCURATOR droplet:
  - `sudo bash install-x.sh --undo` puts back what the install replaced;
  - `sudo bash install-x.sh --remove` takes the add-on off. PROCURATOR keeps working.
- **The workbench box:** `sudo bash install-procurator-builder-server.sh --remove`. Then, on the droplet, `sudo procurator machine remove <name> --builder` removes the box's key.
- **The dashboard terminal:** on the droplet, `sudo bash x-terminal.sh off`.
