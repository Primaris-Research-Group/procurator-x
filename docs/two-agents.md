# Two agents, shared context

New in PROCURATOR-X 0.4.0. It needs PROCURATOR 0.59.

| Conversation | What it is for | How you reach it |
|---|---|---|
| Your chat (PROCURATOR) | Everyday work, as before | Telegram |
| PROCURATOR-X | Planning builds and master runs across your projects | `/x MESSAGE`, or Conversations on the dashboard |
| One per master run | That run's progress, evidence and open question | `/xrun ID MESSAGE`, or Conversations on the dashboard. `/xrun` alone lists them |

Telegram and the dashboard are the same conversation: start in one, carry on in the other. The dashboard has no page for your own chat.

They share **facts**: one sentence each, with its source. A preference you give your chat reaches PROCURATOR-X and the run it concerns. A decision you make with PROCURATOR-X is in your chat's next turn. `/shared` lists them, and `/shared forget F12` deletes one everywhere.

## What PROCURATOR does

PROCURATOR keeps the conversations, decides who sees what, and holds one model slot for your chat when the server allows two or more. Only your own message makes a preference or a decision. A run sees its own run, its project and your general decisions, never your chat's words. Health details are never shared. The full design: [Two agents, shared context](https://docs.primaris-research.org/procurator/engineering/two-agents-shared-context/).

## What PROCURATOR-X adds

- **A conversation per approved master run,** created after the approval is saved and kept through a pause, a retry or a restart. A second run on the same repository gets its own. Creating one never starts a build. Runs you approved before 0.4.0 get one too, within about five minutes of the install.
- **The run's evidence, read and never written.** It comes from the reports the builder already sends:
  - counts are what the box reported, never a percentage;
  - a field the report does not give stays unknown;
  - an active run whose report is older than five minutes is shown as delayed;
  - a finished run never goes back to running;
  - a test result for a commit the pull request has moved past is stale.
- **The outcome, shared once.** When a run ends, its status and its draft pull request become a shared fact.
- **The same approvals.** The PROCURATOR-X agent can draft a build or a master run. Starting one still takes your approval of the exact plan. Talking to a run changes nothing about it.

## Two parts that are off until you switch them on

On the PROCURATOR server's console:

| Part | Switch on | What it does |
|---|---|---|
| Update emails about a run | `sudo procurator features on progress_drafts` | "Email Jordan an update on the Atlas installer" in your chat drafts it from the run's current state, through the usual email review. If the run has changed by the time you send, it is not sent |
| Changes from a conversation | `sudo procurator features on controls` | A conversation can propose a note, a pause, a resume or a stop. You get a CHANGE REVIEW with one line, `/xconfirm OP CODE`; nothing changes until you send it, or confirm on the Builds page with your passkey. `/xproposals` lists them |

## Switching it on and off

Installing 0.4.0 turns on two switches on the PROCURATOR server, conversations and shared context (`conversations` and `shared_recall`). `install-x.sh --undo` and `--remove` turn them off, with any switch that needs them. What was stored stays on the server. `sudo procurator features list` shows them.

To switch the two agents off and keep PROCURATOR-X's builds, on the server's console, in this order:

```
sudo procurator features off controls
sudo procurator features off progress_drafts
sudo procurator features off shared_recall
sudo procurator features off conversations
```

The order matters: PROCURATOR refuses to turn a switch off while another one needs it. Your chat, builds and master runs carry on as in 0.3.4. No restart is needed; it takes up to a minute. Installing 0.4.0 again switches the two agents back on.

## Where it stands

Unit tests, and end-to-end tests of the real plugin against the real store with a stand-in model. Not run on a live server yet. Not built yet: closing, correcting and recovering a conversation, and a Telegram topic for each.
