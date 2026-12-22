# Install PROCURATOR-X

PROCURATOR-X adds code builds and master runs to a PROCURATOR server. This page is the short version. `docs/tester-guide.md` has the same steps with the check after each one, the test repository and the first builds.

## What you need

| Item | For | Note |
|---|---|---|
| A PROCURATOR server, release 0.59.0 or newer (below 0.60) | The assistant itself | Install it with PROCURATOR Core's guide and finish its setup page. 8 GB of memory for PROCURATOR-X. `sudo procurator version` shows the release |
| A second server: the workbench box | Where Claude Code builds and tests | Ubuntu 24.04, 4 vCPU, 8 GB. It must be a separate server: its installer refuses to run on the PROCURATOR server |
| A Claude Pro or Max plan | Claude Code on the workbench box | No API key is ever put on the box; the builder refuses to start an agent if one appears |
| A GitHub account and a fine-grained token | The repositories the box may work on | Contents and Pull requests: read and write. **No Workflows permission.** Limit it to those repositories |
| An Anthropic API key with a spend limit | Already on the PROCURATOR server from its setup | A master run's orchestrator (choosing the next goal, the review, the daily line) uses it |

**Costs.** Two servers at about $48 a month each on DigitalOcean at these sizes. Builds run on your Claude plan; a plan limit pauses a build ("Paused until …"), it does not fail it. The orchestrator's API use shows on the dashboard.

## 1. The add-on, on the PROCURATOR server

On the server's console, as root (not in your own computer's Terminal):

```
git clone --branch v0.4.0 https://github.com/Primaris-Research-Group/procurator-x.git
cd procurator-x && sudo bash install-x.sh
```

PROCURATOR first says whether it takes this release, then the script saves what it replaces, copies the add-on's files and restarts PROCURATOR. The dashboard shows a **Builds** tab. It all speaks the language your server already has, English or Spanish (`/language es` in Telegram changes it). `sudo bash install-x.sh --undo` puts back what was there; `--remove` takes the add-on off.

The install also switches on two agents with shared context: `/x hello` in Telegram is answered by **PROCURATOR-X:**, and the dashboard shows **Conversations** (`docs/two-agents.md`, with how to switch it off).

**Coming from X 0.3.4:** in the same clone, `git fetch --tags && git checkout v0.4.0 && sudo bash install-x.sh`. To go back to 0.3.4, run `sudo bash install-x.sh --undo` from that same 0.4.0 checkout: it puts 0.3.4's files back and switches the conversations off. Do not install 0.3.4 over 0.4.0 instead: 0.3.4 does not know the switches and leaves them on.

## 2. The workbench box

On the new server, as root, with your PROCURATOR server's address:

```
curl -fsSLO https://github.com/Primaris-Research-Group/procurator-x/releases/download/v0.4.0/install-procurator-builder-server.sh
curl -fsSLO https://github.com/Primaris-Research-Group/procurator-x/releases/download/v0.4.0/SHA256SUMS.txt
sha256sum --check --ignore-missing SHA256SUMS.txt
sudo PROCURATOR_HOST=root@<your PROCURATOR server> bash install-procurator-builder-server.sh
```

It installs git, gh, Python and Claude Code for an unprivileged user `procurator` (no sudo), turns on the firewall (SSH in, nothing else), and starts the builder. It ends with **"7/7 What you do next"**.

## 3. Register the box (once)

The installer printed one line. Paste it on the **PROCURATOR server's** console:

```
sudo procurator machine add workbench 'ssh-ed25519 AAAA…' --builder
```

It adds one restricted key line on the server (the box can only run the build relay: no shell, no forwarding) and waits for the box's first check-in. `sudo procurator machine list` shows it; `sudo procurator machine remove workbench --builder` removes it.

## 4. Sign the box in and allow a repository

On the workbench box:

```
sudo -u procurator -H python3 ~procurator/Procurator/builder/worker.py set-claude-token      # paste what `claude setup-token` printed on your computer
sudo -u procurator -H gh auth login --with-token < token.txt && rm token.txt                  # the fine-grained GitHub token
sudo -u procurator -H python3 ~procurator/Procurator/builder/worker.py add-repo OWNER/NAME --test "npm test"
sudo -u procurator -H python3 ~procurator/Procurator/builder/worker.py check
```

`add-repo` refuses a repository whose default branch is not protected on GitHub. On GitHub's free plan, branch protection needs a **public** repository.

Then give the assistant a BUILD.md in Telegram ("Build this:" and the file) and approve the review it shows. Builds: `docs/builds.md`. Master runs: `docs/master-runs.md`.

## Other builders

- **A Windows PC:** inside Ubuntu (WSL), `bash install-procurator-builder-wsl.sh` (a release asset). It prints the same kind of line, `sudo procurator machine add windows '…' --builder`, for the server's console. WSL may need virtualization switched on and a restart.
- **A Mac:** `bin/setup-builder.sh` from a procurator-core clone on that Mac (`integrations/builder/README.md`).

## Known limits

- PROCURATOR 0.58.5 servers use X 0.3.0 and Core's `bin/setup-builder.sh --enroll` from a computer with root SSH to the server.
- Builders need PROCURATOR installed in `/opt/procurator` (the installer's default). `machine add … --builder` stops before changing anything on an install elsewhere.
- The lab, parallel builders, multi-repository publishing, experiments, schedules and model-designed scenarios are off in this preview (`docs/preview-1.md`).
- From PROCURATOR Core's own installers: the Mac package is unsigned (macOS asks once to open it), and new DigitalOcean servers block outgoing mail on port 587 (mail goes through Google sign-in instead).

## Undo

| What | How |
|---|---|
| The add-on | On the PROCURATOR server: `sudo bash install-x.sh --undo`, or `--remove` |
| The workbench box | On the box: `sudo bash install-procurator-builder-server.sh --remove`; on the PROCURATOR server: `sudo procurator machine remove workbench --builder` |

## Something went wrong

Run `sudo bash x-report.sh > report.txt` on each box (it hides keys, tokens, addresses and numbers; read it first) and open an issue with it, as `docs/preview-1.md` says.
