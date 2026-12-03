<p align="center">
  <img src="docs/images/procurator-banner.png" alt="PROCURATOR: a local, autonomous, and auditable open-source AI agent" width="900">
</p>

# PROCURATOR-X

**The code-builds add-on for PROCURATOR.**

PROCURATOR-X adds code builds to [PROCURATOR](https://github.com/Primaris-Research-Group/procurator-core): a BUILD.md (written by you or by the
Composer's interview) becomes a verified draft pull request, built on your own Mac or Windows PC by Claude Code or Codex.
You approve each build, follow it live, steer it, and answer its questions; nothing is merged or deployed by it.

It is an add-on, not a separate assistant. It needs a PROCURATOR box in its range (`requires` in `integrations/web/addons/x.json`: core `>=0.56.1 <0.58.0`, layer interface 1), and it only adds files:
the builds connector, the Builds tab, the build-action channel and the builder worker.

## Install

1. Install PROCURATOR and finish its setup page (see its README).
2. On the box, check out this repository, then:

   ```
   sudo bash install-x.sh
   ```

   PROCURATOR first says whether it takes this release; the script then saves what it replaces, copies the add-on's files and
   restarts PROCURATOR with them. The Builds tab appears on the dashboard. `sudo bash install-x.sh --undo` goes back; `--remove`
   takes the add-on off.
3. Set up a builder on your Mac or Windows PC (below). Builders pull approved work over their own restricted key; the box never
   runs anything on them.

## What is in this repository

```
integrations/web/addons/x.json   the add-on manifest: its extension points and every file it owns
integrations/web/                build_actions.py (owner actions from the dashboard), dashboard_builds.py (Builds tab), builds.json
integrations/web-plugin/         builds.mjs: build_prepare, build_status, build_cancel, /buildapprove, /buildnote, /buildlog
integrations/builder/            worker.py (the builder for your Mac or PC), its Windows installer and tests
docs/builds.md                   how builds work, the BUILD.md format, approvals and limits
```

## Tests

`tests/` checks `install-x.sh` against a core checkout (`PROCURATOR_CORE_DIR=/path/to/procurator-core python3 -m unittest
discover -s tests`). The add-on's own tests run inside a PROCURATOR checkout with these files copied in:
`PROCURATOR_NO_KEYS=1 python3 -m unittest` in `integrations/web` and `integrations/builder`, and `node --test` in
`integrations/web-plugin`.

## License

Apache-2.0, as PROCURATOR.
