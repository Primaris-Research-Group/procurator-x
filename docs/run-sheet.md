# Run sheet: installing PROCURATOR Core and PROCURATOR-X as a new user

Copy this page once per tester. Fill it in as you go, not afterwards. Times are clock times (start, end) and minutes. Write every prompt you saw and what you answered, and every error with what fixed it. Never write a key, token, password or code here.

| | |
|---|---|
| Tester | A / B / C |
| Home computer | Mac / Windows (version) |
| PROCURATOR server | provider, size, region |
| Workbench box | provider, size, region |
| Core release installed | `sudo procurator version` |
| PROCURATOR-X release | `RELEASE.json` in the clone |
| Server install path | two-line / piped one-line / upgrade from an older release |
| Computer install path | Mac package / Windows `.cmd` / terminal installer |

## Steps

| # | Step | Pass when | Target | Start | End | Min | Pass? | Prompts and answers | Errors and fixes |
|---|---|---|---|---|---|---|---|---|---|
| 1 | Create the PROCURATOR server; run Core's server installer | Exits 0; a setup link is printed | 15 | | | | | | |
| 2 | Setup link: model key, Telegram bot, pair the phone, first passkey | Dashboard opens; `sudo procurator doctor` green except optional parts | 10 | | | | | | |
| 3 | Machines › Add a computer; run the package on the home computer; match the pairing code | The computer is online; the vault is paired | 10 | | | | | | |
| 4 | A first task in Telegram ("what's on this page: …" in the home browser) | Answered | 5 | | | | | | |
| 5 | `git clone --branch v0.4.0` X on the server; `sudo bash install-x.sh` | Builds and Conversations tabs show; `EDITION=x` in `/etc/procurator/instance.env`; `/x hello` is answered as **PROCURATOR-X:** | 5 | | | | | | |
| 6 | Create the workbench box; download its installer and `SHA256SUMS.txt`; check; run it | `7/7 What you do next` printed | 10 | | | | | | |
| 7 | Paste `sudo procurator machine add workbench '…' --builder` on the PROCURATOR server | `… checked in … s ago · worker 1.8.1`; the box on the Builds tab | 5 | | | | | | |
| 8 | `set-claude-token`, the GitHub token, `add-repo` the test repository | `add-repo` accepts (protected default branch); `worker.py check` clean | 10 | | | | | | |
| 9 | Gate A4: the four fixture builds from Telegram | One passes, one fails its tests, one is cancelled, one asks | 30 | | | | | | |
| 10 | Tester C only: `install-x.sh --undo`, `--remove`, then install again | PROCURATOR works throughout; X back after the reinstall | 10 | | | | | | |
| 11 | `sudo bash x-report.sh` on both boxes | Two reports, read before sending | 5 | | | | | | |

## Stop at once and report if

- an installer leaves a box half-installed and cannot be run again;
- a key, token or password is printed or appears in a log or a report;
- the workbench box accepts an API key;
- a build that should fail is marked verified;
- an answer lands in the wrong conversation, or one conversation shows what was private to another.

## Results across testers

| Tester | OS | Steps passed | Total minutes | Owner touched a terminal? | Failures (step: what, fix) |
|---|---|---|---|---|---|
| A | | /11 | | | |
| B | | /11 | | | |
| C | | /11 | | | |
