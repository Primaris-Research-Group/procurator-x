"""What a lab image is (X-LAB stage 1, Dec 28 2026). Standard library only.

An image is named by the digest of its manifest: the public system image it starts from, the lab's own program (lab_guest/guest.py) and
each driver with its files. lab_cart/make_catalog.py puts that digest in the catalog, a lab plan pins it, the pool adapter builds the
image from bundle(), and the program inside every lab computes it again from the files that are really there. The operating system's own
packages are not in the digest: they are fixed by the snapshot, and the adapter keeps their versions beside it.

    python3 lab_image.py [TEMPLATE]          the manifest and its digest
"""
import hashlib
import io
import json
import os
import sys
import tarfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, 'lab_guest'))

import guest  # noqa: E402

GUEST = os.path.join(HERE, 'lab_guest', 'guest.py')
TEMPLATES = {
    'cart-lab-v1': {'base': 'ubuntu-24-04-x64',
                    'drivers': {'cart-client.v1': {'folder': 'lab_cart', 'files': ['replay.py', 'scenarios.py', 'server.py'], 'entry': 'replay.py',
                                                   'artifacts': [['store.sqlite3', 'state-diff'], ['trace.jsonl', 'trace'], ['run.log', 'run-log']]}}},
}


def manifest(template='cart-lab-v1'):
    t = TEMPLATES[template]
    return {'v': 1, 'name': template, 'base': t['base'], 'runner': guest.sha(GUEST),
            'drivers': {n: {'digest': guest.driver_digest(os.path.join(HERE, d['folder']), d['files']), 'files': d['files'], 'entry': d['entry'],
                            'artifacts': d['artifacts']} for n, d in sorted(t['drivers'].items())}}


def digest(m):
    return 'sha256:' + hashlib.sha256(guest.canon(m).encode()).hexdigest()


def bundle(template='cart-lab-v1'):
    """(tar bytes with everything under pxlab/, digest): what goes to /opt in the image."""
    m, out = manifest(template), io.BytesIO()
    files = {'image.json': (json.dumps(m, sort_keys=True, indent=1) + '\n').encode()}
    with open(GUEST, 'rb') as f:
        files['guest.py'] = f.read()
    for n, d in TEMPLATES[template]['drivers'].items():
        for name in d['files']:
            with open(os.path.join(HERE, d['folder'], name), 'rb') as f:
                files['drivers/%s/%s' % (n, name)] = f.read()
    with tarfile.open(fileobj=out, mode='w', format=tarfile.USTAR_FORMAT) as t:
        for name, data in sorted(files.items()):
            i = tarfile.TarInfo('pxlab/' + name)
            i.size, i.mode, i.mtime = len(data), 0o644, 0
            t.addfile(i, io.BytesIO(data))
    return out.getvalue(), digest(m)


if __name__ == '__main__':
    name = sys.argv[1] if len(sys.argv) > 1 else 'cart-lab-v1'
    print(json.dumps(manifest(name), sort_keys=True, indent=1))
    print(digest(manifest(name)))
