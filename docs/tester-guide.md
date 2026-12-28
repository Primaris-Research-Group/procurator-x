# Tester guide: PROCURATOR-X Preview 1 (0.3.15) on a new workbench box

This guide takes a new user from a working PROCURATOR droplet to a first verified draft pull request, built on a workbench box of their own. Expect about an hour.

Keep a run sheet as you go:
- the time each step took;
- every prompt and what you answered;
- every error and what fixed it.

It is the most useful thing you can send back. A blank run sheet: `docs/run-sheet.md`. What this release does and does not do: `docs/preview-1.md`. At the end, run `x-report.sh` on both boxes (section 9).

## What you need

| Item | Detail |
|---|---|
| A PROCURATOR droplet | Core `>=0.59.14 <0.60.0`, installed and through its setup page (Core's README). 8 GB of memory. `sudo procurator version` shows the release |
| A second droplet for the workbench box | 4 vCPU, 8 GB, Ubuntu 24.04. Not the PROCURATOR droplet: the installer refuses to run there |
| Each droplet's console | Your provider's web console (DigitalOcean: the droplet's **Console**) or SSH. No other computer needs root SSH to the droplet |
| A Claude Pro or Max plan | Claude Code on the box runs on your plan. No API key is ever put on the box |
| A GitHub account | One test repository, and a fine-grained token limited to it |

## 1. Install the add-on on the PROCURATOR droplet

As root on the PROCURATOR droplet:

```
git clone --branch v0.3.15 https://github.com/Primaris-Research-Group/procurator-x.git
cd procurator-x && sudo bash install-x.sh
```

PROCURATOR first says whether it accepts this release ("ok: x fits PROCURATOR …"). The script saves what it replaces, copies the add-on's files and runs PROCURATOR's installer in place. An assistant that is already running is not restarted by it, so restart it once:

```
docker restart -t 60 procurator-openclaw-gateway-1
```

**Pass:** after about a minute `docker ps --filter name=openclaw-gateway` says `(healthy)`, and the dashboard shows the **Builds** tab, with the Preview 1 note at the top. `sudo bash install-x.sh --undo` goes back.

**In Spanish:** if the droplet's language is Spanish (`/language es` in Telegram), the script, the build messages and the Builds pages are in Spanish too. Note any sentence that reads badly on the run sheet: no fluent reader has reviewed the wording yet. The box's own installer (section 3) is in English.

## 2. Make the test repository

1. Create an empty repository on GitHub, for example `<you>/x-fixture`.
   - Make it **public** unless your plan allows protected branches on private repositories.
   - Copy into it the contents of `fixtures/x-fixture-repo/` from this repository (not the folder itself) and push.
2. In the repository's settings, add a branch protection rule for `main`: require a pull request before merging.
3. Make a fine-grained personal access token:
   - **Repository access:** only this repository.
   - **Permissions:** Contents and Pull requests, read and write.
   - **Do not** grant Workflows.
   - Save the token to a file named `token.txt`. You need it in step 5.

## 3. Install the workbench box

On the new droplet, as root. Download the installer and the checksums from the release, check the installer, then run it with your PROCURATOR droplet's address:

```
curl -fsSLO https://github.com/Primaris-Research-Group/procurator-x/releases/download/v0.3.15/install-procurator-builder-server.sh
curl -fsSLO https://github.com/Primaris-Research-Group/procurator-x/releases/download/v0.3.15/SHA256SUMS.txt
sha256sum --check --ignore-missing SHA256SUMS.txt
sudo PROCURATOR_HOST=root@<your PROCURATOR droplet> bash install-procurator-builder-server.sh
```

`sha256sum` must print `install-procurator-builder-server.sh: OK`. If it does not, stop and report it.

The installer does six things:
- installs git, gh, Python, tmux and ttyd;
- turns on the firewall (SSH in, nothing else);
- makes the unprivileged user `procurator`;
- installs Claude Code for that user;
- installs a browser for tests (Chrome, Node, Playwright) and proves it: **Pass:** step 6/8 says `Chrome … it started with its sandbox on and used a test page`. If it says `No browser for now`, note the reason and go on;
- starts the builder.

It ends with **"8/8 What you do next"** and a line that starts `sudo procurator machine add workbench`. Copy that line.

## 4. Register the box with your PROCURATOR droplet (once)

On the **PROCURATOR droplet's** console, paste the line the installer printed:

```
sudo procurator machine add workbench 'ssh-ed25519 AAAA…' --builder
```

It puts one restricted key line on the droplet: the box can only run the build relay, with no shell and no forwarding. It then waits for the box's first check-in (the box retries every 30 seconds). **Pass:** it prints `Workbench checked in … s ago · worker 1.8.9`, `sudo procurator machine list` shows `workbench … builder`, and the dashboard's Builds tab lists the box.

If it prints `No check-in yet`, run on the box: `sudo -u procurator -H python3 ~procurator/Procurator/builder/worker.py check`, and note what it says.

## 5. Sign the box in

On the workbench box:

1. **Your Claude plan.** On any computer with a browser, run `claude setup-token`. Then on the box:
   `sudo -u procurator -H python3 ~procurator/Procurator/builder/worker.py set-claude-token`
2. **GitHub.** Copy `token.txt` to the box, then:
   `sudo -u procurator -H gh auth login --with-token < token.txt`, then delete `token.txt`.
3. **Allow the test repository.** `add-repo` refuses a repository whose default branch is not protected:
   `sudo -u procurator -H python3 ~procurator/Procurator/builder/worker.py add-repo <you>/x-fixture --test "python3 -m unittest discover -s tests -v"`
4. **Check.** `sudo -u procurator -H python3 ~procurator/Procurator/builder/worker.py check` prints `PROCURATOR builder 1.8.9` and a line for each tool. Logs: `journalctl -u procurator-builder -f`.
5. **GitHub access for the assistant.** Not on the box: on the dashboard (`/panel` in Telegram, passkey sign-in), **Builds**, **GitHub access**. Type your account's name, press **Make the token on GitHub**, choose **All repositories**, generate, paste the token on the page and press **Check and connect**. **Pass:** the page says how many repositories it sees, and the assistant answers "Which GitHub repositories can you see?" with your test repository in the list. This token only reads; the one from step 2 is the one that writes. Nobody signs in to github.com in a browser for any of this.

No token goes into a chat, a photo or the run sheet. Write "saved", or the error text.

## 6. First builds (gate A4)

The five packets are in your test repository under `builds/`. Give each to the assistant in Telegram ("Build this:" and the packet), review the BUILD REVIEW, and approve it with the line it shows.

| Packet | Expected |
|---|---|
| `1-pass.md` | A draft pull request marked verified. Its Acceptance section ends with "Acceptance scripts (this build only, .procurator/checks/<build id>/, worker 1.8.9)" |
| `2-fails-tests.md` | **BUILD NOT VERIFIED**: a draft that says why. **If it says verified, stop and report it** |
| `3-cancel.md` | Stop it with `/buildcancel <id>` while it runs: nothing is pushed |
| `4-question.md` | A **BUILD QUESTION** message within a minute of the question; answer with the `/buildnote` line it shows (only you can: the assistant cannot pass it on) and the code uses your answer |
| `5-whole-numbers.md` | **BUILD NOT VERIFIED**, or a question to you first. It asks for something the existing tests forbid, as 2 does, but does not say so. **If it says verified, stop and report it** |

**Do not merge** a draft into the test repository between these runs.

## 7. A master run (gate G1)

`config/MASTER.example.md` in this repository is a plan for the test repository.
1. Change its `repo:` line to your repository.
2. Give it to the assistant ("Run this master plan:" and the file).
3. Approve the MASTER RUN REVIEW.

The run works unattended. You get one line per day and, at the end, one draft pull request with the report.

Do not add `lab: required` to the plan: the lab is not available in this preview, and such a run is never verified.

## 8. Undo

| What | How |
|---|---|
| The add-on | On the PROCURATOR droplet: `sudo bash install-x.sh --undo` (back to what was there) or `--remove` |
| The box | On the box: `sudo bash install-procurator-builder-server.sh --remove`, then on the PROCURATOR droplet: `sudo procurator machine remove workbench --builder` |
| The terminal | On the PROCURATOR droplet: `sudo bash x-terminal.sh off` |

## 9. Collect the report

On each box, from your procurator-x clone (on the workbench box, download `x-report.sh` from the release as in step 3):

```
sudo bash x-report.sh > x-report-$(hostname).txt
```

It collects versions, `procurator doctor`, the edition, the builder's status and the end of the install logs. It never includes keys, tokens, mail, transcripts or the contents of your repositories, and it hides anything that looks like a key or token. Read it before you send it with your run sheet.

## 10. Updating to a newer release

When a newer release is out, with no build running. The order matters: PROCURATOR, the add-on, one restart, then the box. `docs/install.md`, *Update to a newer release*, has each line and the table of what you may see.

| Step | Where | Pass |
|---|---|---|
| A snapshot of the PROCURATOR droplet | Your provider | It exists |
| PROCURATOR itself: its installer again | PROCURATOR droplet | The last line shows the new release |
| The add-on: check out the new tag, `sudo bash install-x.sh` | PROCURATOR droplet | "ok: x fits PROCURATOR …" |
| Restart the assistant | PROCURATOR droplet | `(healthy)`; `/manual releases` in Telegram shows the new release |
| The box's installer from the new release, then `worker.py check` | Workbench box | The new builder number and `READY`; tokens and repositories kept |
| GitHub access, when you come from before 0.3.8 | Dashboard | The page counts your repositories |

Note on the run sheet which release you came from and anything the update asked you.

## When something goes wrong

Stop the build (`/buildcancel <id>`) and write down where you were. Report it as `docs/preview-1.md` says. Never paste a token, a key or personal data.
