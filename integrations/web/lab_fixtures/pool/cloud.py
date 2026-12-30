"""A stand-in for DigitalOcean's API, for the lab pool's tests: the calls lab_pool_do.py makes, answered the way the reference describes
them. Its machines are records only, or, with a system image, real virtual machines under QEMU: ordered, reached over ssh, snapshotted and
destroyed like droplets, with the firewall's "nothing out" as QEMU's restricted network. No account, no internet, no cost.

    python3 cloud.py --port 8099 --vms DIR      (DIR holds vmlinuz and base.qcow2; .github/ci/lab-vm-gate.sh makes them)
"""
import argparse
import json
import os
import re
import signal
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = 'dop_v1_' + '0' * 16


class Cloud:
    def __init__(self, vms=None, boot_s=0.0, gone_s=0.0):
        self.vms, self.boot_s, self.gone_s = vms, boot_s, gone_s
        self.droplets, self.keys, self.tags, self.firewalls, self.snapshots, self.actions = {}, {}, set(), {}, {}, {}
        self.n, self.calls, self.lock = 1000, [], threading.RLock()
        self.sizes = [{'slug': 's-1vcpu-512mb-10gb', 'memory': 512, 'vcpus': 1, 'disk': 10, 'price_hourly': 0.00595, 'available': True, 'regions': ['nyc3']},
                      {'slug': 's-1vcpu-1gb', 'memory': 1024, 'vcpus': 1, 'disk': 25, 'price_hourly': 0.00893, 'available': True, 'regions': ['nyc3', 'fra1']},
                      {'slug': 's-2vcpu-4gb', 'memory': 4096, 'vcpus': 2, 'disk': 80, 'price_hourly': 0.03571, 'available': True, 'regions': ['nyc3']}]
        self.fault = None                                      # fault(method, path, body) -> None, a status code, or 'lost' (done, but the answer never comes)
        if vms:                                               # machines are reached at 127.0.1.x:22: an ssh server of this host on every address would answer in their place
            with socket.socket() as c:
                c.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    c.bind(('127.0.1.2', 22))
                except OSError as e:
                    raise SystemExit("Port 22 is taken on this machine (%s). Stop its own ssh server for the time of the gate." % e)

    def id(self):
        self.n += 1
        return self.n

    def add(self, name, tags=(), **kw):
        i = self.id()
        self.droplets[i] = dict({'id': i, 'name': name, 'tags': list(tags), 'status': 'active', 'created_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                                 'networks': {'v4': [{'type': 'public', 'ip_address': '127.0.1.%d' % (i % 250 + 2)}]}}, **kw)
        return i

    # --- machines ---------------------------------------------------------------------------------------------------------
    def boot(self, d, body):
        if not self.vms:
            return
        p = os.path.join(self.vms, 'm%d' % d['id'])
        os.makedirs(p)
        with open(os.path.join(p, 'user-data'), 'w') as f:
            f.write(body.get('user_data') or '#cloud-config\n{}')
        with open(os.path.join(p, 'meta-data'), 'w') as f:
            json.dump({'instance-id': str(d['id']), 'local-hostname': d['name'], 'public-keys': [self.keys[k]['public_key'] for k in body.get('ssh_keys') or []]}, f)
        run = lambda *a: subprocess.run(a, cwd=p, check=True, capture_output=True)
        run('truncate', '-s', '1M', 'seed.img'); run('mkfs.vfat', '-n', 'CIDATA', 'seed.img'); run('mcopy', '-i', 'seed.img', 'user-data', 'meta-data', '::')
        base = os.path.join(self.vms, 'base.qcow2') if isinstance(body['image'], str) else self.snapshots[body['image']]['file']
        size = next(s for s in self.sizes if s['slug'] == body['size'])
        run('qemu-img', 'create', '-q', '-f', 'qcow2', '-b', base, '-F', 'qcow2', 'disk.qcow2', '%dG' % size['disk'])
        walled = any(set(f['tags']) & set(d['tags']) and not f['outbound_rules'] for f in self.firewalls.values())
        ip = d['networks']['v4'][0]['ip_address']
        kvm = os.access('/dev/kvm', os.W_OK)
        d['proc'] = subprocess.Popen(['qemu-system-x86_64', '-accel', 'kvm' if kvm else 'tcg,thread=multi', '-cpu', 'host' if kvm else 'max', '-smp', str(size['vcpus']), '-m', str(size['memory']), '-nographic',
                                      '-serial', 'file:console.log', '-monitor', 'none', '-no-reboot', '-kernel', '../vmlinuz', '-append', 'root=/dev/vda rw console=ttyS0 net.ifnames=0',
                                      '-drive', 'file=disk.qcow2,if=virtio', '-drive', 'file=seed.img,if=virtio,format=raw,readonly=on',
                                      '-netdev', 'user,id=n%s,hostfwd=tcp:%s:22-:22' % (',restrict=on' if walled else '', ip), '-device', 'virtio-net-pci,netdev=n'],
                                     cwd=p, stdin=subprocess.DEVNULL, stdout=open(os.path.join(p, 'qemu.log'), 'w'), stderr=subprocess.STDOUT)

    def view(self, d):
        out = {k: v for k, v in d.items() if k not in ('proc', 'born', 'body', 'dying')}
        if d.get('born') and time.time() - d['born'] < self.boot_s:
            out['status'], out['networks'] = 'new', {'v4': []}
        if d.get('proc') is not None and d['proc'].poll() is not None:
            out['status'] = 'off'
        return out

    def kill(self, d):
        if d.get('proc') is not None:
            d['proc'].send_signal(signal.SIGKILL)
            d['proc'].wait()
            subprocess.run(['rm', '-r', os.path.join(self.vms, 'm%d' % d['id'])])

    def alive(self):
        for i in [i for i, d in self.droplets.items() if d.get('dying') and time.time() >= d['dying']]:
            del self.droplets[i]
        return self.droplets

    # --- the calls ---------------------------------------------------------------------------------------------------------
    def handle(self, method, path, q, body):
        with self.lock:
            self.calls.append((method, path, body))
            page = lambda rows, key: (200, {key: rows[(int(q.get('page', 1)) - 1) * int(q.get('per_page', 20)):int(q.get('page', 1)) * int(q.get('per_page', 20))]})
            m = re.match(r'^/v2/droplets/(\d+)(/actions(?:/(\d+))?)?$', path)
            if path == '/v2/account':
                return 200, {'account': {'droplet_limit': 10, 'status': 'active', 'team': {'name': 'labs', 'uuid': 'x'}}}
            if path == '/v2/sizes':
                return page(self.sizes, 'sizes')
            if path == '/v2/account/keys':
                if method == 'GET':
                    return page(list(self.keys.values()), 'ssh_keys')
                i = self.id()
                self.keys[i] = dict(body, id=i)
                return 201, {'ssh_key': self.keys[i]}
            if path == '/v2/tags':
                self.tags.add(body['name'])
                return 201, {'tag': {'name': body['name']}}
            if path.startswith('/v2/tags/'):
                return (200, {'tag': {'name': path[9:]}}) if path[9:] in self.tags else (404, {'message': 'not found'})
            if path == '/v2/firewalls':
                if method == 'GET':
                    return page(list(self.firewalls.values()), 'firewalls')
                i = 'fw-%d' % self.id()
                self.firewalls[i] = dict(body, id=i, status='succeeded')
                return 202, {'firewall': self.firewalls[i]}
            if path.startswith('/v2/firewalls/'):
                i = path[14:]
                if i not in self.firewalls:
                    return 404, {'message': 'not found'}
                if method == 'PUT':
                    self.firewalls[i] = dict(body, id=i, status='succeeded')
                return 200, {'firewall': self.firewalls[i]}
            if path == '/v2/snapshots':
                return page([{k: v for k, v in s.items() if k != 'file'} for s in self.snapshots.values()], 'snapshots')
            if path.startswith('/v2/snapshots/'):
                s = next((s for i, s in self.snapshots.items() if str(i) == path[14:]), None)
                return (200, {'snapshot': {k: v for k, v in s.items() if k != 'file'}}) if s else (404, {'message': 'not found'})
            if path == '/v2/droplets':
                if method == 'GET':
                    return page([self.view(d) for d in self.alive().values() if not q.get('tag_name') or q['tag_name'] in d['tags']], 'droplets')
                if isinstance(body.get('image'), int) and body['image'] not in self.snapshots:
                    return 422, {'message': 'You specified an invalid image for Droplet creation.'}
                if len(body.get('user_data') or '') > 65536 or not re.match(r'^[A-Za-z0-9.-]+$', body['name']):
                    return 422, {'message': 'invalid'}
                i = self.add(body['name'], body.get('tags') or [], size_slug=body['size'], born=time.time(), body=body)
                self.boot(self.droplets[i], body)
                return 202, {'droplet': dict(self.view(self.droplets[i]), status='new', networks={'v4': []}), 'links': {'actions': []}}
            if m:
                i = int(m.group(1))
                d = self.alive().get(i)
                if d is None:
                    return 404, {'id': 'not_found', 'message': 'The resource you requested could not be found.'}
                if m.group(3):
                    return 200, {'action': self.actions[int(m.group(3))]}
                if m.group(2):
                    a = self.id()
                    if body['type'] == 'snapshot':
                        s = self.id()
                        f = None
                        if self.vms:
                            f = os.path.join(self.vms, 'snap%d.qcow2' % s)
                            subprocess.run(['qemu-img', 'convert', '-O', 'qcow2', os.path.join(self.vms, 'm%d' % i, 'disk.qcow2'), f], check=True)
                        self.snapshots[s] = {'id': str(s), 'name': body['name'], 'resource_type': 'droplet', 'size_gigabytes': 1.2, 'regions': ['nyc3'], 'file': f}
                    self.actions[a] = {'id': a, 'type': body['type'], 'status': 'completed'}
                    return 201, {'action': self.actions[a]}
                if method == 'DELETE':
                    self.kill(d)
                    d['dying'] = time.time() + self.gone_s
                    return 204, None
                return 200, {'droplet': self.view(d)}
            return 404, {'message': 'no such call here: %s %s' % (method, path)}

    def close(self):
        for d in list(self.droplets.values()):
            self.kill(d)


def server(cloud, port=0):
    class H(BaseHTTPRequestHandler):
        def do(self):
            n = int(self.headers.get('Content-Length') or 0)
            body = json.loads(self.rfile.read(n) or b'null') if n else None
            path, _, query = self.path.partition('?')
            q = dict(x.split('=', 1) for x in query.split('&') if '=' in x)
            bad = cloud.fault(self.command, path, body) if cloud.fault else None
            if self.headers.get('Authorization') != 'Bearer ' + TOKEN:
                code, out = 401, {'id': 'Unauthorized', 'message': 'Unable to authenticate you'}
            elif isinstance(bad, int):
                code, out = bad, {'message': 'a fault for the test'}
            else:
                code, out = cloud.handle(self.command, path, q, body)
                if bad == 'lost':
                    self.connection.close()
                    return
            data = b'' if out is None else json.dumps(out).encode()
            self.send_response(code)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        do_GET = do_POST = do_PUT = do_DELETE = do

        def log_message(self, *a):
            pass
    s = ThreadingHTTPServer(('127.0.0.1', port), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=8099)
    ap.add_argument('--vms')
    a = ap.parse_args()
    c = Cloud(vms=a.vms and os.path.abspath(a.vms))
    s = server(c, a.port)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    print('the stand-in answers at http://127.0.0.1:%d' % s.server_port, flush=True)
    stop.wait()
    c.close()
