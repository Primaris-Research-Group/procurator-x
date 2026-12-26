# Two agents, shared context (next version, 0.4)

**Not in this release.** This page describes PROCURATOR-X 0.4 while it is being built. None of its commands work in 0.3.11. The code is in open pull requests: PROCURATOR-X [#26](https://github.com/Primaris-Research-Group/procurator-x/pull/26), [#27](https://github.com/Primaris-Research-Group/procurator-x/pull/27) and [#28](https://github.com/Primaris-Research-Group/procurator-x/pull/28), on top of PROCURATOR [#3](https://github.com/Primaris-Research-Group/procurator-core/pull/3), [#4](https://github.com/Primaris-Research-Group/procurator-core/pull/4) and [#5](https://github.com/Primaris-Research-Group/procurator-core/pull/5). Details may change before the release.

Today builds and master runs are asked for, approved and reported in your one PROCURATOR chat. In 0.4 there are three places to talk:

| Conversation | What it is for | How you reach it |
|---|---|---|
| Your chat (PROCURATOR) | Everyday work, as today | Telegram |
| PROCURATOR-X | Planning builds and master runs across your projects | `/x MESSAGE`, or the dashboard |
| One per master run | That run's progress, evidence and open question | `/xrun ID MESSAGE`, or the dashboard |

They share **facts**: one sentence each, with its source. A preference you give your chat reaches PROCURATOR-X and the run it concerns. A decision you make with PROCURATOR-X is in your chat's next turn.

## What PROCURATOR does

PROCURATOR keeps the conversations, decides who sees what, and holds one model slot for your chat when the server allows two or more. Only your own message makes a preference or a decision. A run sees its own run, its project and your general decisions, never your chat's words. Health details are never shared. The full design: [Two agents, shared context](https://docs.primaris-research.org/procurator/engineering/two-agents-shared-context/).

## What PROCURATOR-X adds

- **A conversation per approved master run,** created after the approval is saved and kept through a pause, a retry or a restart. A second run on the same repository gets its own. Creating one never starts a build.
- **The run's evidence, read and never written.** It comes from the reports the builder already sends:
  - counts are what the box reported, never a percentage;
  - a field the report does not give stays unknown;
  - an active run whose report is older than five minutes is shown as delayed;
  - a finished run never goes back to running;
  - a test result for a commit the pull request has moved past is stale.
- **The outcome, shared once.** When a run ends, its status and its draft pull request become a shared fact.
- **The same approvals.** The PROCURATOR-X agent can draft a build or a master run. Starting one still takes your approval of the exact plan, and a run's conversation changes nothing about the run.

## Switching it on and off

Installing 0.4 will turn on two switches on the PROCURATOR server, conversations and shared context. `--undo` and `--remove` turn them off; what was stored stays on the server. As today, 0.4 will name the PROCURATOR releases it works with, and an older one refuses it before any file is copied.

## Where it stands

Unit tests, and an end-to-end test of the real plugin against the real store with a stand-in model. Not run on a live server. Planned after it: a progress email through PROCURATOR's usual review, changes to a run from its own conversation, and a Telegram topic for each.
