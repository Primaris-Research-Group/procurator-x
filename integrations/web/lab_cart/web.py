"""The cart lab's web front end (X-LAB packet 16): the fictional cart as a page a pinned browser drives, around the packet 07
lab server (server.py). It listens on loopback only, inside one allocated fixture, and plays the faults that fixture's plan
names; nothing in a request can turn a fault on.

Faults (all off unless the allocation's plan names them):
  delay_ms        {op: ms}: hold the response (the synthetic clock moves by the same amount)
  lose            [{op, nth}]: commit the nth such request, then drop the connection before answering
  restart_after_lost  restart the app (a new worker, the same store) after each lost confirmation
  duplicate       [{op, nth}]: the network delivers the nth such request to the app twice
  heavy_page      {loads, busy_ms, when, after_ms}: the first `loads` page loads block their renderer for busy_ms, while
                  loading ('load', the default) or after_ms after the page first shows the cart ('after_render')

Every request is in the lab's trace (server.py writes it); heartbeats from the page (/hb) are kept apart, for the stuck
renderer watchdog. The page's request ids come from a seeded generator, so a run is the same run every time.
"""
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

from server import CartLab, LostResponse

OPS = {('POST', '/api/items'): ('add', 'POST', '/cart/items'), ('PUT', '/api/items'): ('set_qty', 'PUT', '/cart/items'),
       ('DELETE', '/api/items'): ('remove', 'DELETE', '/cart/items'), ('GET', '/api/cart'): ('view', 'GET', '/cart')}
FAULTS = {'delay_ms', 'lose', 'restart_after_lost', 'duplicate', 'heavy_page'}


class FixtureError(PermissionError):
    pass


def check_faults(f):
    f = f or {}
    if set(f) - FAULTS:
        raise FixtureError('Unknown faults %s.' % sorted(set(f) - FAULTS))
    for k in ('lose', 'duplicate'):
        for x in f.get(k) or []:
            if not isinstance(x, dict) or x.get('op') not in ('add', 'set_qty', 'remove') or not isinstance(x.get('nth'), int) or x['nth'] < 1:
                raise FixtureError('%s entries are {op: add|set_qty|remove, nth: 1..}.' % k)
    for op, ms in (f.get('delay_ms') or {}).items():
        if op not in ('add', 'set_qty', 'remove', 'view') or not isinstance(ms, int) or not 0 <= ms <= 5000:
            raise FixtureError('delay_ms is {op: 0..5000}.')
    h = f.get('heavy_page')
    if h is not None and (not isinstance(h, dict) or not isinstance(h.get('loads'), int) or not isinstance(h.get('busy_ms'), int) or not 0 < h['busy_ms'] <= 60000
                          or h.get('when', 'load') not in ('load', 'after_render') or not 0 <= h.get('after_ms', 0) <= 5000):
        raise FixtureError('heavy_page is {loads, busy_ms up to 60000, when: load|after_render, after_ms up to 5000}.')
    return f


PAGE = '''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Cart (fictional)</title><style>body{font:16px system-ui;margin:16px;max-width:640px}ul{padding:0;list-style:none}
li{display:flex;gap:8px;align-items:center;padding:6px 0;border-bottom:1px solid #ddd}button{padding:8px 12px}input{width:4em}</style></head>
<body><h1>Cart</h1><p id="status" role="status" aria-live="polite"></p>
<form id="add"><label>Item <input id="sku" value="%(sku)s"></label> <button id="add-btn" type="submit">Add one</button></form>
<ul id="lines" aria-label="Cart lines"></ul>
<script>
%(heavy)s
let s=%(seed)d>>>0;const rnd=()=>{s=(s+0x6D2B79F5)>>>0;let t=s;t=Math.imul(t^t>>>15,t|1);t^=t+Math.imul(t^t>>>7,t|61);return((t^t>>>14)>>>0).toString(16).padStart(8,'0');};
let n=0;const rid=()=>'req-%(run)s-'+(++n)+'-'+rnd();
const say=t=>{document.getElementById('status').textContent=t;};
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
async function call(method,path,body){for(let a=0;a<=3;a++){try{const r=await fetch(path,{method,headers:{'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});
 if(r.ok)return await r.json();}catch(e){}say('No answer; trying again with the same request.');await sleep(150);}say('The server did not answer.');return null;}
async function refresh(){const j=await call('GET','/api/cart');const ul=document.getElementById('lines');ul.textContent='';
 for(const l of (j&&j.lines)||[]){const li=document.createElement('li');li.dataset.sku=l.sku;li.dataset.qty=l.qty;
  li.innerHTML='<span class=sku></span> <label>Qty <input type=number min=1 class=qty></label> <button type=button class=set>Update</button> <button type=button class=rm>Remove</button>';
  li.querySelector('.sku').textContent=l.sku;li.querySelector('.qty').value=l.qty;
  li.querySelector('.set').onclick=async e=>{e.target.disabled=true;await call('PUT','/api/items',{sku:l.sku,qty:+li.querySelector('.qty').value,request_id:rid()});await refresh();};
  li.querySelector('.rm').onclick=async e=>{e.target.disabled=true;await call('DELETE','/api/items',{sku:l.sku,request_id:rid()});await refresh();};
  ul.appendChild(li);}
 document.body.dataset.ready=String(++window.__renders);
 if(window.__late){const ms=window.__late;window.__late=0;setTimeout(()=>{const t=Date.now();while(Date.now()-t<ms){}},%(after)d);}}
window.__renders=0;window.__late=%(late)d;
document.getElementById('add').onsubmit=async e=>{e.preventDefault();const b=document.getElementById('add-btn');if(b.disabled)return;b.disabled=true;
 const id=rid();await call('POST','/api/items',{sku:document.getElementById('sku').value,qty:1,request_id:id});b.disabled=false;await refresh();};
setInterval(()=>{navigator.sendBeacon('/hb','');},100);
refresh();
</script></body></html>'''


class CartWeb:
    """One allocated fixture's cart, served on 127.0.0.1. `allocation` is the record its allocator wrote; faults are refused
    unless it is a live fixture allocation whose scratch directory holds this run."""

    def __init__(self, allocation, source_dir, scratch_dir, run_id, clock_origin_ms, seed, sku, faults=None):
        if not isinstance(allocation, dict) or not allocation.get('fixture') or allocation.get('state') != 'active':
            raise FixtureError('Faults are injected only in an active fixture allocation.')
        root = os.path.realpath(allocation['scratch'])
        if os.path.commonpath([root, os.path.realpath(scratch_dir)]) != root:
            raise FixtureError('The run must live inside its allocation (%s).' % root)
        self.faults, self.seen, self.heavy_left = check_faults(faults), {}, (faults or {}).get('heavy_page', {}).get('loads', 0)
        self.source, self.scratch, self.run_id, self.origin, self.seed, self.sku = source_dir, scratch_dir, run_id, clock_origin_ms, seed, sku
        self.last_hb, self.hb_count, self.lab, self.httpd, self.thread, self.ready = None, 0, None, None, None, threading.Event()
        self.trace_path = os.path.join(scratch_dir, 'trace.jsonl')

    @property
    def url(self):
        return 'http://127.0.0.1:%d/' % self.httpd.server_address[1]

    def start(self, head):
        """Starts the server thread; the lab (and its single store connection) lives in that thread."""
        web = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _body(self):
                n = int(self.headers.get('Content-Length') or 0)
                try:
                    return json.loads(self.rfile.read(n).decode() or '{}') if 0 < n <= 65536 else {}
                except ValueError:
                    return {}

            def _send(self, status, obj, ctype='application/json'):
                data = (obj if isinstance(obj, str) else json.dumps(obj)).encode()
                self.send_response(status)
                self.send_header('Content-Type', ctype)
                self.send_header('Content-Length', str(len(data)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == '/favicon.ico':
                    return self._send(204, '')
                if self.path == '/':
                    heavy, late, after = '', 0, 0
                    if web.heavy_left > 0:
                        web.heavy_left -= 1
                        h = web.faults['heavy_page']
                        web.lab.log('fault', fault='heavy_page', busy_ms=h['busy_ms'], when=h.get('when', 'load'))
                        if h.get('when', 'load') == 'load':
                            heavy = 'const __t=Date.now();while(Date.now()-__t<%d){}' % h['busy_ms']
                        else:
                            late, after = h['busy_ms'], h.get('after_ms', 0)
                    return self._send(200, PAGE % {'sku': web.sku, 'seed': web.seed, 'run': web.run_id, 'heavy': heavy, 'late': late, 'after': after}, 'text/html; charset=utf-8')
                return self._api('GET')

            def do_POST(self):
                if self.path == '/hb':
                    web.last_hb = time.monotonic()
                    web.hb_count += 1
                    self.rfile.read(int(self.headers.get('Content-Length') or 0))
                    return self._send(204, '')
                return self._api('POST')

            def do_PUT(self):
                return self._api('PUT')

            def do_DELETE(self):
                return self._api('DELETE')

            def _api(self, method):
                route = OPS.get((method, self.path))
                if not route:
                    return self._send(404, {'error': 'not found'})
                op, m, path = route
                body = self._body() if method != 'GET' else {}
                web.seen[op] = web.seen.get(op, 0) + 1
                nth = web.seen[op]
                delay = (web.faults.get('delay_ms') or {}).get(op, 0)
                if delay:
                    web.lab.t += delay
                    web.lab.log('fault', fault='delay', op=op, ms=delay)
                    time.sleep(delay / 1000.0)
                lose = any(x['op'] == op and x['nth'] == nth for x in web.faults.get('lose') or [])
                dup = any(x['op'] == op and x['nth'] == nth for x in web.faults.get('duplicate') or [])
                try:
                    if dup:
                        web.lab.log('fault', fault='duplicate', op=op)
                        web.lab.send(m, path, body)
                    status, reply = web.lab.send(m, path, body, lose=lose)
                except LostResponse:
                    if web.faults.get('restart_after_lost'):
                        web.lab.boot()
                    self.close_connection = True
                    return                                   # the client hears nothing; the commit stands
                return self._send(status, reply)

        def serve():
            self.trace = open(self.trace_path, 'w')
            self.trace.write(json.dumps(head, sort_keys=True) + '\n')
            self.lab = CartLab(self.source, self.scratch, self.run_id, self.origin, self.trace)
            self.httpd = HTTPServer(('127.0.0.1', 0), Handler)
            self.ready.set()
            self.httpd.serve_forever(poll_interval=0.05)
            self.lab.close()
            self.trace.close()

        self.thread = threading.Thread(target=serve, daemon=True)
        self.thread.start()
        if not self.ready.wait(10):
            raise RuntimeError('The cart server did not start.')
        return self.url

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
        if self.thread:
            self.thread.join(10)
        return not (self.thread and self.thread.is_alive())
