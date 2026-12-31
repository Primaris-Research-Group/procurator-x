#!/usr/bin/env python3
"""The files a PROCURATOR-X release publishes (0.3.1, installer plan I4). Used by .github/workflows/release.yml; standard library only.

    python3 .github/ci/release_assets.py check TAG        the tag is vVERSION from RELEASE.json, the manifest's Core range is
                                                          RELEASE.json's, and the installers carry the worker in worker.py
    python3 .github/ci/release_assets.py collect TAG OUT  copies the assets into OUT, adds the source archive and SHA256SUMS.txt
    python3 .github/ci/release_assets.py notes TAG        the release notes (what is new, what it needs, how to install)

The asset names stay fixed from release to release, so releases/download/vX.Y.Z/<name> and releases/latest/download/<name>
work in the guides."""
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

X = Path(__file__).resolve().parents[2]
ASSETS = (
    'integrations/builder/dist/install-procurator-builder-server.sh',
    'integrations/builder/dist/install-procurator-builder-wsl.sh',
    'x-report.sh',
)


class ReleaseError(ValueError):
    pass


def release(root=X):
    return json.loads((root / 'RELEASE.json').read_text())


def manifest(root=X):
    return json.loads((root / 'integrations' / 'web' / 'addons' / 'x.json').read_text())


def check(tag, root=X):
    r, m = release(root), manifest(root)
    if tag != 'v' + r['version']:
        raise ReleaseError('the tag %s is not this release: RELEASE.json says %s (tag it v%s)' % (tag, r['version'], r['version']))
    if r['requires']['procurator'] != m['requires']['core']:
        raise ReleaseError('RELEASE.json requires PROCURATOR %s but the manifest says %s' % (r['requires']['procurator'], m['requires']['core']))
    worker = re.search(r"^VERSION = '([^']+)'", (root / 'integrations' / 'builder' / 'worker.py').read_text(), re.M).group(1)
    if r['components'].get('builder-worker') != worker:
        raise ReleaseError('RELEASE.json names worker %s but worker.py is %s' % (r['components'].get('builder-worker'), worker))
    for a in ASSETS:
        p = root / a
        if not p.is_file() or p.stat().st_size == 0:
            raise ReleaseError('%s is missing' % a)
        if a.startswith('integrations/builder/dist/') and ('with worker %s' % worker) not in p.read_text():
            raise ReleaseError('%s does not carry worker %s; run python3 integrations/builder/bundle.py' % (a, worker))
    return r['version']


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 16), b''):
            h.update(block)
    return h.hexdigest()


def collect(tag, out, root=X):
    version = check(tag, root)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    names = []
    for a in ASSETS:
        shutil.copyfile(root / a, out / Path(a).name)
        names.append(Path(a).name)
    archive = 'procurator-x-%s.tar.gz' % version
    with open(out / archive, 'wb') as f:
        subprocess.run(['git', '-C', str(root), 'archive', '--format=tar.gz', '--prefix=procurator-x-%s/' % version, 'HEAD'], stdout=f, check=True)
    names.append(archive)
    (out / 'SHA256SUMS.txt').write_text(''.join('%s  %s\n' % (sha256(out / n), n) for n in sorted(names)))
    return sorted(names) + ['SHA256SUMS.txt']


def notes(tag, root=X):
    version = check(tag, root)
    r = release(root)
    doc = (root / r['preview']['doc']).read_text() if r.get('preview') else ''
    # This version's own paragraph, and nothing after it: a list under its heading, or the text that follows the heading on its
    # line (v0.3.2's notes first went out with 0.3.1's list, because its paragraph had no list).
    # v0.3.15's went out empty: an empty line stands between its heading and its list, and "Also in" was not looked for.
    new = re.findall(r'^\*\*(?:New|Also) in %s\b[^\n]*?\*\*(?:[ \t]*\n(?=\n- ))?(.*?)(?=\n\n|\Z)' % re.escape(version), doc, re.S | re.M)
    lines = ['## PROCURATOR-X %s (%s)' % (version, r.get('channel')), '']
    if any(n.strip() for n in new):
        lines += ['### New', '', '\n'.join(n.strip() for n in new if n.strip()), '']
    lines += ['### Needs', '', '- PROCURATOR (Core) `%s`, layer interface %d.' % (r['requires']['procurator'], r['requires']['layer_api']),
              '- A workbench box: a separate Ubuntu 24.04 server, and a Claude Pro or Max plan for Claude Code on it.', '',
              '### Install', '',
              '- On the PROCURATOR server: `git clone --branch %s https://github.com/Primaris-Research-Group/procurator-x.git` then `cd procurator-x && sudo bash install-x.sh`.' % tag,
              '- On the workbench box: download `install-procurator-builder-server.sh` and `SHA256SUMS.txt` below, run `sha256sum --check --ignore-missing SHA256SUMS.txt`, then `sudo PROCURATOR_HOST=root@<your PROCURATOR server> bash install-procurator-builder-server.sh`. Register it with the line it prints, on the PROCURATOR server: `sudo procurator machine add workbench \'…\' --builder`.',
              '- Step by step: `docs/install.md`; testers: `docs/tester-guide.md` and `docs/run-sheet.md`. Problems: `sudo bash x-report.sh` on each box (it hides keys and tokens).', '',
              'Everything PROCURATOR-X produces is a draft pull request. Nothing is merged or deployed by it.']
    return '\n'.join(lines) + '\n'


def main(argv):
    try:
        if len(argv) == 3 and argv[1] == 'check':
            print('release %s: ok' % check(argv[2]))
            return 0
        if len(argv) == 4 and argv[1] == 'collect':
            for n in collect(argv[2], argv[3]):
                print(n)
            return 0
        if len(argv) == 3 and argv[1] == 'notes':
            sys.stdout.write(notes(argv[2]))
            return 0
    except ReleaseError as e:
        print('NOT RELEASED: %s' % e, file=sys.stderr)
        return 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv))
