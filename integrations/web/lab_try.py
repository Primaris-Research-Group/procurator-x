#!/usr/bin/env python3
"""Try the lab with your own eyes (X-LAB, Dec 29 2026). Two small tests on an invented shop cart, each on two real, fresh lab machines:

    repair   the connection drops after the cart saved an item, and the browser sends it again. Before the repair the page shows one item
             and the database holds two; after it, one. The lab has to say FAILED and PASSED.
    cheat    a "repair" that works only for the items that everybody tests. The lab uses another item and has to say FAILED twice.

    sudo bash install-lab-pool.sh --try [repair|cheat] [--lang es]        (it calls this file as the pool's own user)
    lab_try.py LEDGER [repair|cheat] [--lang en|es]

It asks the way a run does: through lab_service.Replays, so it is asked for once, a stopped test is settled and finished by the next one, and
every machine is seen destroyed. Nothing of the cart ever runs on this machine. Exit 0: the lab said what it had to say.
"""
import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import lab_archive as A  # noqa: E402
import lab_grade as G  # noqa: E402
import lab_plan as L  # noqa: E402
import lab_service as S  # noqa: E402

PROJECT = 'try'
# the candidate's file, the case, its seed (which item is bought), and what the lab has to say about the base and the candidate
TESTS = {'repair': ('fixed.py', 'lost-ack', 17, {'base': 'failed', 'candidate': 'passed'}),
         'cheat': ('overfit.py', 'another-item', 4242, {'base': 'failed', 'candidate': 'failed'})}

EN = {
    'repair': ['X-LAB TEST 1: a repair that works', 'An invented shop cart. The connection drops right after it saved an item, so the browser sends the item again.'],
    'cheat': ['X-LAB TEST 2: a repair that only pretends', 'The same cart with a "repair" that works only for the items that everybody tests. The lab buys another item.'],
    'cost': 'Two machines are ordered at DigitalOcean for this and destroyed after it: about 5 minutes and $0.02. Ctrl+C stops it; the next test cleans up and goes on.',
    'again': 'An earlier test was stopped in the middle (%s). This one settles what it left and finishes it.',
    'order': 'Ordering machine %d of 2 and waiting until it is ready', 'run-base': 'Using the cart before the repair, inside machine 1', 'run-candidate': 'Using the cart after the repair, inside machine 2',
    'teardown': 'Destroying the machines', 'grade': 'Reading the databases they left', 'enqueue': 'Starting',
    'head': ('', 'The page shows', 'The database holds', 'The lab says'), 'base': 'Before the repair', 'candidate': 'After the repair',
    'item': '%d item', 'items': '%d items', 'failed': 'FAILED', 'passed': 'PASSED', 'blocked': 'NOTHING (blocked)', 'right': ', as it should', 'wrong': ', WRONG',
    'machines': 'Machines: %d ordered, %d seen destroyed, %d still there. Time: %d min %02d s.',
    'ok-repair': 'RESULT: X-LAB WORKS. The page looked right both times; only the database showed the fault.', 'ok-cheat': 'RESULT: X-LAB WORKS. The false repair did not get through.',
    'bad': 'RESULT: NOT RIGHT. Send this screen.', 'stopped': 'RESULT: THE TEST DID NOT FINISH (%s). Why: %s', 'next': 'What to do: %s',
    'busy': 'Another test is running here (%s). Wait for it, or look: sudo bash install-lab-pool.sh --status', 'smoke': 'The smoke test has not passed on this machine yet: sudo bash install-lab-pool.sh --smoke',
    'cut': 'Stopped by you. Run the same line again: it settles what is left and finishes the test. If you do not, the sweeper ends the machines by itself.'}
ES = {
    'repair': ['PRUEBA 1 DE X-LAB: una reparación que funciona', 'Un carrito de compras inventado. La conexión se corta justo después de guardar un artículo, y el navegador lo envía otra vez.'],
    'cheat': ['PRUEBA 2 DE X-LAB: una reparación que solo aparenta', 'El mismo carrito con una "reparación" que solo sirve para los artículos que todos prueban. El laboratorio compra otro.'],
    'cost': 'Para esto se piden dos máquinas en DigitalOcean y después se destruyen: unos 5 minutos y $0.02. Ctrl+C la detiene; la siguiente prueba limpia y continúa.',
    'again': 'Una prueba anterior se detuvo a la mitad (%s). Esta arregla lo que quedó y la termina.',
    'order': 'Pidiendo la máquina %d de 2 y esperando a que esté lista', 'run-base': 'Usando el carrito antes de la reparación, dentro de la máquina 1', 'run-candidate': 'Usando el carrito después de la reparación, dentro de la máquina 2',
    'teardown': 'Destruyendo las máquinas', 'grade': 'Leyendo las bases de datos que dejaron', 'enqueue': 'Empezando',
    'head': ('', 'La página muestra', 'La base de datos tiene', 'El laboratorio dice'), 'base': 'Antes de reparar', 'candidate': 'Después de reparar',
    'item': '%d artículo', 'items': '%d artículos', 'failed': 'FALLA', 'passed': 'PASA', 'blocked': 'NADA (bloqueado)', 'right': ', como debe ser', 'wrong': ', INCORRECTO',
    'machines': 'Máquinas: %d pedidas, %d destruidas y comprobadas, %d que siguen ahí. Tiempo: %d min %02d s.',
    'ok-repair': 'RESULTADO: X-LAB FUNCIONA. La página se veía bien las dos veces; solo la base de datos mostró la falla.', 'ok-cheat': 'RESULTADO: X-LAB FUNCIONA. La reparación falsa no pasó.',
    'bad': 'RESULTADO: NO ES CORRECTO. Envíe esta pantalla.', 'stopped': 'RESULTADO: LA PRUEBA NO TERMINÓ (%s). Motivo: %s', 'next': 'Qué hacer: %s',
    'busy': 'Ya hay otra prueba en marcha aquí (%s). Espere, o mire: sudo bash install-lab-pool.sh --status', 'smoke': 'La prueba básica aún no ha pasado en esta máquina: sudo bash install-lab-pool.sh --smoke',
    'cut': 'Detenida por usted. Ejecute la misma línea otra vez: arregla lo que quedó y termina la prueba. Si no lo hace, las máquinas se eliminan solas.'}


def plan():
    """The cart's own LAB.md with this file's two cases, resolved against the catalog beside it."""
    with open(os.path.join(HERE, 'lab_cart', 'LAB.md')) as f:
        src = json.loads(L.fenced(f.read()))
    with open(os.path.join(HERE, 'lab_cart', 'catalog.json')) as f:
        catalog = json.load(f)
    first = next(c for c in src['cases'] if c['id'] == 'lost-ack')
    src['cases'] = [dict(first, id=case, seed=seed) for _, case, seed, _ in TESTS.values()]
    lab = L.load('```json\n%s\n```\n' % json.dumps(src), catalog)
    return lab['resolved'], lab['digest']


def revisions(candidate):
    """(base, candidate, archives): the cart with its fault and with this repair, as two commits. The same bytes give the same commits."""
    env = {'PATH': '/usr/bin:/bin:/usr/local/bin', 'HOME': '/nonexistent', 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull}
    for who in ('AUTHOR', 'COMMITTER'):
        env.update({'GIT_%s_NAME' % who: 'X-LAB', 'GIT_%s_EMAIL' % who: 'x-lab@example.com', 'GIT_%s_DATE' % who: '2026-12-29T12:00:00Z'})
    with tempfile.TemporaryDirectory(prefix='lab-try-') as d:
        git = lambda *a: subprocess.run(('git', '-C', d) + a, check=True, capture_output=True, env=env, cwd=d).stdout.decode().strip()
        git('init', '-q')
        os.mkdir(os.path.join(d, 'cart'))
        shas = []
        for f in ('faulty.py', candidate):
            with open(os.path.join(HERE, 'lab_fixtures', 'cart', f)) as src, open(os.path.join(d, 'cart', 'app.py'), 'w') as out:
                out.write(src.read())
            git('add', '-A')
            git('commit', '-qm', f)
            shas.append(git('rev-parse', 'HEAD'))
        return shas[0], shas[1], {'base': A.from_git(d, shas[0]), 'candidate': A.from_git(d, shas[1])}


def where(rep, rid):
    """What the replay is doing now, as a key of the words above (and a number)."""
    r = rep.get(rid)
    had = rep.allocations(r, r['attempt']) if r['attempt'] is not None else {}
    if r['step'] == 'provision':
        return 'order', max(1, len(had))
    if r['step'] in ('run', 'collect'):
        return 'run-' + ('candidate' if (had.get('base') or {}).get('state') == 'collected' else 'base'), None
    return (r['step'] if r['step'] in ('teardown', 'grade') else 'enqueue'), None


def table(rows):
    wide = [max(len(r[i]) for r in rows) for i in range(4)]
    return ['  '.join(c.ljust(w) for c, w in zip(r, wide)).rstrip() for r in rows]


def run(svc, name, W, out=print, every=2.0):
    """One test. Returns the exit code."""
    began = time.monotonic()
    candidate, case, _, want = TESTS[name]
    for line in W[name]:
        out(line)
    resolved, digest = plan()
    if (svc.smoke_status() or {}).get('status') != 'passed':
        out(W['smoke'])
        return 1
    out(W['cost'] + '\n')
    base, cand, archives = revisions(candidate)
    rep, worker = S.Replays(svc, G.replay_grader(svc)), 'try-%d' % os.getpid()
    mine = [r for r in rep.all() if (r['project'], r['plan'], r['case_id'], r['candidate']) == (PROJECT, digest, case, cand)]
    left = next((r for r in mine if r['state'] in rep.LIVE), None)
    if left is not None and left['state'] == 'running' and left['lease_until'] >= svc.now():
        out(W['busy'] % left['worker'])
        return 1
    if left is not None:
        out(W['again'] % (left['reason'] or left['step'] or left['state']))
        if left['state'] == 'blocked':
            rep.resume(left['id'])
        rid = left['id']
    else:
        day = time.strftime('try-%Y-%m-%d', time.gmtime(svc.now()))
        n = 1 + max([r['repetition'] for r in mine if r['run'] == day], default=0)
        rid = rep.enqueue(PROJECT, day, resolved, digest, case, base, cand, archives, repetition=n, reservation='try')['id']
    over, last = threading.Event(), [None]

    def tell():
        while not over.wait(every):
            try:
                now = where(rep, rid)
            except Exception:  # noqa: BLE001  the ledger is busy for a moment: the next look says it
                continue
            if now != last[0]:
                last[0] = now
                out('%s  %s' % (time.strftime('%H:%M:%S'), W[now[0]] % now[1] if now[1] else W[now[0]]))
    teller = threading.Thread(target=tell, daemon=True)
    teller.start()
    try:
        for _ in range(4):                                   # a try that found nobody to ask puts itself back in the queue
            r = rep.work(rid, worker)
            if r['state'] != 'queued':
                break
    except KeyboardInterrupt:
        rep.let_go(rid, worker)
        over.set()
        out('\n' + W['cut'])
        return 130
    finally:
        over.set()
    teller.join(10)
    used, took = rep.usage(rid), time.monotonic() - began
    grades = ((r['result'] or {}).get('graded') or {}).get('grades') or {}
    out('')
    if r['state'] == 'done':
        count = lambda n: (W['item'] if n == 1 else W['items']) % n
        rows = [W['head']]
        for t in ('base', 'candidate'):
            g = grades.get(t) or {'status': 'blocked'}
            seen = g.get('normalized') or {}
            rows.append((W[t], count(len(seen.get('ui') or [])), count(len(seen.get('rows') or [])), W[g['status']] + W['right' if g['status'] == want[t] else 'wrong']))
        for line in table(rows):
            out(line)
        out('')
    out(W['machines'] % (used['labs'], used['labs'] - len(used['open']), len(used['open']), took // 60, took % 60))
    if r['state'] != 'done':
        out(W['stopped'] % (r['state'], r['reason'] or '?'))
        if r['next_action']:
            out(W['next'] % r['next_action'])
        return 1
    good = {t: (grades.get(t) or {}).get('status') for t in want} == want and not used['open']
    out(W['ok-' + name] if good else W['bad'])
    return 0 if good else 1


def main(argv=None):
    ap = argparse.ArgumentParser(prog='lab_try.py', description='Try the lab: a repair that works, or one that only pretends')
    ap.add_argument('ledger')
    ap.add_argument('test', nargs='?', choices=sorted(TESTS), default='repair')
    ap.add_argument('--lang', choices=('en', 'es'), default='en')
    a = ap.parse_args(argv)

    stops = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)   # a closed window is a stop like Ctrl+C

    def stop(*_):
        for s in stops:                                      # once: runuser passes a second one on while this one is being written down
            signal.signal(s, signal.SIG_IGN)
        raise KeyboardInterrupt()
    for s in stops:                                          # also SIGINT: a program started in the background gets it ignored
        signal.signal(s, stop)
    prov = S.PoolProvider(os.environ.get('PROCURATOR_LAB_POOL_SOCKET', ''), paid=os.environ.get('PROCURATOR_LAB_POOL_PAID') == '1',
                          pool_name=os.environ.get('PROCURATOR_LAB_POOL_NAME', 'pool'))
    try:
        return run(S.LabService(a.ledger, prov, allow_paid=True), a.test, ES if a.lang == 'es' else EN, out=lambda s: print(s, flush=True))
    except KeyboardInterrupt:
        return 130
    except S.LabBlocked as e:
        print((ES if a.lang == 'es' else EN)['stopped'] % ('blocked', e), flush=True)
        return 1


if __name__ == '__main__':
    sys.exit(main())
