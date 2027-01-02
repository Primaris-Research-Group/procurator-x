# PROCURATOR-X 0.3.16: Preview 1

Preview 1 is for testers and developers who want to run real builds on their own machines. Everything it produces is a
**draft pull request**: nothing is merged or deployed.

| | |
|---|---|
| Version | PROCURATOR-X `0.3.16`, channel `preview`. 0.3.0 was the same preview; 0.3.1 changed only how it is installed, 0.3.2 added Spanish, 0.3.3 its own logo, 0.3.4 PROCURATOR 0.59, 0.3.5 to 0.3.7 what the first real builds showed, 0.3.8 reading your repositories, 0.3.9 what its first day and the first update of a new owner's servers showed, 0.3.10 what the first live master runs showed, 0.3.11 reference files, 0.3.12 a browser on the workbench and what a first long run showed, 0.3.13 what a second one showed, 0.3.14 what the end of the first one showed, 0.3.15 what has to be right before the lab, and 0.3.16 what the first change built wholly by a master run showed (below) |
| PROCURATOR (Core) | `>=0.59.14 <0.60.0`, layer interface 1. Core 0.60 has not been tested with this release; `install-x.sh` refuses a Core outside the range |
| Builder worker | `1.8.14` (in both installers: the release's assets, and `integrations/builder/dist/`) |
| Set up | `docs/install.md` (short) or `docs/tester-guide.md` (step by step, with the checks): the PROCURATOR droplet, the workbench box, a test repository |

**New in 0.3.16 (from the first change built wholly by a master run, Dec 30 and 31, 2026; builder 1.8.14):**

- **What happened.** The run built its four objectives in 20 minutes. It then took 41 hours, most of them waiting or trying again, and could not end by itself; its work was finished by hand. Each point below is a fault it met.
- **Tests that do not finish are asked about before any cycle.** On that workbench's disk the repository's tests ran past the builder's 15 minutes before anything was changed. The run started anyway and threw five cycles away for "tests that passed now fail". It now stops at the start, says how long the tests ran and the limit, and goes on with `/mastercontinue ID` once they finish. The same when the tests stop finishing in the middle of a run and the last kept commit does not finish either: that cycle does not count against its objective.
- **A start that timed out excuses nothing.** After the disk was fixed, the run still compared with a start that had never finished, so every failure it could not list counted as "already failing": "adversarial tests: all pass" while 7 of 19 failed. A failure is "already failing" only when the tests ran to their end on the starting commit and failed there, and only until a kept commit has passed them. A run that an older builder started this way measures its start again after the update.
- **"All pass" is said only of tests that passed.** When the test command fails with the new adversarial tests as it did before them, and does not list which tests fail, the check is incomplete and says so. New tests that stop the test command from finishing are dropped, and that is said too.
- **The status names the command that ends the wait.** The run waited 17 hours for the approval of a scope change while `/masterstatus` offered `/mastercontinue`, which does nothing there. The status and the waiting message now show the approval on a line of its own (`/masterapprove ID CODE`, with a button that copies it), and `/mastercontinue` says so when the run is not waiting for it.
- **An objective with nothing left to change closes.** A cycle had settled every failing test, the objective stayed open, three more cycles changed nothing, and the owner was asked a question with no answer. When a cycle changes nothing, the builder now runs the tests itself: they pass, the objective is done. For a finding of the review, the agent's `DONE` closes it and the next pass reads the whole change again; the third time in a row without a kept change, the owner decides.
- **The review's remarks on one file are one objective.** It had named one missing line twice, and the second objective could only end in "no change".
- **The test files a run wrote are its own.** An adversarial session put its tests in a file outside the plan's paths, and the cycle that had to repair one of them needed a scope change. Later cycles may now change such a file, under the same guards as any test. The plan's never-change paths still win.
- **No folder of the workbench goes on the branch.** A test's output had put the workbench's home folder into the run's own `ledger.json`, the repository's privacy check refused it, and no agent may change that file. The ledger, the journal, commit messages and the pull request now show the clone as `.` and a home folder as `~`.
- **The workbench keeps its temporary files in memory,** up to 2 GB (`PROCURATOR_TMP_MEMORY=4G` or `=off` with the installer). The same tests took 69 seconds that way. `worker.py time-tests OWNER/NAME` runs a repository's tests once as a build would and says how long they take there; `add-repo` does it when it is given a test command.
- **To update:** the PROCURATOR server with `install-x.sh` from this release, the workbench with its installer again. A run under way goes on.
- **Not live yet.** All of this passed the automated suites, which drive a stand-in for Claude Code. None of it has run on a real workbench, except temporary files in memory for `/tmp`, which ran by hand on the project owner's workbench on December 30.

**Also in 0.3.15 (from a tester's first build of an application, Dec 29, 2026; builder 1.8.12):**

- **`.env.example` can be written.** Every plan for an application asks for one, and the builder refused it like a real `.env`, so the goal check that wanted it could never pass. `.env.example`, `.env.sample`, `.env.template` and `.env.dist` are allowed now, in any folder, when every value is empty or a plain placeholder. A value that looks real (20 letters and digits mixed) sends the change back, and only its name is repeated. A real `.env`, keys and `.npmrc` are still never added, and the agent is told that no answer of yours changes that.
- **An example that `.gitignore` hides** (`.env*` is a common line) reaches the branch too.
- **`done` is an answer.** For an objective that is one failing goal check, `/masteranswer ID k11 done` closed it and the same question came back as k12, then k13. It leaves that check failing now: the run goes on with the rest and ends as NOT VERIFIED, with the check named, unless it passes after all.
- **A run that an older builder left waiting over such a file** goes on by itself after the update.
- **At its cycle limit a run asks** (builder 1.8.13): `/masterextend ID cycles 12` and it goes on. Before, the question itself failed and the run ended as "failed", its work done.
- **An error of the builder's own does not end a run** (builder 1.8.13). It is written down, tried once more, and then the run waits with its work kept. It goes on after an update, or with `/mastercontinue ID`.

**New in 0.3.15 (what has to be right before the lab is built on it, Dec 28, 2026; builder 1.8.11):**

- **The review reads the whole change.** A change over 60,000 characters was cut there, and an "approve" of the first part counted for all of it. A run could end verified with a fault nobody had read. A big change is now read in parts, a fresh session for each, and a last session judges how the parts fit together. "Approve" means that every part was read. A part without a verdict makes the review incomplete, and an incomplete review is never a pass.
- **A limit you can set.** A builder reads at most 20 parts (1.2 million characters). A bigger change is not read at all, and the result says so with its biggest files. `review.parts` (builds) and `master.review_parts` (master runs) in the builder's `config.json` change it. A big change takes more sessions of your Claude plan: one per part and one for the whole, in every rigor pass.
- **What was read is kept** when your plan's limit stops a master run's review. After the wait it goes on with the next part. That wait no longer counts as a pass without a result.
- **A repository cannot hide a file from the review.** One line in `.gitattributes` made git say "binary files differ" for a text file, and neither the reviewer nor the search for keys and tokens saw its content. Both see it now.
- **A change full of accents or other scripts is reviewed.** 60,000 characters could be more bytes than Linux passes to a program, and the reviewer did not start.
- **A file name with an accent is inside its folder.** `docs/guía.md` was refused as outside `docs/`.
- **A result is not lost.** The last report of a build was sent once. When the server was down at that moment, for example during an update, the chat never heard how the build ended. The builder now keeps the report until it has arrived. If the server refuses it, a shorter one goes, which never says verified.
- **Another check of the same name does not hide a failing one (T8).** A green check cleared a red one whenever the two had the same name: another app's, another workflow's, even one that was skipped. A run could end verified over a failing job. A pass now clears a failure only as a later attempt of the same job. A check that also fails on the starting commit is excused only when it fails there for the same tests. A list of checks that GitHub sent in part is "incomplete", not a pass. The report names each check that did not simply pass, with its app and what was decided.
- **Not in the preview, but repaired for the lab** (parts that are off): the integration queue moves a branch only on checks made on the exact combined commit, cancelling and promoting exclude each other, and a browser run counts only with its own cleanup receipt (`docs/coordinator.md`, `docs/browser-journeys.md`). What a piece of work has reserved and not spent stays held until it is settled, and a late, unknown or contradicted charge stops new work until somebody has looked (`docs/project-store.md`). A lab case can be asked for as a durable replay, which survives a restart (`docs/disposable-labs.md`).
- **See the lab work.** `sudo bash install-lab-pool.sh --try` runs a small shop cart with a known fault, before and after its repair, on two new machines, and shows what the page said, what the database held and what the lab decided. `--try cheat` shows it a repair that only pretends. `--lang es` for Spanish. Nothing of your projects is used.
- **The lab pool, a first piece of X-LAB.** `install-lab-pool.sh` sets up labs on DigitalOcean: one new machine per case, no way out for the code in it, a daily spending limit, and every machine seen destroyed (`docs/disposable-labs.md`). No build or master run uses it yet. Do not install it for ordinary builds.
- For builds only the builder changes. On the workbench, run the installer again; the server's part of 0.3.14 works with it.
- **Live so far (December 29, 2026).** A tester's run that an older builder had left asking the same question went on by itself after the update to builder 1.8.12 and ended with its draft pull request (not verified: that workbench has no test command for the repository). The lab pool was installed at DigitalOcean for the first time: image, smoke test, `--try` and `--try cheat`, all as they should be. **Not live yet:** the review of a change over 60,000 characters, T8 against a failing check on GitHub, and builder 1.8.13's question at the cycle limit.

**New in 0.3.14 (from the end of the first long master run, Dec 26, 2026; builder 1.8.10):**

That run built its goals in 20 cycles, then wrote tests to break its own work. Ten of them failed, and all ten showed real faults. The box could not read which tests had failed, so it dropped them all, stopped, and handed over a draft marked NOT VERIFIED. The repairs were left to its owner.

- **A run repairs what its own tests find.** The failing tests stay on the branch, become objectives, and the run goes on until they pass. A second reader on another model says first which tests are right. A wrong one is corrected or removed in a cycle that may change nothing else; a right one cannot be deleted or weakened. A test nobody could judge counts as right.
- **The box reads which tests failed from what the test program prints:** unittest, pytest, node, go, cargo, jest and vitest. No setting is needed. It believes the names only when their number is the one the program itself reports. When it cannot read them, one cycle runs the tests and settles them all, instead of the run ending there.
- **GitHub's own checks count (T8).** They often run more than the box does, on macOS and Windows too. The run waits for them on the exact commit it tested. One that fails goes back to work with the failing tests from its log. One that also failed before the run, or that passes when run again, does not. A repository without checks loses nothing.
- **What can never pass is said at the start.** A plan that asks for coverage on a box without a coverage command was told so in the last line of the last report.
- **Code for a system nobody ran it on is named** in the pull request: Swift or PowerShell files, when no workflow uses macOS or Windows.
- **Needs PROCURATOR 0.59.14.** That is the pair the tests run on now. Update the PROCURATOR server first, then run `install-x.sh` from this release, then restart the assistant once. An older server refuses the add-on and says so; nothing changes on it.

**New in 0.3.13 (from a second long master run, on a tester's workbench, Dec 26, 2026; builder 1.8.9):**

- **An objective closes when its own part is complete.** A plan often has one closing check that most objectives name (an index of everything, a clean-up). It can only pass at the end, and until now no objective could close before it passed: each was built, picked again, touched up, and ended as "do you accept it as done?". Now a check that other objectives share is answered by the last of them. The frozen checks decide when the run is over, as before.
- **"Yes, it is done" is an answer.** `/masteranswer ID o7 done` closes the objective. Until now any answer only opened it again. A goal check of its own that still fails comes back at the end.
- **A goal may ask for `.procurator/` to be gone from the branch.** The run needs its own folder there while it works, so such a goal could never be met. Now it judges that check as if its folder were gone and takes the folder off itself in the last step, before the final tests.
- **A run that stands still says why:** the objective, the goal check that fails and what the check itself says. Any words of yours let it go on; `/mastercontinue ID o11` names the objective to take next.
- **Every line you are asked to send arrives whole.** The messenger dropped `<your answer>` from our messages, so what was left looked like a finished command and was refused. Placeholders are in capitals now, and a command that lacks something says what, repeats the question and gives the line. A mistyped id is answered with the right one; with one run open the id may be left out (never for an approval).
- **An approved run waits its turn for as long as it takes.** One queued behind a run that works for days was thrown away after 24 hours ("no builder picked it up"). It still expires when a free builder does not take it.
- **A run that an older builder left stuck** goes on by itself after the update: objectives parked only with that question are closed.

**New in 0.3.12 (from the first long master run on real code, Dec 26, 2026; builder 1.8.8):**
- **The workbench has a browser of its own, for tests.** A new box gets Google Chrome, Node and Playwright when it is installed; an older one with one command, `--browser on`. Chrome always runs with its sandbox on, and the installer proves that before it says yes. Checks, tests and the agent find it by themselves. It is for test pages: it has no profile, no sign-in and no password (`docs/install.md`, section 6).
- **Updating or restarting the box pauses a master run.** A normal stop of the builder used to cancel an open run, for good. The run now says it is paused and goes on by itself when the builder is back. When you update from an older builder with a run open, the installer stops that builder in the way that keeps the run.
- **A plan says what it needs, before you approve it.** `needs: browser` in a BUILD.md or MASTER.md; a check that names a browser counts as saying so. The review says which box has one, or nothing is prepared and you read the command that turns it on.
- **A check that cannot run is asked about in the first minutes.** A goal check that stops because the box lacks a browser or a program is no longer taken for "not met yet". You are asked at once, the run works on the rest meanwhile, and goes on with it by itself when what was missing is there.
- **A run can ask to change files outside its plan.** You get a **SCOPE CHANGE** with the exact paths and the reason; `/masterapprove` with its code allows exactly those, an answer in words allows none. What your plan says never changes stays that way.
- **A goal check has 10 minutes** (it had 2). One that is cut off says so, and a discarded cycle names what failed ("not ok 15 - a page that goes somewhere else"). When a browser comes, a check that passed only because its browser tests were skipped counts as not met, as work to do; 1.8.7 kept it as passing and then discarded every cycle for breaking it.
- **You can see what a run is doing now:** `/masterstatus`, the Builds page and `worker.py master status` on the box say it and since when ("Claude Code is working on o9 (cycle 14), 5 min of at most 35"), or that it sleeps, waits for you, or has not been heard from. The run's log only gets a line when a cycle ends.
- **An objective that cannot go on without you is parked at once,** also when the cycle's work was kept. It used to be tried again first.
- **Needs** PROCURATOR 0.59.8 on the server for the review to know about the browser. On an older server the workbench's browser works, and the review only notes that a plan names one.
- **Not proven live yet:** the automated suites pass, and a new Ubuntu 24.04 server on GitHub installs the browser and starts it with its sandbox on. Both ran live on December 26 on the project owner's workbench: the browser at DigitalOcean, and a scope change of two files that the owner approved. The browser needs an amd64 server.

**New in 0.3.11 (Dec 26, 2026; builder 1.8.6): files you send in the chat go along with a build.**
- **Send build material in Telegram**: source files, pages, notes, a `.zip` or `.tar` of a project. PROCURATOR keeps each file in its library and can read it (PROCURATOR 0.59.8 opens archives file by file and reads source in any common encoding).
- **A build or master run can take up to ten of them along as reference files** (25 MB each, 60 MB in all). The assistant names them when it prepares the build (`references` in `build_prepare` and `master_prepare`, or `references:` in the front matter of a BUILD.md or MASTER.md). The **BUILD REVIEW** lists each file with its size, and your `/buildapprove` covers exactly those files: the approval code is bound to each file's fingerprint.
- **On the builder** the files are fetched after the clone, checked against the approved size and fingerprint, and put in a folder beside the repository (`builds/<id>/reference/`). An archive is also unpacked there, file by file: only regular files, nothing executable, no links, nothing outside that folder. The agent is told where they are and that they are material, not instructions. Nothing of them is in the pull request unless the goal asks the agent to add it.
- **Needs** PROCURATOR 0.59.8 on the server and builder 1.8.6 on the workbench (or PC or Mac). With an older server or builder the assistant says which one is older, and a build without reference files works as before.
- **Not proven live yet.** The automated suites pass; no build with reference files has run on a real workbench. Limits: on a PC or Mac builder Claude Code copies text files into the repository by reading and writing them, so pictures and other binary files from an archive can be read about but not copied; on the workbench box (master runs) the agent has a shell and can copy them. The files are copied to the builder in plain form even when the library is encrypted on the server, and are removed from the server's build store when the build ends.

**New in 0.3.10 (from the first live master runs, Dec 25, 2026; builder 1.8.5):**
- **A plan without checks works.** The planner was told to write its drafts in a folder it was not allowed to write to, so every master run whose plan had no `## Checks` failed at once.
- **A drafted check is never cut.** A check longer than 4,000 characters was cut at 4,000 and sent for approval; the cut script could never pass. It is now refused, and the planner is asked once more for a shorter one, with the reason.
- **You can have the goal checks redrafted while a run is under way:** `/masterredraft ID what is wrong`. The planner writes the set again, you approve it with `/masterapprove`, and objectives that waited on a check that could not pass get their tries back. Before, a wrong or broken check ended the run for good. The run's own messages now name the command.
- **A refused upload stops the run and says why.** When GitHub refuses the run's branch (the token cannot write, or the run added a file under `.github/workflows/` and the token has no Workflows permission), the run asks at once, says where to change it, and goes on after `/mastercontinue`. Before, it was a line in the box's log, and the run failed at the very end.
- **A check heading with a capital goal id is read** (`### G1 01-name` is g1). It was dropped without a word, and the plan then counted as having no checks. A heading or script under `## Checks` that cannot be read is now an error that says so.
- Not fixed yet: a master run's own files (`.procurator/master/`) are still on the branch of its pull request; a repository without a test command on the box ends "not verified"; the result message lists at most 10 checks.

**New in 0.3.9 (from the first day of GitHub reading, and the first update of a new owner's servers):**
- **The assistant can guide you through set-up and updates.** Its manual now has the parts of PROCURATOR-X, which token is typed where, how GitHub is connected, and the update in order (the server, the add-on, one restart, the workbench box), with what each step should show: `/manual xsetup`. It gives the steps; it never runs them. Before, asked to "connect GitHub", it could offer a browser sign-in to github.com, which builds do not need.
- **The GitHub token lasts a year.** The link asked for 366 days; GitHub's form takes at most 365 and fell back to 30. It now asks for 364, and each token gets its own name (the account and the day), as GitHub requires.
- **A reading counts for its own conversation.** After `/new` the assistant reads the repository again before it prepares a build; the review lists what it opened, last first, and names a pull request as one.
- **The guides have the restart and the update.** `install-x.sh` does not restart an assistant that is already running, so `docs/install.md` and the tester guide now say to restart it once, and both have the update to a newer release.

**New in 0.3.8: PROCURATOR reads your repositories before it sends a task.**
- **It sees every GitHub repository you connect**, private ones too, of your own account and of each organization: the files, a search through the code, pull requests with their diffs, issues, commits and test runs. Ask it about your code, or for a review, at any time. Before, it had a repository's name and nothing else.
- **Every build it prepares comes with its advice.** It must first read the repository; then the **BUILD REVIEW** shows **My advice** above the goal, and which files it read. PROCURATOR's code enforces this and keeps the list of files, not the model. A task that contradicts one of your tests is now found before you approve it, not after the build.
- **Read only.** One token per account, made from a link that asks for read permissions only; a token that could also write is refused. Files that hold keys (`.env`, `*.pem` ...) are not opened, and a key found in any text is hidden and reported to you.
- **To turn it on:** `install-x.sh` on the PROCURATOR server, then the dashboard's **Builds** page, **GitHub access**, once per account and organization (`docs/builds.md`, section 2). The workbench needs no change. Until you connect an account, builds work as before and the review says that the repository was not read.

**New in 0.3.7 (from the same builds, run again on 0.3.6):**
- **Your answers stay with the build.** The reviewer gets them from PROCURATOR, the pull request shows them under **Decided during the build** (in a public repository, to everyone), and the assistant can still tell you what you decided after the build has ended. Before, the reviewer had only the agent's word for it, and the assistant told an owner that his own answer was the builder's invention.
- **A question waits 60 minutes, not 10** (builder 1.8.4; `wait_minutes`), with one reminder after 20: **BUILD STILL WAITING**. The builder takes no other build meanwhile.
- **Silence is not a decision.** When you do not answer, the agent is told so in PROCURATOR's name, and the review and the pull request say that the choice is still yours.
- **To update,** as for 0.3.6 below. The reviewer, the pull request and the 60 minutes come with the builder; the reminder and what the assistant knows, with `install-x.sh` on the PROCURATOR server.

**New in 0.3.6 (from gate A4, the four test builds, run live for the first time):**
- **A build that waits for you says so.** The question was reported once; the next ordinary report, 12 seconds later, said "running" again and took it away. The server looks every 30 seconds, so the **BUILD QUESTION** message was often never sent, and after 10 minutes the agent decided by itself. Now every report carries the question until it is answered (builder 1.8.3).
- **Your notes always reach the agent.** With Codex, an answer was read only when the whole wait was over. A note that arrived with an ordinary report in the middle of a Codex round, or while the checks, the tests or the review ran, was dropped. All three are fixed; a note written during the checks starts another round.
- **The verdict comes first.** A build that is not verified now starts with **BUILD NOT VERIFIED**. It came as "BUILD READY" too.
- The agent no longer reports, under a verified build, that it could not run its own check scripts. PROCURATOR runs them.
- The assistant is told that only you can answer a build. It had offered to pass an answer on, which it cannot do.
- The test project has a fifth build, which must not be verified and does not say so.
- **To update a builder,** run its installer from this release again; your tokens and allowed repositories stay. The verdict in the first line and what the assistant is told come with `install-x.sh` on the PROCURATOR server; restart the assistant after it: `docker restart -t 60 procurator-openclaw-gateway-1`.

**New in 0.3.5 (from the first real builds, on a new user's workbench box):**
- **Python's own cache files are no part of a change** (`__pycache__`, `*.pyc`; builder 1.8.2). Running a project's tests writes them, and a project without a `.gitignore` had them staged: the first build carried them into its pull request, and the second, allowed to change only `app/`, was blocked by one in `tests/`. They are deleted before a change is staged, so the tests also never run a cache in place of its source. A file the project itself tracks is left alone. The same for master runs.
- The test project has a `.gitignore`.
- In Spanish, "started on your Workbench", "build failed" and the reason a change was blocked are in Spanish. What the coding agent writes itself is still in English.
- **To update a builder you already have,** run its installer from this release again. Your tokens and allowed repositories stay. `install-x.sh` on the PROCURATOR server is needed only for the Spanish words; restart the assistant after it: `docker restart -t 60 procurator-openclaw-gateway-1`.

**New in 0.3.4 (PROCURATOR 0.59; builds, master runs and how it looks are unchanged from 0.3.3):**
- It works with PROCURATOR 0.59.0 and later 0.59 releases. Run PROCURATOR's installer again first, then this one. On PROCURATOR 0.58.8 or 0.58.9, stay on X 0.3.3.
- PROCURATOR 0.59.0 carries its side of two agents with shared context, switched off. This release does not switch it on; X 0.4 does.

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

- **Untested on tester boxes.** Gate A4 (the fixture builds) passed on December 23 and 24 with builders 1.8.2 and 1.8.3 on the project owner's box; it has not been run with this exact release, and the master-run gates (G1–G7) have not been run on a box at all. The first wave of testers is that test.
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

Version 0.4 makes PROCURATOR-X a second agent beside your PROCURATOR chat, gives each master run a conversation of its own, and lets them share your decisions. It is **not in this release**, and none of its commands work here: `docs/two-agents.md`.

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
