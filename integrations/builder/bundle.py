#!/usr/bin/env python3
"""Build the one-file builder installers with the worker embedded:
  dist/install-procurator-builder-wsl.sh      the Windows PC (WSL), from install-wsl.sh.in (worker.py)
  dist/install-procurator-builder-server.sh   the workbench box (Ubuntu server), from install-server.sh.in (worker.py and master.py)
Run after changing worker.py, master.py or a template:  python3 integrations/builder/bundle.py"""
import base64, os, re, textwrap, time

HERE = os.path.dirname(os.path.abspath(__file__))
worker = open(os.path.join(HERE, 'worker.py'), 'rb').read()
master = open(os.path.join(HERE, 'master.py'), 'rb').read()
version = re.search(rb"VERSION = '([^']+)'", worker).group(1).decode()
b64 = lambda data: '\n'.join(textwrap.wrap(base64.b64encode(data).decode(), 76))


def droplet():
    # 0.47.7: the droplet the installer connects to: PROCURATOR_HOST, else config/local.env (this Mac's own file), else ''
    # (then the installer asks for PROCURATOR_HOST when it runs).
    if os.environ.get('PROCURATOR_HOST'):
        return os.environ['PROCURATOR_HOST'].strip()
    try:
        for line in open(os.path.join(HERE, '..', '..', 'config', 'local.env')):
            if line.startswith('PROCURATOR_HOST='):
                return line.split('=', 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ''


os.makedirs(os.path.join(HERE, 'dist'), exist_ok=True)
for template, name in (('install-wsl.sh.in', 'install-procurator-builder-wsl.sh'), ('install-server.sh.in', 'install-procurator-builder-server.sh')):
    out = open(os.path.join(HERE, template)).read()
    out = out.replace('__HOST__', droplet()).replace('__WORKER_B64__', b64(worker)).replace('__MASTER_B64__', b64(master))
    out = out.replace('__VERSION__', version).replace('__DATE__', time.strftime('%Y-%m-%d'))
    path = os.path.join(HERE, 'dist', name)
    with open(path, 'w', newline='\n') as f:
        f.write(out)
    os.chmod(path, 0o755)
    print('wrote', path, '(worker', version + ')')
