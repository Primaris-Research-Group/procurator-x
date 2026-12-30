# Install PROCURATOR-X

PROCURATOR-X adds code builds and master runs to a PROCURATOR server. This page is the short version. `docs/tester-guide.md` has the same steps with the check after each one, the test repository and the first builds.

## What you need

| Item | For | Note |
|---|---|---|
| A PROCURATOR server, release 0.59.14 or newer (below 0.60) | The assistant itself | Install it with PROCURATOR Core's guide and finish its setup page. 8 GB of memory for PROCURATOR-X. `sudo procurator version` shows the release |
| A second server: the workbench box | Where Claude Code builds and tests | Ubuntu 24.04, 4 vCPU, 8 GB. It must be a separate server: its installer refuses to run on the PROCURATOR server |
| A Claude Pro or Max plan | Claude Code on the workbench box | No API key is ever put on the box; the builder refuses to start an agent if one appears |
| A GitHub account and a fine-grained token | The repositories the box may work on | Contents and Pull requests: read and write. **No Workflows permission.** Limit it to those repositories |
| An Anthropic API key with a spend limit | Already on the PROCURATOR server from its setup | A master run's orchestrator (choosing the next goal, the review, the daily line) uses it |

**Costs.** Two servers at about $48 a month each on DigitalOcean at these sizes. Builds run on your Claude plan; a plan limit pauses a build ("Paused until …"), it does not fail it. The orchestrator's API use shows on the dashboard.

## 1. The add-on, on the PROCURATOR server

On the server's console, as root (not in your own computer's Terminal):

```
git clone --branch v0.3.15 https://github.com/Primaris-Research-Group/procurator-x.git
cd procurator-x && sudo bash install-x.sh
```

PROCURATOR first says whether it takes this release ("ok: x fits PROCURATOR …"), then the script saves what it replaces, copies the add-on's files and runs PROCURATOR's own installer in place. That restarts the services, but an assistant that is already running stays as it is, and it reads its programs only when it starts. So restart it once:

```
docker restart -t 60 procurator-openclaw-gateway-1
```

After about a minute `docker ps --filter name=openclaw-gateway` says `(healthy)`. Send `/new` in Telegram. The dashboard shows a **Builds** tab. It all speaks the language your server already has, English or Spanish (`/language es` in Telegram changes it). `sudo bash install-x.sh --undo` puts back what was there; `--remove` takes the add-on off.

## 2. The workbench box

On the new server, as root, with your PROCURATOR server's address:

```
curl -fsSLO https://github.com/Primaris-Research-Group/procurator-x/releases/download/v0.3.15/install-procurator-builder-server.sh
curl -fsSLO https://github.com/Primaris-Research-Group/procurator-x/releases/download/v0.3.15/SHA256SUMS.txt
sha256sum --check --ignore-missing SHA256SUMS.txt
sudo PROCURATOR_HOST=root@<your PROCURATOR server> bash install-procurator-builder-server.sh
```

It installs git, gh, Python and Claude Code for an unprivileged user `procurator` (no sudo), turns on the firewall (SSH in, nothing else), and starts the builder. It also installs a **browser for tests** (section 6). It ends with **"8/8 What you do next"**.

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

## 5. Let the assistant read your repositories (GitHub access)

The assistant reads a repository before it sends you a build for it, and puts its advice in the review. That needs a second, **read-only** token, typed on the dashboard, never in a chat:

1. Send `/panel` in Telegram, open the link and sign in with your passkey. **Builds**, then **GitHub access**.
2. Type the name of your account and press **Make the token on GitHub**. GitHub's form opens filled in.
3. Under **Repository access** choose **All repositories**, then **Generate token**. Copy it.
4. Paste it on the page: **Check and connect**. The page says how many repositories it sees.

Once per account, and once per organization (the page offers yours). Details and what the token cannot do: `docs/builds.md`, section 2.

**GitHub is connected with these two tokens, not with a browser.** Neither builds nor reading need a sign-in to github.com in the assistant's browser: no vault login, no `/homesignin`, no password.

| Token | Typed where | Can do |
|---|---|---|
| The box's | The workbench box's console (step 4) | Write, only in the repositories you allowed with `add-repo` |
| The assistant's | The dashboard: Builds, GitHub access | Read, every repository of that account |

## 6. The browser for tests

A new box gets one with the installer: Google Chrome from Google's own package source, Node 22 when the box has none that is new enough, and Playwright at one fixed version. The installer starts Chrome once as the box's own user, under the restrictions the builder has, and says what it found. Tests, goal checks and the coding agent find it by themselves (`PROCURATOR_TEST_CHROME`, `PROCURATOR_PLAYWRIGHT_PATH`).

A box that was set up before 0.3.12 gets it with one command, on the workbench's console, with this release's installer. Nothing restarts:

```
sudo bash install-procurator-builder-server.sh --browser on
```

| Command | What it does |
|---|---|
| `--browser on` | Installs what is missing and proves it. The last line is `On: Chrome … It started with its sandbox on and used a test page.` |
| `--browser status` | Proves it again, now |
| `--browser off` | Takes Chrome and Playwright away. Node and the fonts stay |

- To install a new box without it: `PROCURATOR_BROWSER=off` before the install command. Everything that needs no browser works the same.
- Chrome is only ever used with its sandbox on, and Ubuntu's own protection stays on. If Chrome cannot start that way, the installer says why and the box works on without a browser.
- It is for test pages that a test serves or fakes itself. It has no profile, no sign-in and no password.
- It needs an amd64 server and about 1.5 GB of disk.
- Chrome is updated with the system (`apt-get upgrade`). Every verdict of a master run names the version it was tested with.

Then give the assistant a BUILD.md in Telegram ("Build this:" and the file) and approve the review it shows. Builds: `docs/builds.md`. Master runs: `docs/master-runs.md`.

## Update to a newer release

With no build in progress. An open master run may stay open: the workbench's installer pauses it and it goes on by itself (from 0.3.12; it also stops an older builder in the way that keeps the run). The server goes first, because the add-on asks the server whether its release is one it works with.

**0. Take a snapshot** of the PROCURATOR server at your provider. The add-on has `--undo`; PROCURATOR itself has no one-command way back.

**1. PROCURATOR itself,** on the PROCURATOR server's console (Core's guide, *Upgrade, back up, uninstall*; `/manual updating` in Telegram). One line; it passes when the last line shows the new release:

```
curl -fsSL https://raw.githubusercontent.com/Primaris-Research-Group/procurator-core/main/bin/install.sh -o install.sh && sudo bash install.sh --repo https://github.com/Primaris-Research-Group/procurator-core.git && sudo procurator version
```

**2. The add-on,** on the same console, from the folder you installed it from (`vNEW` is the release, for example `v0.3.15`). It says "ok: x fits PROCURATOR …", or stops and changes nothing:

```
cd ~/procurator-x && git fetch -q origin tag vNEW && git checkout -q vNEW && sudo bash install-x.sh
```

**3. Restart the assistant,** once for both updates:

```
docker restart -t 60 procurator-openclaw-gateway-1
```

After about a minute `docker ps --filter name=openclaw-gateway` says `(healthy)`. In Telegram send `/new`, then `/manual releases`: its first line is the release the assistant itself runs.

**4. The workbench box,** on its own console, with your PROCURATOR server's address:

```
curl -fsSLO https://github.com/Primaris-Research-Group/procurator-x/releases/download/vNEW/install-procurator-builder-server.sh
curl -fsSLO https://github.com/Primaris-Research-Group/procurator-x/releases/download/vNEW/SHA256SUMS.txt
sha256sum --check --ignore-missing SHA256SUMS.txt
sudo PROCURATOR_HOST=root@<your PROCURATOR server> bash install-procurator-builder-server.sh
sudo -u procurator -H python3 ~procurator/Procurator/builder/worker.py check
```

`sha256sum` must print `install-procurator-builder-server.sh: OK`. The check ends with the new builder number and `READY`. The Claude token, the GitHub token, the box's key and the allowed repositories stay, and the box is not registered again: skip the `machine add` line the installer prints.

**5. GitHub access,** if the release you came from had none (before 0.3.8): section 5 above.

| You see | It means | Do this |
|---|---|---|
| The Builds page has no **GitHub access**, or the assistant offers to sign in to github.com in a browser | The add-on is older than 0.3.8 | Update (steps 1 to 3), then section 5 |
| After the update the assistant answers as before | It was not restarted | Step 3 |
| A build is blocked or fails over `__pycache__` or `.pyc` files | The builder is older than 1.8.2 | Step 4 |
| "a call may be in progress … Nothing changed" during step 1 or 2 | PROCURATOR skipped only its end-of-call fix, because its call record shows a call that has not ended. Everything else was updated | Core's guide, *Upgrade*: `/callstatus`, then `sudo bash bin/patch-openclaw-endcall.sh` in `/opt/procurator` |
| A GitHub token that ends after 30 days | It was made with 0.3.8's link, which asked for more days than GitHub's form takes | On GitHub's form choose **Custom** and a date within a year; 0.3.9 and later ask for 364 days and give each token its own name |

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
