"""The program inside a lab (X-LAB stage 1, Dec 28 2026). It is part of the lab image, at /opt/pxlab/guest.py, and runs as root in a
disposable virtual machine that exists for one case. The pool adapter calls it over SSH, one operation per call: JSON in, JSON out.

    python3 -I /opt/pxlab/guest.py health | run | collect | seal      (probe is for its own use, inside the sandbox)

The code under test never runs as root and never outside the sandbox below: a user without rights, no network but loopback, no other
process in sight, the source read-only, one writable folder of a limited size, and limits on processor, memory, processes and time.
What health() reports is measured from inside that sandbox, not copied from the request. Standard library only.
"""
import base64
import hashlib
import io
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
IMAGE = os.path.join(HERE, 'image.json')
STATE = '/var/lib/pxlab'
LAB = '/lab'                                   # a file system of its own: the requested disk is all that the code under test has
SRC, OUT, JOB = LAB + '/src', LAB + '/out', LAB + '/job'
USER = 'lab'
ARTIFACT_MAX = 24 * 1024 * 1024
MAX_IN = 128 * 1024 * 1024
OUTSIDE = (('1.1.1.1', 443), ('8.8.8.8', 53))


def canon(v):
    return json.dumps(v, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def driver_digest(folder, files):
    """The digest the catalog has for a driver (lab_cart/make_catalog.py): names and contents, in order."""
    h = hashlib.sha256()
    for name in files:
        with open(os.path.join(folder, name), 'rb') as f:
            h.update(name.encode() + b'\0' + f.read() + b'\0')
    return 'sha256:' + h.hexdigest()


def manifest_of(folder, wanted):
    """The manifest of what is really here, built like the one the image was made from."""
    m = json.loads(canon(wanted))
    m['runner'] = sha(os.path.join(folder, 'guest.py'))
    for name, d in m['drivers'].items():
        d['digest'] = driver_digest(os.path.join(folder, 'drivers', name), d['files'])
    return m


def image():
    with open(IMAGE) as f:
        wanted = json.load(f)
    digest = lambda m: 'sha256:' + hashlib.sha256(canon(m).encode()).hexdigest()
    try:
        real = digest(manifest_of(HERE, wanted))
    except OSError:
        real = None
    return wanted, digest(wanted), real


def sh(argv, timeout=60, **kw):
    return subprocess.run(argv, capture_output=True, timeout=timeout, **kw)


def read(path, default=''):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return default


# ------------------------------------------------------------------------------------------------------------- the sandbox
def prepare(limits):
    """The lab's own file system, once: a file of the requested size, mounted at /lab."""
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    if os.path.ismount(LAB):
        return
    img = os.path.join(STATE, 'lab.img')
    with open(img, 'wb') as f:
        f.truncate(int(limits['disk_mb']) * 1024 * 1024)
    for argv in (['mkfs.ext4', '-q', '-F', '-m', '0', img], ['mount', '-o', 'loop,nodev,nosuid', img, LAB]):
        os.makedirs(LAB, exist_ok=True)
        r = sh(argv, 120)
        if r.returncode != 0:
            raise RuntimeError('%s failed: %s' % (argv[0], r.stderr.decode(errors='replace').strip()[-200:]))
    for d in (SRC, OUT, JOB):
        os.makedirs(d, exist_ok=True)
        os.chmod(d, 0o755)
    shutil.chown(OUT, USER, USER)
    os.chmod(OUT, 0o700)
    with open(os.path.join(STATE, 'limits.json'), 'w') as f:
        json.dump(limits, f)


def sandbox(argv, limits, seconds, cwd=OUT):
    """The systemd-run line for one command under the lab's limits. Every property here is a wall; test_lab_guest names each one."""
    props = ['User=' + USER, 'Group=' + USER, 'WorkingDirectory=' + cwd, 'UMask=0077',
             'PrivateNetwork=yes', 'RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6',
             'ProtectSystem=strict', 'ReadWritePaths=' + OUT, 'ProtectHome=yes', 'InaccessiblePaths=-/var/lib/cloud -' + STATE + ' -/etc/ssh -/run/cloud-init',
             'TemporaryFileSystem=/tmp:rw,size=64m,mode=1777,nosuid,nodev /var/tmp:rw,size=16m,mode=1777,nosuid,nodev /dev/shm:rw,size=64m,mode=1777,nosuid,nodev',
             'PrivateDevices=yes', 'ProtectKernelTunables=yes', 'ProtectKernelModules=yes', 'ProtectKernelLogs=yes', 'ProtectControlGroups=yes',
             'ProtectClock=yes', 'ProtectHostname=yes', 'ProtectProc=invisible',
             'NoNewPrivileges=yes', 'CapabilityBoundingSet=', 'AmbientCapabilities=', 'RestrictSUIDSGID=yes', 'RestrictNamespaces=yes',
             'RestrictRealtime=yes', 'LockPersonality=yes', 'KeyringMode=private', 'SystemCallArchitectures=native',
             'SystemCallFilter=@system-service', 'SystemCallErrorNumber=EPERM',
             'MemoryMax=%dM' % int(limits['memory_mb']), 'MemorySwapMax=0', 'CPUQuota=%d%%' % int(float(limits['cpu']) * 100), 'TasksMax=256',
             'LimitCORE=0', 'LimitNOFILE=4096', 'RuntimeMaxSec=%d' % max(1, int(seconds)), 'KillMode=control-group', 'TimeoutStopSec=5', 'CollectMode=inactive-or-failed']
    out = ['systemd-run', '--quiet', '--wait', '--pipe', '--service-type=exec', '--unit=pxlab-%d-%d' % (os.getpid(), time.monotonic_ns())]
    for p in props:
        out += ['-p', p]
    return out + ['--'] + argv


def in_sandbox(argv, limits, seconds):
    """Run it. -> (exit, timed out, seconds, stdout bytes, stderr bytes)"""
    t0 = time.monotonic()
    try:
        r = sh(sandbox(argv, limits, seconds), timeout=seconds + 40)
        code, out, err = r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired as e:                    # systemd itself did not come back
        code, out, err = 124, e.stdout or b'', e.stderr or b''
    took = time.monotonic() - t0
    return code, code != 0 and took >= seconds, round(took, 2), out, err


def reach(where, timeout=2.0):
    """Can this process open a connection to the outside?"""
    for host, port in where:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def probe():
    """What the code under test can see and use, asked from its own place in the sandbox."""
    me = {'uid': os.getuid(), 'env_names': sorted(os.environ), 'interfaces': sorted(l.split(':')[0].strip() for l in read('/proc/net/dev').splitlines()[2:] if ':' in l)}
    files = []
    for home in {'/root', '/home', os.path.expanduser('~'), os.environ.get('HOME') or '/'}:
        if home in ('/', ''):
            continue
        for root, dirs, names in os.walk(home):               # a folder it may not open has no files for it
            files += [os.path.relpath(os.path.join(root, n), home) for n in names]
            if len(files) > 200:
                break
    me['home_files'] = sorted(files)[:200]
    me['reaches_outside'] = reach(OUTSIDE, 1.0)
    cg = '/sys/fs/cgroup' + next((l.split('::', 1)[1] for l in read('/proc/self/cgroup').splitlines() if l.startswith('0::')), '')
    quota = read(cg + '/cpu.max', 'max 100000').split()
    cpus = len(os.sched_getaffinity(0))
    me['cpu'] = min(cpus, round(int(quota[0]) / int(quota[1]), 2)) if quota and quota[0] != 'max' else cpus
    total = int(re.search(r'MemTotal:\s+(\d+)', read('/proc/meminfo', 'MemTotal: 0')).group(1)) // 1024
    most = read(cg + '/memory.max', 'max').strip()
    me['memory_mb'] = min(total, int(most) // 1048576) if most.isdigit() else total
    v = os.statvfs(OUT)
    me['disk_mb'] = v.f_blocks * v.f_frsize // 1048576
    writable = []
    for d in ('/', '/etc', '/opt', '/opt/pxlab', '/usr', '/var', '/var/lib', '/lab', SRC, JOB, '/root', '/home', '/run', '/boot'):
        p = os.path.join(d, '.pxlab-probe')
        try:
            with open(p, 'w'):
                pass
            os.remove(p)
            writable.append(d)
        except OSError:
            continue
    me['writable'] = writable
    me['others'] = sorted({p for p in os.listdir('/proc') if p.isdigit() and int(p) != os.getpid()})[:20]
    print(json.dumps(me))


# ------------------------------------------------------------------------------------------------------------- operations
def health(a):
    limits = a['limits']
    wanted, digest, real = image()
    virt = sh(['systemd-detect-virt', '--vm']).stdout.decode().strip()
    box = sh(['systemd-detect-virt', '--container']).stdout.decode().strip()
    out = {'state': 'ready', 'isolation': 'vm' if virt not in ('', 'none') and box in ('', 'none') else 'none', 'virt': virt, 'image': real, 'image_sealed': digest,
           'boot_id': read('/proc/sys/kernel/random/boot_id').strip(), 'fresh': not os.path.exists(os.path.join(STATE, 'used')), 'runner': False,
           'os': dict(l.split('=', 1) for l in read('/etc/os-release').splitlines() if '=' in l).get('PRETTY_NAME', '').strip('"'),
           'kernel': os.uname().release, 'python': sys.version.split()[0], 'problems': []}
    prepare(limits)
    code, late, _, text, err = in_sandbox([sys.executable, '-I', os.path.join(HERE, 'guest.py'), 'probe'], limits, 30)
    try:
        me = json.loads(text.decode())
    except ValueError:
        out['problems'].append('the sandbox did not start (exit %s): %s' % (code, err.decode(errors='replace').strip()[-300:]))
        out.update(network='unknown', limits={}, env_names=None, home_files=None)
        return out
    out.update(limits={k: me[k] for k in ('cpu', 'memory_mb', 'disk_mb')}, env_names=me['env_names'], home_files=me['home_files'])
    out['vm_reaches_outside'] = reach(OUTSIDE)                # the second wall: the pool's firewall, around the whole machine
    if me['uid'] == 0:
        out['problems'].append('the code under test would run as root')
    if me['writable']:
        out['problems'].append('it can write in %s' % ', '.join(me['writable']))
    if me['others']:
        out['problems'].append('it sees other processes')
    if me['interfaces'] != ['lo'] or me['reaches_outside']:
        out['problems'].append('it has a network: %s' % ', '.join(me['interfaces']))
    if out['vm_reaches_outside']:
        out['problems'].append('the machine itself reaches the internet')
    if real != digest:
        out['problems'].append('the image is not the one that was sealed')
    out['network'] = 'none' if me['interfaces'] == ['lo'] and not me['reaches_outside'] and not out['vm_reaches_outside'] else 'open'
    out['runner'] = not out['problems']
    return out


def unpack(src):
    data = base64.b64decode(src['data_b64'], validate=True)
    if src.get('format') != 'tar' or len(data) != src.get('bytes') or hashlib.sha256(data).hexdigest() != src.get('sha256'):
        raise ValueError('the source archive is not the one that was announced')
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as t:
        for m in t.getmembers():
            if m.issym() or m.islnk() or m.isdev():
                raise ValueError('the source archive holds a link or a device')
        t.extractall(SRC, filter='data')
    for root, dirs, files in os.walk(SRC):
        os.chown(root, 0, 0)
        os.chmod(root, 0o555)
        for n in files:
            p = os.path.join(root, n)
            os.chown(p, 0, 0)
            os.chmod(p, 0o555 if os.stat(p).st_mode & 0o100 else 0o444)


def run(a):
    with open(os.path.join(STATE, 'limits.json')) as f:
        limits = json.load(f)
    used = os.path.join(STATE, 'used')
    if os.path.exists(used):
        raise ValueError('this lab has already run something; a lab runs one case')
    with open(used, 'w') as f:                                # before anything else: whatever happens now, it is not fresh any more
        f.write(str(time.time()))
    if a.get('smoke') == 'write-marker':
        code, late, took, _, _ = in_sandbox(['/bin/sh', '-c', 'echo marker > %s/marker' % OUT], limits, 20)
        return {'exit': code, 'timed_out': late, 'seconds': took}
    wanted, digest, real = image()
    drv = a.get('driver') or {}
    have = wanted['drivers'].get(drv.get('id'))
    if real != digest or have is None or drv.get('digest') != have['digest']:
        raise ValueError('the driver %s is not in this image as the plan has it' % drv.get('id'))
    if a.get('env'):
        raise ValueError('a job brings no environment')
    unpack(a['source'])
    fix = os.path.join(JOB, 'fixtures')
    os.makedirs(fix, exist_ok=True)
    for name, b64 in (a.get('fixtures') or {}).items():
        if not re.match(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$', name):
            raise ValueError('a fixture has a plain name')
        with open(os.path.join(fix, name), 'wb') as f:
            f.write(base64.b64decode(b64, validate=True))
    with open(os.path.join(JOB, 'job.json'), 'w') as f:
        json.dump({k: v for k, v in a.items() if k != 'source'}, f)
    os.chmod(os.path.join(JOB, 'job.json'), 0o444)
    seconds = max(1, min(int(a.get('timeout_s') or 600), 3600))
    entry = os.path.join(HERE, 'drivers', drv['id'], have['entry'])
    code, late, took, _, err = in_sandbox([sys.executable, '-I', '-B', entry, os.path.join(JOB, 'job.json'), SRC, OUT], limits, seconds)
    return {'exit': int(code), 'timed_out': bool(late), 'seconds': took, 'stderr': err.decode(errors='replace')[-600:]}


def collect(_a):
    """The driver's named results. The folder belongs to the code under test, so nothing in it is followed or trusted: a link, a pipe
    or a file over the limit is left out and named."""
    wanted, _, _ = image()
    out, left, total = [], [], 0
    for d in wanted['drivers'].values():
        for name, kind in d['artifacts']:
            try:
                fd = os.open(os.path.join(OUT, name), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            except OSError:
                left.append(name)
                continue
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or total + st.st_size > ARTIFACT_MAX:
                os.close(fd)
                left.append(name)
                continue
            with os.fdopen(fd, 'rb') as f:
                data = f.read(ARTIFACT_MAX - total + 1)
            total += len(data)
            out.append({'kind': kind, 'name': name, 'data_b64': base64.b64encode(data).decode()})
    if left:
        print('left out: %s' % ', '.join(left), file=sys.stderr)
    return out


def seal(a):
    """Make this machine the image: the user, no services that wake up by themselves, nothing left of the machine it was made on."""
    if sh(['id', USER]).returncode != 0:
        r = sh(['useradd', '--system', '--no-create-home', '--home-dir', '/nonexistent', '--shell', '/usr/sbin/nologin', USER])
        if r.returncode != 0:
            raise RuntimeError('useradd: %s' % r.stderr.decode(errors='replace')[-200:])
    os.makedirs(LAB, exist_ok=True)
    for unit in ('apt-daily.timer', 'apt-daily-upgrade.timer', 'unattended-upgrades.service', 'motd-news.timer', 'man-db.timer', 'fwupd-refresh.timer',
                 'droplet-agent.service', 'snapd.service', 'snapd.socket', 'snapd.seeded.service', 'multipathd.service', 'update-notifier-download.timer'):
        sh(['systemctl', 'mask', '--now', unit])
    wanted, digest, real = image()
    if real != digest:
        raise RuntimeError('the files here are not those of the manifest')
    if a.get('image') and a['image'] != digest:
        raise RuntimeError('this is image %s, not %s' % (digest, a['image']))
    for root, dirs, files in os.walk(HERE):
        os.chown(root, 0, 0)
        os.chmod(root, 0o755)
        for n in files:
            os.chown(os.path.join(root, n), 0, 0)
            os.chmod(os.path.join(root, n), 0o644)
    if a.get('clean', True):
        sh(['cloud-init', 'clean', '--logs', '--machine-id'])
        for p in ('/root/.ssh/authorized_keys', '/root/.bash_history'):
            if os.path.exists(p):
                os.remove(p)
        for n in os.listdir('/etc/ssh'):
            if n.startswith('ssh_host_'):
                os.remove(os.path.join('/etc/ssh', n))
        shutil.rmtree(STATE, ignore_errors=True)
    sh(['sync'])
    if a.get('off'):                                          # the key that let the builder in is gone by now, so the machine ends itself
        sh(['systemd-run', '--quiet', '--on-active=3', 'systemctl', 'poweroff'])
    return {'image': digest, 'os': read('/etc/os-release')[:400], 'kernel': os.uname().release, 'python': sys.version.split()[0]}


def main(argv):
    ops = {'health': health, 'run': run, 'collect': collect, 'seal': seal}
    if len(argv) == 2 and argv[1] == 'probe':
        probe()
        return 0
    if len(argv) != 2 or argv[1] not in ops:
        print('usage: guest.py health|run|collect|seal  (JSON on stdin)', file=sys.stderr)
        return 2
    raw = sys.stdin.buffer.read(MAX_IN + 1)
    try:
        if len(raw) > MAX_IN:
            raise ValueError('the request is too big')
        reply = {'ok': True, 'result': ops[argv[1]](json.loads(raw.decode() or '{}'))}
    except Exception as e:  # noqa: BLE001 — the adapter gets a reason, never a stack trace to guess from
        reply = {'ok': False, 'error': '%s: %s' % (type(e).__name__, str(e)[:400])}
    print(json.dumps(reply))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
