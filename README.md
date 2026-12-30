<p align="center">
  <img src="docs/images/procurator-x-banner.png" alt="PROCURATOR-X: agent-written code, returned as a draft pull request with a verdict" width="900">
</p>

# PROCURATOR-X

**The code-builds add-on for PROCURATOR.**

PROCURATOR-X adds code builds to [PROCURATOR](https://github.com/Primaris-Research-Group/procurator-core): a BUILD.md (written by you or by the
Composer's interview) becomes a verified draft pull request, built on your own Mac or Windows PC by Claude Code or Codex.
You approve each build, follow it live, steer it, and answer its questions; nothing is merged or deployed by it.

It also lets PROCURATOR read your GitHub repositories (read only, private ones too), so that it reviews your code and gives you its advice
before a task is sent (`docs/builds.md`).

**0.3.15 is Preview 1, for testers** (`docs/preview-1.md`). Builds work and have passed their live gate. Master runs are newer: they ran live for the first time on Dec 25, 2026, 0.3.10 fixed what those runs showed, 0.3.11 lets a build take files you send in the chat along as reference files, 0.3.12 gives the workbench a browser of its own for tests, 0.3.14 makes a master run settle the tests it wrote against its own work before it hands over, 0.3.15 makes the review read the whole change however big it is, and their live gates are still open (`docs/master-runs.md`, section 6). A master run uses the workbench box (a server of its
own where Claude Code runs on your Claude plan) and a MASTER.md of end goals that the box keeps building, testing and
tightening until every goal check passes and two rigor passes find nothing, with one approval at the start and one draft
pull request at the end (`docs/master-runs.md`). The lab (X-LAB), parallel builders, multi-repository publishing,
experiments, team schedules and model-designed scenarios ship as code but are **not available in this preview**.
Installing, connecting GitHub and updating to a newer release: `docs/install.md`; standing up a box step by step, with the checks: `docs/tester-guide.md`.
On the web: [how it works](https://procurator.primaris-research.org/x/) and the [user guide](https://procurator.primaris-research.org/x/guide/).

**English and Spanish.** From 0.3.2, `install-x.sh`, the build and master-run messages and the Builds pages use the language
your PROCURATOR server already has. `/language es` or `/language en` in Telegram changes both.

**Next: two agents, shared context (0.4, not released).** PROCURATOR-X becomes a second agent beside your PROCURATOR chat, each
approved master run gets a conversation of its own, and a decision you make in one is known to the others. It is being built in
[open pull requests](https://github.com/Primaris-Research-Group/procurator-x/pulls); none of it is in 0.3.15. The design, and what
each side does: `docs/two-agents.md`.

It is an add-on, not a separate assistant. It needs a PROCURATOR box in its range (`requires` in `integrations/web/addons/x.json`: core `>=0.59.14 <0.60.0`, layer interface 1), and it only adds files:
the builds connector, the Builds tab, the build-action channel, the master-run orchestrator and the builder worker.

## Install

1. Install PROCURATOR and finish its setup page (see its README).
2. On the PROCURATOR droplet, as root, check out this release, then install it:

   ```
   git clone --branch v0.3.15 https://github.com/Primaris-Research-Group/procurator-x.git
   cd procurator-x && sudo bash install-x.sh
   ```

   PROCURATOR first says whether it takes this release; the script then saves what it replaces, copies the add-on's files and
   runs PROCURATOR's installer in place. An assistant that is already running is not restarted by it: restart it once with
   `docker restart -t 60 procurator-openclaw-gateway-1`. The Builds tab appears on the dashboard. `sudo bash install-x.sh --undo`
   goes back; `--remove` takes the add-on off.
3. Set up a builder: the workbench box (a second server; its installer is a release asset, `install-procurator-builder-server.sh`,
   with `SHA256SUMS.txt`), or your Mac or Windows PC. Register it with the one line its installer prints, on the PROCURATOR
   droplet's console: `sudo procurator machine add NAME 'KEY' --builder`. Builders pull approved work over their own
   restricted key; PROCURATOR never runs anything on them. Step by step: `docs/install.md`.

## What is in this repository

```
integrations/web/addons/x.json   the add-on manifest: its extension points and every file it owns
integrations/web/                build_actions.py (owner actions from the dashboard), dashboard_builds.py (Builds tab, master run card,
                                 terminal gate), master_orchestrator.py (the master run's API calls), builds.json
integrations/web-plugin/         builds.mjs: build_prepare, build_status, build_cancel, /buildapprove, /buildnote, /buildlog;
                                 master.mjs: master_prepare, /masterstatus, /masterpause, /masterresume, /masteranswer, ...
integrations/builder/            worker.py (the builder), master.py (master runs, workbench box), the Windows and server installers, tests
x-terminal.sh                    the dashboard terminal's route and tunnel user, run on the PROCURATOR droplet
x-report.sh                      what a tester sends back from either box (versions, health, logs; no keys, tokens or mail)
config/                          BUILD.example.md, MASTER.example.md
fixtures/x-fixture-repo/         the lab repository for the live gates, and its five BUILD packets
docs/builds.md                   how builds work, the BUILD.md format, approvals and limits
docs/master-runs.md              the workbench box, MASTER.md, the loop, its guards and the proof still to run
docs/install.md, docs/tester-guide.md, docs/run-sheet.md   installing, testing step by step, and the sheet to fill in
docs/two-agents.md               the next version (0.4): a second agent, a conversation per master run, shared context
integrations/web/i18n/, integrations/web-plugin/i18n/   the add-on's own words in Spanish
```

## Tests

`tests/` checks `install-x.sh` against a core checkout (`PROCURATOR_CORE_DIR=/path/to/procurator-core python3 -m unittest
discover -s tests`). The add-on's own tests run inside a PROCURATOR checkout with these files copied in:
`PROCURATOR_NO_KEYS=1 python3 -m unittest` in `integrations/web` and `integrations/builder`, and `node --test` in
`integrations/web-plugin`. The master-run tests drive a fake Claude Code; they prove the worker's logic, not Claude Code's behaviour.

## License

Apache-2.0, as PROCURATOR.
