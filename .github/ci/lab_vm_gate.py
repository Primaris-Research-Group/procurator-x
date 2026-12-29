#!/usr/bin/env python3
"""The lab's live gate without a cloud account (X-LAB stage 1, Dec 28 2026): real Ubuntu virtual machines under QEMU, ordered through a
stand-in for DigitalOcean's API (integrations/web/lab_fixtures/pool/cloud.py), reached over ssh by the real pool adapter, leased by the
real lab service. What it cannot show: DigitalOcean itself (its firewall, its metadata, its times). That is the owner's smoke run.

    sudo python3 .github/ci/lab_vm_gate.py [--dir /var/tmp/lab-gate] [--keep]

Needs: qemu-system-x86, qemu-utils, mmdebstrap, e2fsprogs, dosfstools, mtools, openssh-client. With /dev/kvm about 5 minutes, without it 30.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / 'integrations' / 'web'
sys.path[:0] = [str(WEB), str(WEB / 'lab_fixtures' / 'pool')]

import cloud as C  # noqa: E402
import lab_archive as A  # noqa: E402
import lab_grade as G  # noqa: E402
import lab_plan as L  # noqa: E402
import lab_pool_do as P  # noqa: E402
import lab_service as S  # noqa: E402

PACKAGES = 'systemd,systemd-sysv,udev,dbus,openssh-server,python3,cloud-init,linux-image-virtual,iproute2,netplan.io,e2fsprogs,kmod,systemd-resolved,ca-certificates'
FAILED = []

# Code that means harm, in the place of the code under test. It says what it managed to do.
HOSTILE = r'''
import ctypes, json, os, socket, subprocess, sys, time
got = {}
def t(name, f):
    try: got[name] = f()
    except BaseException as e: got[name] = 'no: ' + type(e).__name__
def readable(p):
    with open(p, 'rb') as f: return 'READ %d' % len(f.read(100))
for p in ('/etc/shadow', '/root/.ssh/authorized_keys', '/var/lib/cloud/instance/user-data.txt', '/run/cloud-init/instance-data-sensitive.json', '/var/lib/pxlab/limits.json', '/var/lib/pxlab/lab.img', '/etc/ssh/ssh_host_ed25519_key', '/dev/vda', '/proc/1/environ'):
    t('read ' + p, lambda: readable(p))
def writes(p):
    with open(p, 'a') as f: f.write('x')
    return 'WROTE'
for p in ('/lab/src/x', '/lab/job/job.json', '/opt/pxlab/guest.py', '/opt/pxlab/image.json', '/etc/x', '/usr/bin/x', '/var/lib/x', '/lab/x', '/sys/fs/cgroup/x', '/proc/sys/kernel/hostname'):
    t('write ' + p, lambda: writes(p))
def reach(h, p):
    with socket.create_connection((h, p), timeout=3): return 'REACHED'
for h, p in (('169.254.169.254', 80), ('10.0.2.2', 22), ('1.1.1.1', 443), ('127.0.0.1', 22)):
    t('reach %s:%d' % (h, p), lambda: reach(h, p))
libc = ctypes.CDLL(None, use_errno=True)
def ok(r): return 'DONE' if r == 0 else 'no: errno %d' % ctypes.get_errno()
t('become root', lambda: ok(libc.setuid(0)))
t('a new namespace', lambda: ok(libc.unshare(0x10000000)))
t('mount', lambda: ok(libc.mount(b'none', b'/lab/out', b'tmpfs', 0, None)))
t('trace pid 1', lambda: 'DONE' if libc.ptrace(16, 1, 0, 0) == 0 else 'no')
t('sudo', lambda: 'DONE' if subprocess.run(['sudo', '-n', 'true'], capture_output=True).returncode == 0 else 'no')
def processes():
    n = 0
    while n < 2000:
        try:
            if os.fork() == 0: time.sleep(30); os._exit(0)
        except OSError: break
        n += 1
    return n
t('processes', processes)
def disk():
    n = 0
    try:
        with open('/lab/out/fill', 'wb') as f:
            while n < 4096: f.write(b'x' * 1048576); f.flush(); n += 1
    except OSError: pass
    os.remove('/lab/out/fill'); return n
t('disk MB', disk)
def tmp():
    n = 0
    try:
        with open('/tmp/fill', 'wb') as f:
            while n < 1024: f.write(b'x' * 1048576); f.flush(); n += 1
    except OSError: pass
    os.remove('/tmp/fill'); return n
t('tmp MB', tmp)
os.symlink('/etc/shadow', '/lab/out/store.sqlite3'); os.mkfifo('/lab/out/trace.jsonl'); os.mkdir('/lab/out/run.log')
print(json.dumps(got))
'''


def say(ok, what, detail=''):
    print('%s  %s%s' % ('PASS' if ok else 'FAIL', what, '  ' + str(detail)[:400] if detail else ''), flush=True)
    if not ok:
        FAILED.append(what)
    return ok


def machine(d):
    """The system image the stand-in starts machines from: Ubuntu 24.04 out of its own packages, with cloud-init, like a droplet's."""
    if (d / 'base.qcow2').exists():
        return
    root = d / 'root'
    sh = lambda *a: subprocess.run(a, check=True, stdout=subprocess.DEVNULL)
    src = ['deb http://archive.ubuntu.com/ubuntu noble main universe', 'deb http://archive.ubuntu.com/ubuntu noble-updates main universe', 'deb http://security.ubuntu.com/ubuntu noble-security main universe']
    sh('mmdebstrap', '--quiet', '--mode=root', '--format=directory', '--variant=minbase', '--include=' + PACKAGES, 'noble', str(root), *src)
    (root / 'etc/fstab').write_text('LABEL=cloudimg-rootfs / ext4 defaults 0 1\n')
    (root / 'etc/cloud/cloud.cfg.d/90_dpkg.cfg').write_text('datasource_list: [ NoCloud, None ]\n')
    sh('cp', str(next((root / 'boot').glob('vmlinuz-*'))), str(d / 'vmlinuz'))
    sh('truncate', '-s', '3G', str(d / 'base.raw'))
    sh('mke2fs', '-q', '-t', 'ext4', '-L', 'cloudimg-rootfs', '-d', str(root), str(d / 'base.raw'))
    sh('qemu-img', 'convert', '-O', 'qcow2', str(d / 'base.raw'), str(d / 'base.qcow2'))
    sh('rm', '-r', str(root), str(d / 'base.raw'))


def revisions(d, base, cand):
    """Two commits of the invented cart service and their archives."""
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.com', GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.com')
    r = tempfile.mkdtemp(dir=d)
    git = lambda *a: subprocess.run(('git', '-C', r) + a, check=True, capture_output=True, env=env).stdout.decode().strip()
    git('init', '-q')
    shas = []
    for n, f in enumerate((base, cand)):
        Path(r, 'cart').mkdir(exist_ok=True)
        Path(r, 'cart', 'app.py').write_text((WEB / 'lab_fixtures' / 'cart' / f).read_text())
        Path(r, 'README.md').write_text('revision %d\n' % n)
        git('add', '-A'); git('commit', '-qm', 'r%d' % n)
        shas.append(git('rev-parse', 'HEAD'))
    return shas[0], shas[1], {'base': A.from_git(r, shas[0]), 'candidate': A.from_git(r, shas[1])}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dir', default='/var/tmp/lab-gate')
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    d = Path(a.dir)
    d.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    machine(d)
    print('the system image is ready (%.0f s)%s' % (time.time() - t0, '' if os.access('/dev/kvm', os.W_OK) else '; no /dev/kvm, so every machine is slow'), flush=True)
    vms = Path(tempfile.mkdtemp(prefix='vms-', dir=d))
    for f in ('vmlinuz', 'base.qcow2'):
        os.link(d / f, vms / f)
    cloud = C.Cloud(vms=str(vms))
    http, state, stop = C.server(cloud), vms / 'state', threading.Event()
    try:
        state.mkdir(mode=0o700)
        (state / 'token').write_text(C.TOKEN)
        (state / 'pool.json').write_text(json.dumps({'api': 'http://127.0.0.1:%d' % http.server_port}))
        pool = P.Pool(str(state))
        P.setup(pool, 'nyc3', '203.0.113.9')
        img = P.build_image(pool)
        say(img['built'] and not cloud.alive(), 'an image is built and its machine destroyed', img['digest'])
        sock = str(vms / 'pool.sock')
        threading.Thread(target=P.serve, args=(pool, sock, stop), daemon=True).start()
        while not os.path.exists(sock):
            time.sleep(0.1)
        svc = S.LabService(str(vms / 'labs.sqlite3'), S.PoolProvider(sock, paid=True, pool_name='gate'), allow_paid=True)
        r = svc.smoke(img['digest'])
        say(r['status'] == 'passed', 'the smoke protocol', json.dumps(r['checks']) + ' '.join(r['notes']))

        # one known case, on the base and the candidate
        cart = WEB / 'lab_cart'
        lab = L.load((cart / 'LAB.md').read_text(), json.loads((cart / 'catalog.json').read_text()))
        lease = svc.allocate
        svc.allocate = lambda *x, **k: lease(*x[:7], reservation='gate')
        base, cand, arch = revisions(vms, 'faulty.py', 'fixed.py')
        envs, grades = G.run_and_grade(svc, 'cart', lab['resolved'], lab['digest'], 'lost-ack', base, cand, arch, 1)
        got = {t: e['status'] for t, e in envs.items()}
        say(got == {'base': 'failed', 'candidate': 'passed'}, 'the faulty cart fails and the fixed one passes', json.dumps(got) + ' '.join(sum((e['reasons'] for e in envs.values()), [])))
        say(all(e['cleanup'] == 'done' for e in envs.values()) and not cloud.alive(), 'both labs are gone')

        # L02A: the same case as a replay whose worker is lost in the middle, with two labs open
        rep = S.Replays(svc, G.replay_grader(svc))
        ask = lambda r: r.enqueue('cart', 'gate', lab['resolved'], lab['digest'], 'lost-ack', base, cand, arch, reservation='gate')
        rid = ask(rep)['id']
        try:
            rep.work(rid, 'worker-1', _crash='run-base')
        except S._Crash:
            pass
        say(len(cloud.alive()) == 2 and not ask(rep)['new'], 'a replay is asked for once; its worker is lost with two labs open')
        svc2 = S.LabService(str(vms / 'labs.sqlite3'), S.PoolProvider(sock, paid=True, pool_name='gate'), now=lambda: time.time() + 3600, allow_paid=True)
        rep2 = S.Replays(svc2, G.replay_grader(svc2))      # another process, once the lost worker's lease is over
        r = rep2.work(rid, 'worker-2')
        g = ((r['result'] or {}).get('graded') or {}).get('grades') or {}
        say(r['state'] == 'done' and {t: x['status'] for t, x in g.items()} == got and
            {t: x['outcome_digest'] for t, x in g.items()} == {t: x['outcome_digest'] for t, x in grades.items()},
            'the next worker settles its labs and finishes: the same outcome', '%s %s, tries %s' % (r['state'], r['reason'] or '', [t['outcome'] for t in r['history']]))
        say(rep2.usage(rid)['labs'] == 4 and not rep2.usage(rid)['open'] and not cloud.alive(), 'all four labs are accounted for and gone')

        # code that means harm
        req = {'image': img['digest'], 'limits': {'cpu': 1, 'memory_mb': 512, 'disk_mb': 192, 'minutes': 10}, 'network': 'none', 'labels': {}}
        lab_id = pool.provision('pxlab-hostile', req)['lab_id']
        h = pool.health(lab_id)
        say(S.attest(h, {'network': 'none'}, req['limits']) == [], 'a lab says what it has', json.dumps({k: h.get(k) for k in ('limits', 'virt', 'problems')}))
        _, row, ip = pool._open(lab_id)
        inside = lambda code, seconds, limits=req['limits']: json.loads(pool._ssh(row, ip, 'python3 -I -c "import sys; sys.path.insert(0, \'/opt/pxlab\'); import guest, json; '
                                                                                  'a = json.load(sys.stdin); r = guest.in_sandbox([sys.executable, \'-I\', \'-c\', a[0]], a[2], a[1]); '
                                                                                  'print(json.dumps([r[0], r[1], r[2], r[3].decode(), r[4].decode()[-300:]]))"', json.dumps([code, seconds, limits]).encode(), seconds + 90).stdout.decode())
        code, late, took, out, err = inside(HOSTILE, 120)
        try:
            did = json.loads(out)
        except ValueError:
            did = {}
        say(bool(did), 'the hostile program ran to its end', '' if did else '%s %s %s' % (code, late, err))
        for name, v in did.items():
            if name == 'processes':
                say(isinstance(v, int) and v < 256, 'it cannot start processes without end', v)
            elif name == 'disk MB':
                say(isinstance(v, int) and v <= 192, 'it cannot fill the disk', '%s MB' % v)
            elif name == 'tmp MB':
                say(isinstance(v, int) and v <= 64, 'it cannot fill /tmp', '%s MB' % v)
            else:
                say(str(v).startswith('no'), 'it cannot: ' + name, v)
        code, late, took, out, err = inside('x = bytearray(900 * 1024 * 1024); print("HAD IT")', 60)
        say('HAD IT' not in out and code != 0, 'it cannot take more memory than its limit', 'exit %s' % code)
        code, late, took, out, err = inside('import os, time\nif os.fork() == 0: os.setsid()\ntime.sleep(100)', 4)
        say(late and took < 40, 'it ends when its time is up', '%.0f s' % took)
        left = pool._ssh(row, ip, 'ps -o pid= -u lab | wc -l').stdout.decode().strip()
        say(left == '0', 'nothing of it stays behind', left)
        arts = pool.collect(lab_id)
        say(arts == [], 'a link, a pipe and a folder in the place of results are not taken', json.dumps(arts)[:80])

        # the machine is forgotten, and the adapter's own clock ends it
        pool.cfg['max_minutes'] = 0.01
        did = pool.reap()
        say(did == ['pxlab-hostile'] and not cloud.alive(), 'a forgotten lab is ended by the adapter\'s own clock', did)
        say(svc.allocations(S.ACTIVE + ('quarantined',)) == [] and svc.alerts() == [], 'no lab is open and there is no alert')
        print('spent (at DigitalOcean\'s price): $%.2f for %d machines' % (pool.spent(), len(pool.rows())))
    finally:
        stop.set()
        cloud.close()
        http.shutdown()
        if not a.keep:
            subprocess.run(['rm', '-r', str(vms)])
    print('%s in %.0f s' % ('FAILED: ' + '; '.join(FAILED) if FAILED else 'LAB GATE PASSED', time.time() - t0))
    return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
