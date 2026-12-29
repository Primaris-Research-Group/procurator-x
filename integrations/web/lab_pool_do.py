#!/usr/bin/env python3
"""The lab pool on DigitalOcean (X-LAB stage 1, Dec 28 2026): the operator's adapter that docs/disposable-labs.md asks for.

One lab is one droplet, made from the lab image's snapshot for one case and destroyed after it. lab_service.py talks to this program over
a Unix socket (the seven operations of the pool protocol) and never sees the token. Standard library only; `ssh` and `ssh-keygen` are the
only programs it runs.

    lab_pool_do.py setup --region nyc3 [--controller-ip IP]   the ssh key, the firewall and the machine size, once
    lab_pool_do.py build-image [TEMPLATE]                     the image of a template, as a snapshot
    lab_pool_do.py serve                                      the adapter (a systemd service)
    lab_pool_do.py status | cost | destroy-all                what is open, what it cost, and the emergency stop

What it can and cannot do, whoever asks:
  - It touches only machines that carry its tag and a name it gives (pxlab-, pxbuild-). It refuses to be set up in a DigitalOcean team
    that holds any other machine, so its token cannot reach one.
  - It opens at most `max_labs` labs, spends at most `usd_per_day`, and destroys every machine of its own older than `max_minutes`, on its
    own clock, also when nobody asks any more.
  - Labs have no way out: the firewall lets only this controller in, over ssh, and nothing out. The program in the lab checks that.
  - Each lab gets a new ssh host key, sent with the order, so the adapter knows that it speaks to the machine it ordered.
"""
import argparse
import fcntl
import json
import os
import re
import secrets
import socket
import struct
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

TAG = 'procurator-x-lab'
LAB, BUILD = 'pxlab-', 'pxbuild-'
KEY = re.compile(r'^pxlab-[a-z0-9-]{1,48}$')
DEFAULTS = {'api': 'https://api.digitalocean.com', 'max_labs': 2, 'max_minutes': 60, 'usd_per_day': 5.0, 'ready_s': 300, 'poll_s': 3.0}
MAX_REQUEST = 100 * 1024 * 1024
MAX_CALLERS = 8                                        # requests answered at once; one more is told to come back
GUEST = 'python3 -I /opt/pxlab/guest.py '


class PoolError(RuntimeError):
    pass


class Gone(PoolError):
    pass


def log(*a):
    print(time.strftime('%Y-%m-%d %H:%M:%S'), *a, file=sys.stderr, flush=True)


# ------------------------------------------------------------------------------------------------------------- DigitalOcean
class Cloud:
    """The few calls this program makes. The token is read from its file for each call and is in no message or log."""

    def __init__(self, base, token_file, sleep=time.sleep):
        self.base, self.token_file, self.sleep = base.rstrip('/'), token_file, sleep

    def _token(self):
        try:
            with open(self.token_file) as f:
                t = f.read().strip()
        except OSError:
            t = ''
        if not t:
            raise PoolError('No DigitalOcean token in %s.' % self.token_file)
        return t

    def call(self, method, path, body=None, missing_ok=False):
        """The reply as an object, None for a 404 when missing_ok. A read or a delete is tried again; an order never is, because a lost
        answer to an order can mean that the machine exists (provision looks for it by name instead)."""
        tries, busy, n = 1 if method == 'POST' else 4, 0, -1
        while n + 1 < tries:
            n += 1
            req = urllib.request.Request(self.base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                         headers={'Authorization': 'Bearer ' + self._token(), 'Content-Type': 'application/json'})
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    raw = r.read()
                return json.loads(raw.decode()) if raw.strip() else {}
            except urllib.error.HTTPError as e:
                if e.code == 404 and missing_ok:
                    return None
                try:
                    said = json.loads(e.read().decode()).get('message') or ''
                except (ValueError, AttributeError, OSError):
                    said = ''
                if e.code == 429 and busy < 4:                 # too many calls: nothing was taken, so an order may wait and go again too
                    self.sleep(5 * 2 ** busy)
                    busy, n = busy + 1, n - 1
                    continue
                if e.code >= 500 and n + 1 < tries:
                    self.sleep(2 ** n)
                    continue
                raise PoolError('DigitalOcean answered %d to %s %s: %s' % (e.code, method, path.split('?')[0], str(said)[:200]))
            except (urllib.error.URLError, OSError, ValueError) as e:
                if n + 1 < tries:
                    self.sleep(2 ** n)
                    continue
                raise PoolError('DigitalOcean could not be reached (%s %s): %s' % (method, path.split('?')[0], str(getattr(e, 'reason', e))[:200]))
        raise PoolError('DigitalOcean did not take %s %s.' % (method, path.split('?')[0]))

    def pages(self, path, key):
        out, page = [], 1
        while True:
            r = self.call('GET', '%s%sper_page=200&page=%d' % (path, '&' if '?' in path else '?', page))
            rows = r.get(key) or []
            out += rows
            if len(rows) < 200 or page >= 50:
                return out
            page += 1

    def droplets(self):
        return self.pages('/v2/droplets?tag_name=' + TAG, 'droplets')


def public_ip(d):
    return next((n['ip_address'] for n in ((d.get('networks') or {}).get('v4') or []) if n.get('type') == 'public'), None)


# ------------------------------------------------------------------------------------------------------------- the pool
class Pool:
    SCHEMA = '''CREATE TABLE IF NOT EXISTS machines (name TEXT PRIMARY KEY, lab_id TEXT, ordered REAL NOT NULL, gone REAL, price REAL NOT NULL,
                request TEXT NOT NULL, host_key TEXT NOT NULL, why TEXT);'''

    def __init__(self, state, cloud=None, now=time.time, sleep=time.sleep):
        self.state, self.now, self.sleep = state, now, sleep
        os.makedirs(state, mode=0o700, exist_ok=True)
        self.cfg = dict(DEFAULTS)
        try:
            with open(os.path.join(state, 'pool.json')) as f:
                self.cfg.update(json.load(f))
        except OSError:
            pass
        self.cloud = cloud or Cloud(self.cfg['api'], os.path.join(state, 'token'), sleep)
        self.lock = threading.RLock()                          # orders and destroys, one at a time; waiting for a machine is outside it
        with self._db() as db:
            db.executescript(self.SCHEMA)

    def _db(self):
        db = sqlite3.connect(os.path.join(self.state, 'machines.sqlite3'), timeout=30)
        db.row_factory = sqlite3.Row
        return db

    def save(self, **kv):
        self.cfg.update(kv)
        p = os.path.join(self.state, 'pool.json')
        with open(p + '.new', 'w') as f:
            json.dump({k: v for k, v in self.cfg.items() if DEFAULTS.get(k) != v}, f, indent=1, sort_keys=True)
        os.chmod(p + '.new', 0o600)
        os.replace(p + '.new', p)

    def rows(self, where='1', args=()):
        with self._db() as db:
            return [dict(r) for r in db.execute('SELECT * FROM machines WHERE %s ORDER BY ordered' % where, args)]

    def _set(self, name, **kv):
        with self._db() as db:
            db.execute('UPDATE machines SET %s WHERE name=?' % ', '.join('%s=?' % k for k in kv), list(kv.values()) + [name])

    # --- money --------------------------------------------------------------------------------------------------------------
    @staticmethod
    def price_of(seconds, hourly):
        """Billed by the second, at least a minute and at least one cent (DigitalOcean, since Jan 1 2026)."""
        return max(0.01, max(60.0, seconds) * hourly / 3600.0)

    def spent(self, day=None):
        """Dollars of the machines ordered on that UTC day, the open ones up to now."""
        t = self.now()
        day = day or time.strftime('%Y-%m-%d', time.gmtime(t))
        return sum(self.price_of((r['gone'] or t) - r['ordered'], r['price']) for r in self.rows() if time.strftime('%Y-%m-%d', time.gmtime(r['ordered'])) == day)

    def may_order(self, price, kind=LAB):
        """The limits, before an order: how many labs are open, and what today could cost if every open machine and this one stayed to the last minute."""
        open_ = self.rows('gone IS NULL')
        live = [r for r in open_ if r['name'].startswith(LAB)]
        if kind == LAB and len(live) >= int(self.cfg['max_labs']):
            raise PoolError('%d labs are open, the most this pool allows' % len(live))
        full, today = 60 * float(self.cfg['max_minutes']), time.strftime('%Y-%m-%d', time.gmtime(self.now()))
        most = self.price_of(full, price)
        closed = sum(self.price_of(r['gone'] - r['ordered'], r['price']) for r in self.rows('gone IS NOT NULL') if time.strftime('%Y-%m-%d', time.gmtime(r['ordered'])) == today)
        if closed + sum(self.price_of(full, r['price']) for r in open_) + most > float(self.cfg['usd_per_day']):
            raise PoolError('the daily limit of $%.2f: $%.2f are spent today (UTC) and another lab could cost $%.2f' % (float(self.cfg['usd_per_day']), self.spent(), most))

    # --- the machine ---------------------------------------------------------------------------------------------------------
    def _need(self, *keys):
        missing = [k for k in keys if not self.cfg.get(k)]
        if missing:
            raise PoolError('the pool is not set up (%s): run lab_pool_do.py setup' % ', '.join(missing))

    def ours(self, name):
        """This pool's machines of that name, as the cloud has them now."""
        return [d for d in self.cloud.droplets() if d.get('name') == name and TAG in (d.get('tags') or [])]

    def _host_key(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'k')
            subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', 'lab', '-f', p], check=True, capture_output=True, stdin=subprocess.DEVNULL)
            with open(p) as f, open(p + '.pub') as g:
                return f.read(), ' '.join(g.read().split()[:2])

    def _order(self, name, image, request):
        """Write it down, then order it. A machine whose answer was lost is found by its name, never ordered twice."""
        private, public = self._host_key()
        user_data = '#cloud-config\n' + json.dumps({'ssh_deletekeys': True, 'ssh_genkeytypes': [], 'ssh_keys': {'ed25519_private': private, 'ed25519_public': public},
                                                   'disable_root': False, 'ssh_pwauth': False, 'package_update': False, 'package_upgrade': False})
        with self._db() as db:
            db.execute('INSERT INTO machines (name, lab_id, ordered, gone, price, request, host_key, why) VALUES (?,?,?,?,?,?,?,?)',
                       (name, None, self.now(), None, float(self.cfg['price_hourly']), json.dumps(request, sort_keys=True), public, None))
        try:
            d = self.cloud.call('POST', '/v2/droplets', {'name': name, 'region': self.cfg['region'], 'size': self.cfg['size'], 'image': image,
                                                         'ssh_keys': [self.cfg['ssh_key_id']], 'tags': [TAG], 'user_data': user_data, 'ipv6': False,
                                                         'monitoring': False, 'with_droplet_agent': False})['droplet']
        except PoolError as e:
            self.sleep(2)
            found = self.ours(name)
            if not found:
                log('no machine for %s: %s' % (name, e))
                with self._db() as db:                         # nothing was made, nothing is billed
                    db.execute('DELETE FROM machines WHERE name=?', (name,))
                raise
            d = found[0]
        self._set(name, lab_id=str(d['id']))
        log('ordered %s (%s) from image %s' % (name, d['id'], image))
        return str(d['id'])

    def _ssh(self, row, ip, command, data=b'', timeout=60):
        known = os.path.join(self.state, 'known-%s' % row['name'])
        with open(known, 'w') as f:
            f.write('%s %s\n' % (row['name'], row['host_key']))
        argv = ['ssh', '-F', '/dev/null', '-T', '-i', os.path.join(self.state, 'id_ed25519'), '-o', 'IdentitiesOnly=yes', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
                '-o', 'UserKnownHostsFile=' + known, '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'HostKeyAlias=' + row['name'], '-o', 'ConnectTimeout=10', '-o', 'ServerAliveInterval=15',
                '-o', 'ServerAliveCountMax=8', '-o', 'LogLevel=ERROR', '-o', 'ForwardAgent=no', '-o', 'ClearAllForwardings=yes', '-p', str(self.cfg.get('ssh_port') or 22), 'root@' + ip, command]
        try:
            return subprocess.run(argv, input=data, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise PoolError('the lab did not answer within %d s' % timeout)

    def _guest(self, row, ip, op, args, timeout=90):
        r = self._ssh(row, ip, GUEST + op, json.dumps(args).encode(), timeout)
        try:
            v = json.loads(r.stdout.decode().strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise PoolError('the lab gave no answer to %s (exit %s): %s' % (op, r.returncode, r.stderr.decode(errors='replace').strip()[-200:]))
        if not v.get('ok'):
            raise PoolError('the lab refused %s: %s' % (op, str(v.get('error'))[:300]))
        return v['result']

    def _wait_up(self, row, lab_id, ask, seconds):
        """Until the machine is active and answers `ask` (a guest operation, or a plain command)."""
        end, last = self.now() + seconds, 'it is still starting'
        while self.now() < end:
            d = (self.cloud.call('GET', '/v2/droplets/' + lab_id, missing_ok=True) or {}).get('droplet')
            if d is None:
                raise PoolError('the machine is gone')
            if d.get('status') == 'off':                       # it started and stopped: whatever answered before is not what is wrong now
                last = 'the machine is switched off'
            ip = public_ip(d)
            if d.get('status') == 'active' and ip:
                try:
                    r = self._ssh(row, ip, 'true', timeout=20)
                    if r.returncode == 0:
                        return ip, ask(ip) if ask else None
                    last = r.stderr.decode(errors='replace').strip()[-160:] or 'ssh ended with %d' % r.returncode
                except PoolError as e:
                    last = str(e)
            self.sleep(float(self.cfg['poll_s']))
        raise PoolError('not ready after %d s: %s' % (seconds, last))

    # --- the protocol --------------------------------------------------------------------------------------------------------
    def provision(self, key, request):
        self._need('region', 'size', 'price_hourly', 'ssh_key_id', 'firewall_id')
        if not KEY.match(str(key)):
            raise PoolError('a lab key is pxlab- and lower-case letters, digits or dashes')
        lim = request.get('limits') if isinstance(request, dict) else None
        if not isinstance(lim, dict) or not all(isinstance(lim.get(k), (int, float)) and not isinstance(lim.get(k), bool) and lim[k] > 0 for k in ('cpu', 'memory_mb', 'disk_mb')):
            raise PoolError('a request names its limits: cpu, memory_mb, disk_mb')
        if request.get('network') not in ('none', 'fixture-only'):
            raise PoolError('this pool offers the network policies none and fixture-only')
        img = (self.cfg.get('images') or {}).get(request.get('image'))
        if not img:
            raise PoolError('no image %s in this pool: run lab_pool_do.py build-image' % str(request.get('image'))[:24])
        if lim['disk_mb'] + 4096 > int(self.cfg.get('disk_mb') or 25600):
            raise PoolError('a lab of this pool has room for %d MB' % (int(self.cfg.get('disk_mb') or 25600) - 4096))
        with self.lock:
            row = next(iter(self.rows('name=? AND gone IS NULL', (key,))), None)
            if row is None:
                if self.rows('name=?', (key,)) or self.ours(key):
                    raise PoolError('the key %s was used before' % key)
                self.may_order(float(self.cfg['price_hourly']))
                self._order(key, img['snapshot_id'], request)
            elif row['request'] != json.dumps(request, sort_keys=True):   # the key is one request's, for good (L01A)
                raise PoolError('the key %s was given before with another request: a key is for one request' % key)
            elif row['lab_id'] is None:                        # this program stopped between the order and its answer
                found = self.ours(key)
                if not found:
                    with self._db() as db:
                        db.execute('DELETE FROM machines WHERE name=?', (key,))
                    raise PoolError('the order for %s was lost; ask again' % key)
                self._set(key, lab_id=str(found[0]['id']))
            row = self.rows('name=?', (key,))[0]
        try:
            self._wait_up(row, row['lab_id'], None, float(self.cfg['ready_s']))
        except PoolError as e:
            self.destroy(row['lab_id'], why='never ready: %s' % e)
            raise PoolError('lab %s: %s' % (row['lab_id'], e))
        return {'lab_id': row['lab_id']}

    def _known(self, lab_id):
        if not re.match(r'^[0-9]{1,20}$', str(lab_id)):
            raise Gone(str(lab_id))
        d = (self.cloud.call('GET', '/v2/droplets/%s' % lab_id, missing_ok=True) or {}).get('droplet')
        if d is None:
            raise Gone(str(lab_id))
        if TAG not in (d.get('tags') or []) or not str(d.get('name')).startswith((LAB, BUILD)):
            raise PoolError('machine %s is not one of this pool\'s' % lab_id)
        return d

    def _open(self, lab_id):
        d = self._known(lab_id)
        row = (self.rows('lab_id=? AND gone IS NULL', (str(lab_id),)) or [None])[-1]   # the machine that is there now, not a record of one that is gone
        if row is None or not public_ip(d):
            raise PoolError('this pool has no record of lab %s' % lab_id)
        return d, row, public_ip(d)

    def walled(self):
        """Is the firewall as it was made: this controller in over ssh, nothing out, on every machine with the tag?"""
        f = (self.cloud.call('GET', '/v2/firewalls/%s' % self.cfg.get('firewall_id'), missing_ok=True) or {}).get('firewall') or {}
        rules = f.get('inbound_rules') or []
        return TAG in (f.get('tags') or []) and not f.get('outbound_rules') and len(rules) == 1 and rules[0].get('protocol') == 'tcp' and str(rules[0].get('ports')) == '22' \
            and (rules[0].get('sources') or {}).get('addresses') == [self.cfg.get('controller_ip')]

    def health(self, lab_id):
        try:
            d = self._known(lab_id)
        except Gone:
            return {'state': 'gone'}
        if d.get('status') != 'active':
            return {'state': 'starting'}
        d, row, ip = self._open(lab_id)
        req = json.loads(row['request'])
        h = self._guest(row, ip, 'health', {'limits': req['limits'], 'network': req['network']})
        if h.get('image') != req['image']:
            h['problems'] = list(h.get('problems') or []) + ['the lab runs image %s' % h.get('image')]
        if not self.walled():
            h['problems'] = list(h.get('problems') or []) + ['the pool\'s firewall is not as it was made']
            h['network'] = 'open'
        if h.get('network') == 'none':
            h['network'] = req['network']                      # fixtures are on the lab's own loopback: for the code both policies are the same wall
        h['runner'] = h.get('runner') is True and not h.get('problems')
        if h.get('problems'):
            log('lab %s: %s' % (lab_id, '; '.join(h['problems'])))
        return h

    def reset(self, lab_id):
        raise PoolError('a lab of this pool runs one case and is destroyed; lease a new one')

    def run(self, lab_id, job):
        _, row, ip = self._open(lab_id)
        seconds = max(1, min(int((job or {}).get('timeout_s') or 60), 3600))
        r = self._guest(row, ip, 'run', job, timeout=seconds + 180)
        if r.get('exit') and r.get('stderr'):
            log('lab %s: the driver ended with %s: %s' % (lab_id, r['exit'], r['stderr'][-300:]))
        return {'exit': int(r['exit']), 'timed_out': bool(r['timed_out']), 'seconds': float(r['seconds'])}

    def collect(self, lab_id):
        _, row, ip = self._open(lab_id)
        return self._guest(row, ip, 'collect', {}, timeout=180)

    def destroy(self, lab_id, why='asked', wait_s=120):
        with self.lock:
            d = self._known(lab_id)                            # Gone when it is; an error when it is not this pool's
            self.cloud.call('DELETE', '/v2/droplets/%s' % lab_id, missing_ok=True)
        end = self.now() + wait_s
        while self.now() < end:
            if self.cloud.call('GET', '/v2/droplets/%s' % lab_id, missing_ok=True) is None and str(lab_id) not in [str(x['id']) for x in self.cloud.droplets()]:
                self._ended(d['name'], why)
                return None
            self.sleep(min(2.0, float(self.cfg['poll_s'])))
        raise PoolError('machine %s is still there %d s after it was destroyed' % (lab_id, wait_s))

    def _ended(self, name, why):
        self._set(name, gone=self.now(), why=why)
        try:
            os.remove(os.path.join(self.state, 'known-%s' % name))
        except OSError:
            pass
        r = self.rows('name=?', (name,))
        if r:
            log('destroyed %s (%s): %.0f s, $%.2f' % (name, why, r[0]['gone'] - r[0]['ordered'], self.price_of(r[0]['gone'] - r[0]['ordered'], r[0]['price'])))

    def list(self):
        return [{'lab_id': str(d['id']), 'key': d['name']} for d in self.cloud.droplets() if TAG in (d.get('tags') or []) and str(d.get('name')).startswith(LAB)]

    # --- its own clock ---------------------------------------------------------------------------------------------------------
    def reap(self):
        """Destroy every machine of this pool older than max_minutes, whoever forgot it, and close the records of those that are gone."""
        did, live = [], {}
        for d in self.cloud.droplets():
            if TAG not in (d.get('tags') or []) or not str(d.get('name')).startswith((LAB, BUILD)):
                continue
            live[d['name']] = d
            row = next(iter(self.rows('name=?', (d['name'],))), None)
            born = row['ordered'] if row else _when(d.get('created_at')) or self.now() - 1e9
            if self.now() - born > 60 * float(self.cfg['max_minutes']):
                try:
                    self.destroy(str(d['id']), why='older than %s minutes' % self.cfg['max_minutes'])
                    did.append(d['name'])
                except PoolError as e:
                    log('could not destroy %s: %s' % (d['name'], e))
        for r in self.rows('gone IS NULL'):
            if r['name'] not in live and self.now() - r['ordered'] > 300:
                self._ended(r['name'], 'found gone')
        return did


def _when(iso):
    try:
        import calendar
        return calendar.timegm(time.strptime(str(iso)[:19], '%Y-%m-%dT%H:%M:%S'))
    except (ValueError, TypeError):
        return None


# ------------------------------------------------------------------------------------------------------------- set-up and image
def setup(pool, region, controller_ip=None, size=None, take_over=False):
    c, cfg = pool.cloud, pool.cfg
    acct = c.call('GET', '/v2/account')['account']
    others = [d['name'] for d in c.pages('/v2/droplets', 'droplets') if TAG not in (d.get('tags') or [])]
    if others:
        raise PoolError('this token reaches %d other machine(s) (%s). Labs run code nobody has read: they need a DigitalOcean team of their own, with nothing else in it. '
                        'Make a new team, make the token there, and run this again.' % (len(others), ', '.join(others[:4])))
    if not controller_ip:
        try:
            with urllib.request.urlopen(cfg.get('metadata') or 'http://169.254.169.254/metadata/v1/interfaces/public/0/ipv4/address', timeout=5) as r:
                controller_ip = r.read().decode().strip()
        except OSError:
            raise PoolError('this machine\'s public address is not known: add --controller-ip')
    if not re.match(r'^\d{1,3}(\.\d{1,3}){3}$', controller_ip):
        raise PoolError('--controller-ip is an IPv4 address')
    old = next((f for f in c.pages('/v2/firewalls', 'firewalls') if f.get('name') == TAG), None)
    if old and old['id'] != cfg.get('firewall_id') and not take_over:
        # The wall, the sweeper and the clock are the team's, not one machine's: two that share a team lock each other out and end each other's labs.
        who = ', '.join(a for r in old.get('inbound_rules') or [] for a in (r.get('sources') or {}).get('addresses') or []) or 'unknown'
        raise PoolError('another machine (%s) already controls the labs of this DigitalOcean team. Each needs a lab team of its own: make another team, a token in it, and run this '
                        'again with --token. If that machine is gone or was installed anew: --take-over' % who)
    sizes = [s for s in c.pages('/v2/sizes', 'sizes') if s.get('available') and region in (s.get('regions') or []) and s.get('memory', 0) >= 1024 and s.get('disk', 0) >= 25 and not s.get('gpu_info')]
    pick = next((s for s in sizes if s['slug'] == size), None) if size else min(sizes, key=lambda s: (s['price_hourly'], s['memory']), default=None)
    if not pick:
        raise PoolError('no machine size%s with 1 GB of memory and 25 GB of disk in %s' % (' ' + size if size else '', region))
    key = os.path.join(pool.state, 'id_ed25519')
    if not os.path.exists(key):
        subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', TAG, '-f', key], check=True, capture_output=True, stdin=subprocess.DEVNULL)
    with open(key + '.pub') as f:
        public = ' '.join(f.read().split()[:2])
    have = next((k for k in c.pages('/v2/account/keys', 'ssh_keys') if ' '.join(k['public_key'].split()[:2]) == public), None)
    key_id = have['id'] if have else c.call('POST', '/v2/account/keys', {'name': TAG, 'public_key': public})['ssh_key']['id']
    if c.call('GET', '/v2/tags/' + TAG, missing_ok=True) is None:
        c.call('POST', '/v2/tags', {'name': TAG})
    wall = {'name': TAG, 'tags': [TAG], 'inbound_rules': [{'protocol': 'tcp', 'ports': '22', 'sources': {'addresses': [controller_ip]}}], 'outbound_rules': []}
    fw = c.call('PUT', '/v2/firewalls/' + old['id'], wall) if old else c.call('POST', '/v2/firewalls', wall)
    pool.save(region=region, size=pick['slug'], price_hourly=pick['price_hourly'], disk_mb=int(pick['disk']) * 1024, ssh_key_id=key_id, firewall_id=fw['firewall']['id'], controller_ip=controller_ip)
    return {'team': (acct.get('team') or {}).get('name'), 'region': region, 'size': pick['slug'], 'usd_per_hour': pick['price_hourly'], 'controller_ip': controller_ip, 'droplet_limit': acct.get('droplet_limit')}


def build_image(pool, template='cart-lab-v1', keep_old=1):
    """Order a machine from the public system image, put the lab's files on it, seal it, keep its snapshot, destroy it."""
    import lab_image
    pool._need('region', 'size', 'price_hourly', 'ssh_key_id', 'firewall_id')
    data, digest = lab_image.bundle(template)
    images = dict(pool.cfg.get('images') or {})
    if digest in images and pool.cloud.call('GET', '/v2/snapshots/%s' % images[digest]['snapshot_id'], missing_ok=True) is not None:
        return dict(images[digest], digest=digest, built=False)
    name = '%s%s-%s' % (BUILD, digest[7:19], secrets.token_hex(4))
    with pool.lock:
        pool.may_order(float(pool.cfg['price_hourly']), BUILD)
        lab_id = pool._order(name, lab_image.manifest(template)['base'], {'build': digest})
    row = pool.rows('name=?', (name,))[0]
    try:
        ip, _ = pool._wait_up(row, lab_id, None, float(pool.cfg['ready_s']))
        done = pool._ssh(row, ip, 'cloud-init status --wait >/dev/null 2>&1; rm -rf /opt/pxlab && tar -C /opt -xf - && echo placed', data, timeout=240)
        if b'placed' not in done.stdout:
            raise PoolError('the lab\'s files did not arrive: %s' % done.stderr.decode(errors='replace').strip()[-200:])
        sealed = pool._guest(row, ip, 'seal', {'image': digest, 'off': True}, timeout=300)
        if sealed.get('image') != digest:
            raise PoolError('the machine sealed %s, not %s' % (sealed.get('image'), digest))
        off = lambda: (pool.cloud.call('GET', '/v2/droplets/' + lab_id).get('droplet') or {}).get('status') == 'off'
        try:
            _until(pool, off, 120, 'the machine did not switch off')
        except PoolError:                                      # DigitalOcean's advice: ask nicely, then cut the power
            pool.cloud.call('POST', '/v2/droplets/%s/actions' % lab_id, {'type': 'power_off'})
            _until(pool, off, 120, 'the machine did not switch off')
        snap = 'pxlab-image-%s' % digest[7:19]
        act = pool.cloud.call('POST', '/v2/droplets/%s/actions' % lab_id, {'type': 'snapshot', 'name': snap})['action']

        def finished():
            a = pool.cloud.call('GET', '/v2/droplets/%s/actions/%s' % (lab_id, act['id']))['action']
            if a['status'] == 'errored':
                raise PoolError('DigitalOcean could not make the snapshot')
            return a['status'] == 'completed'
        _until(pool, finished, 1200, 'the snapshot took longer than 20 minutes')
        s = next((x for x in pool.cloud.pages('/v2/snapshots?resource_type=droplet', 'snapshots') if x['name'] == snap), None)
        if not s:
            raise PoolError('the snapshot %s is not there' % snap)
    finally:
        pool.destroy(lab_id, why='image built')
    images[digest] = {'snapshot_id': int(s['id']) if str(s['id']).isdigit() else s['id'], 'name': snap, 'template': template, 'at': int(pool.now()), 'gb': s.get('size_gigabytes'),
                      'os': sealed.get('os', '').split('\n')[0], 'kernel': sealed.get('kernel'), 'python': sealed.get('python')}
    pool.save(images=images)
    return dict(images[digest], digest=digest, built=True)


def _until(pool, ready, seconds, why):
    end = pool.now() + seconds
    while pool.now() < end:
        if ready():
            return
        pool.sleep(float(pool.cfg['poll_s']))
    raise PoolError(why)


# ------------------------------------------------------------------------------------------------------------- the socket
OPS = {'provision': ('key', 'request'), 'health': ('lab_id',), 'reset': ('lab_id',), 'run': ('lab_id', 'job'), 'collect': ('lab_id',), 'destroy': ('lab_id',), 'list': ()}


def answer(pool, raw):
    try:
        req = json.loads(raw.decode())
        if not isinstance(req, dict) or req.get('v') != 1 or req.get('op') not in OPS or set(req.get('args') or {}) != set(OPS[req['op']]):
            raise PoolError('not a request of the pool protocol')
        return {'v': 1, 'ok': True, 'result': getattr(pool, req['op'])(**(req.get('args') or {}))}
    except Gone:
        return {'v': 1, 'ok': False, 'error': 'not_found'}
    except PoolError as e:
        return {'v': 1, 'ok': False, 'error': str(e)[:400]}
    except Exception as e:  # noqa: BLE001 — a fault here is a refusal with its kind; the log has the rest
        log('fault: %s: %s' % (type(e).__name__, str(e)[:300]))
        return {'v': 1, 'ok': False, 'error': 'the adapter failed (%s)' % type(e).__name__}


def peer_of(c):
    """(pid, uid, gid) of the program at the other end of a Unix socket, or None where the system does not say."""
    try:
        return struct.unpack('3i', c.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i')))
    except (OSError, AttributeError):
        return None


def allowed_peer(peer, gid, own=None):
    """May this program use the pool? Root, the adapter's own user, and the users of the socket's group: by membership looked up
    here, not by what the caller says. The file's mode says the same; this is the second lock, and it names who was refused."""
    if peer is None:
        return False
    uid = peer[1]
    if uid in (0, os.getuid() if own is None else own):
        return True
    try:
        import grp
        import pwd
        user = pwd.getpwuid(uid)
        return user.pw_gid == gid or user.pw_name in grp.getgrgid(gid).gr_mem
    except (KeyError, ImportError):
        return False


def serve(pool, path, stop=None, peer=peer_of):
    lock = open(os.path.join(pool.state, 'serve.lock'), 'w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise PoolError('another adapter is already running')
    stop = stop or threading.Event()

    room = threading.BoundedSemaphore(MAX_CALLERS)

    def say(c, out):
        """A refusal. What the caller is still sending is read and dropped first, so that the answer reaches it."""
        try:
            c.settimeout(30)
            got = 0
            while got <= MAX_REQUEST:
                part = c.recv(1 << 20)
                if not part:
                    break
                got += len(part)
            c.sendall(json.dumps(out).encode())
        except OSError:
            pass

    def one(c):
        with c:
            who = peer(c)
            if not allowed_peer(who, os.stat(path).st_gid):
                log('refused a caller that is not of this pool\'s group: uid %s' % (who[1] if who else 'unknown'))
                return say(c, {'v': 1, 'ok': False, 'error': 'this user may not use the lab pool'})
            if not room.acquire(blocking=False):
                return say(c, {'v': 1, 'ok': False, 'error': 'the pool is answering %d requests: ask again' % MAX_CALLERS})
            try:
                talk(c)
            finally:
                room.release()

    def talk(c):
        c.settimeout(120)
        buf = bytearray()
        try:
            while len(buf) <= MAX_REQUEST:
                part = c.recv(1 << 20)
                if not part:
                    break
                buf += part
            if not buf:
                return                                         # someone looked whether the pool is there (the installer does), and asked nothing
            out = answer(pool, bytes(buf)) if len(buf) <= MAX_REQUEST else {'v': 1, 'ok': False, 'error': 'the request is too big'}
            c.settimeout(120)
            c.sendall(json.dumps(out).encode())
        except OSError as e:                                   # the caller is gone; what it ordered is in the records, and the sweeper and the clock see it
            log('a caller went away: %s' % e)

    def clock():
        while not stop.wait(60):
            try:
                pool.reap()
            except Exception as e:  # noqa: BLE001
                log('the clock could not look: %s' % str(e)[:200])

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        new = path + '.new'                                    # bound and listening first, then put in place in one move: a socket that is
        if os.path.lexists(new):                               # there answers, and one left by a program that died is replaced
            os.remove(new)
        old = os.umask(0o117)                                  # 0660: the lab's own group, nobody else on this machine
        try:
            s.bind(new)
        finally:
            os.umask(old)
        s.listen(16)
        os.replace(new, path)
        s.settimeout(1)
        threading.Thread(target=clock, daemon=True).start()
        log('the lab pool answers at %s' % path)
        while not stop.is_set():
            try:
                c, _ = s.accept()
            except socket.timeout:
                continue
            threading.Thread(target=one, args=(c,), daemon=True).start()
    lock.close()


def as_owner(state):
    """Started by root on a pool that belongs to its own user: become that user. A file of root's in there would stop the service."""
    try:
        st = os.stat(state)
    except OSError:
        return
    if os.geteuid() == 0 and st.st_uid != 0:
        os.setgroups([st.st_gid])
        os.setgid(st.st_gid)
        os.setuid(st.st_uid)


def main(argv=None):
    ap = argparse.ArgumentParser(prog='lab_pool_do.py', description='The lab pool on DigitalOcean')
    ap.add_argument('--state', default=os.environ.get('PROCURATOR_LAB_POOL_STATE', '/var/lib/procurator-xlab'))
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('setup')
    p.add_argument('--region', default='nyc3')
    p.add_argument('--controller-ip')
    p.add_argument('--size')
    p.add_argument('--take-over', action='store_true')
    p = sub.add_parser('build-image')
    p.add_argument('template', nargs='?', default='cart-lab-v1')
    p = sub.add_parser('serve')
    p.add_argument('--socket', default=os.environ.get('PROCURATOR_LAB_POOL_SOCKET', '/run/procurator-xlab/pool.sock'))
    for c in ('status', 'cost', 'destroy-all'):
        sub.add_parser(c)
    a = ap.parse_args(argv)
    as_owner(a.state)
    pool = Pool(a.state)
    try:
        if a.cmd == 'setup':
            print(json.dumps(setup(pool, a.region, a.controller_ip, a.size, a.take_over), indent=1))
        elif a.cmd == 'build-image':
            print(json.dumps(build_image(pool, a.template), indent=1))
        elif a.cmd == 'serve':
            serve(pool, a.socket)
        elif a.cmd == 'status':
            print(json.dumps({'open': [dict(x) for x in pool.list()], 'firewall_ok': pool.walled(), 'spent_today_usd': round(pool.spent(), 2), 'limits': {k: pool.cfg[k] for k in ('max_labs', 'max_minutes', 'usd_per_day')},
                              'images': pool.cfg.get('images') or {}}, indent=1))
        elif a.cmd == 'cost':
            days = {}
            for r in pool.rows():
                d = time.strftime('%Y-%m-%d', time.gmtime(r['ordered']))
                n, usd = days.get(d, (0, 0.0))
                days[d] = (n + 1, usd + pool.price_of((r['gone'] or pool.now()) - r['ordered'], r['price']))
            for d, (n, usd) in sorted(days.items()):
                print('%s  %3d machines  $%.2f' % (d, n, usd))
        else:
            for d in pool.cloud.droplets():
                if str(d.get('name')).startswith((LAB, BUILD)):
                    pool.destroy(str(d['id']), why='destroy-all')
                    print('destroyed', d['name'])
    except PoolError as e:
        print('STOPPED: %s' % e, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
