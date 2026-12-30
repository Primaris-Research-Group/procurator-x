#!/usr/bin/env python3
"""Reviewer demo: what the invented cart really persisted when an add's acknowledgment is lost and the client retries.

    python3 -B tools/xlab_demo.py run --fixture fixed|faulty|overfit --case retry|restart|twice --seed N --out NEW_DIRECTORY
    python3 -B tools/xlab_demo.py check --dir DIRECTORY --digest HEX_SHA256_OF_RECEIPT

retry is the catalog's cart.retry.v1; restart is cart.restart.v1 (the app is reloaded between the commit and the retry, in the
same process and over the same database connection: not a process restart, so memory kept outside the app's module survives);
twice is a public variant defined here: two intended adds of one SKU under distinct request ids, the first acknowledgment lost. PASS
needs exactly one persisted effect per distinct request id, and a store that holds exactly what those requests asked for (the
seed's SKU, one unit each): a repeat of a request that changes nothing is expected, and rows are counted in the store even when
the page collapses them into one line. A stored row's request id, when it has one, must be in this run's trace, so another
execution's store is refused, and a PASS needs one row under each id. Quantities and SKUs must be exactly what the grader reads
(it would take 1.5 units as 1).

One shipped synthetic fixture is copied as cart/app.py into a fresh temporary source and replayed by lab_cart/replay.py in an
isolated Python process. After that process exits, lab_grade.py grades the stored trace and SQLite store. NEW_DIRECTORY gets
trace.jsonl, store.sqlite3 and, last, receipt.json, which lists the other two by size and SHA-256 and names the source, case,
seed, driver, grader and tool that were measured.

Keep the printed receipt_sha256 somewhere else: check accepts a directory only if receipt.json has exactly those bytes, holds
nothing but the three regular files, and regrading them with this repository's current files gives the same receipt. It runs no
fixture and writes nothing into the directory. The receipt is not signed: the separately kept digest is what makes it evidence.

Exit 0 is PASS, 1 an observed FAIL, 2 blocked, invalid or incompatible evidence (no verdict).
This is a local demonstration on public, synthetic inputs: it certifies no deployment and is not a blind trial.
Walkthrough for reviewers and operators: docs/xlab-demo.md.
"""
import argparse
import collections
import hashlib
import json
import os
import random
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from urllib.parse import quote

sys.dont_write_bytecode = True
NO_CACHE = '/nonexistent/xlab-demo-no-bytecode'              # Python looks for cached bytecode here and finds none: what runs is the source
sys.pycache_prefix = NO_CACHE                               # that the receipt's digests are taken from (a stale .pyc of the same size and time is trusted)
WEB = Path(__file__).resolve().parents[1] / 'integrations' / 'web'
sys.path.insert(0, str(WEB))


def emit(summary):
    """Print the one JSON summary; the exit code it earns. A summary that cannot be written gives no verdict."""
    try:
        print(json.dumps(summary, sort_keys=True), flush=True)
    except OSError:
        return 2
    return {'PASS': 0, 'FAIL': 1}.get(summary['status'], 2)


try:
    import lab_grade as G  # noqa: E402
    MAX_TRACE, MAX_STORE = G.MAX_TRACE, G.MAX_STORE        # an empty or older file imports, and lacks these
except Exception as e:                                     # no grader, no verdict: a traceback would exit 1, as a FAIL does
    if __name__ != '__main__':
        raise
    sys.exit(emit({'status': 'BLOCKED', 'reason': 'the grader cannot be loaded (%s: %s)' % (type(e).__name__, e)}))

FIXTURES = ('fixed', 'faulty', 'overfit')                 # the only sources this tool ever runs
GRADER = 'persisted-once.v1'
TWICE = {'version': '1.0.0', 'steps': [                    # a public job variant: the second add is a new intent, not a retry
    {'op': 'add', 'sku': '$sku', 'qty': 1, 'lose_response': 1},
    {'op': 'add', 'sku': '$sku', 'qty': 1},
    {'op': 'view'}]}
# case: (catalog scenario, or None for TWICE; distinct requests the script makes; times the app boots)
CASES = {'retry': ('cart.retry.v1', 1, 1), 'restart': ('cart.restart.v1', 1, 2), 'twice': (None, 2, 1)}
EVIDENCE = ('trace.jsonl', 'store.sqlite3')
LIMITS = {'receipt.json': 64 * 1024, 'trace.jsonl': MAX_TRACE, 'store.sqlite3': MAX_STORE}
FORMAT = 'procurator-x/xlab-demo-receipt@1'
DRIVER = 'cart-client.v1'
TICK_MS = 700                                             # lab_cart/server.py: its clock moves this much per request
GUEST = ('replay.py', 'scenarios.py', 'server.py')         # the driver's files, digested as lab_cart/make_catalog.py does
REQUEST = ('method', 'path', 'rid')
# What the lab writes in each event beside kind, t and run (lab_cart/replay.py, server.py). The header is compared whole.
FIELDS = {'boot': (), 'request': REQUEST, 'commit': REQUEST + ('changes', 'status'), 'lost': REQUEST,
          'response': REQUEST + ('status',), 'retry': REQUEST + ('attempt',), 'ui': ('lines',)}


class Blocked(Exception):
    """No verdict can be given."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Blocked(message)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


# Taken when the tool and the grader are loaded: the receipt names the code that is running, not what the files hold later.
TOOL_SHA256 = sha256(Path(__file__).read_bytes())
GRADER_SHA256 = sha256(Path(G.__file__).read_bytes())


def shipped(fixture):
    return (WEB / 'lab_fixtures' / 'cart' / (fixture + '.py')).read_bytes()


def contract(case):
    """What the run is held to: it refuses a script, grader spec or driver that no longer matches. Scenarios, grader and driver
    are pinned by the lab's catalog; the twice variant is pinned by its own digest."""
    scenario = CASES[case][0]
    catalog = json.loads((WEB / 'lab_cart' / 'catalog.json').read_text())
    pinned = {'id': scenario, 'version': catalog['scenarios'][scenario]['version'], 'digest': catalog['scenarios'][scenario]['digest']} \
        if scenario else {'id': 'xlab-demo.twice', 'version': TWICE['version'], 'digest': G.spec_digest(TWICE)}
    driver = 'sha256:' + sha256(b''.join(name.encode() + b'\0' + (WEB / 'lab_cart' / name).read_bytes() + b'\0' for name in GUEST))
    if driver != catalog['executables'][DRIVER]['digest']:
        raise Blocked('the driver is not the one the catalog pins')
    return {'scenario': pinned, 'grader': {'id': GRADER, 'digest': catalog['graders'][GRADER]['digest']},
            'driver': {'id': DRIVER, 'digest': driver}}


def replay(source, job, work):
    """Run the lab's replay over `source` (the fixture's bytes) in an isolated process; the directory holding its output."""
    app, raw = work / 'source' / 'cart' / 'app.py', work / 'raw'
    app.parent.mkdir(parents=True)
    app.write_bytes(source)
    (work / 'job.json').write_text(json.dumps(job))
    done = subprocess.run([sys.executable, '-I', '-B', '-X', 'pycache_prefix=' + NO_CACHE, str(WEB / 'lab_cart' / 'replay.py'), str(work / 'job.json'), str(work / 'source'), str(raw)],
                          cwd=work, env={'PATH': '/usr/bin:/bin'}, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    if done.returncode != 0 or not all((raw / name).is_file() for name in EVIDENCE):
        raise Blocked('the replay did not finish (exit %d)' % done.returncode)
    return raw


def transcript(case, rids):
    """(kind, method, path, request id) of every event a replay of `case` traces, in order. rids: its adds' ids, in order."""
    def sent(method, path, rid, outcome='response'):
        return [(kind, method, path, rid) for kind in ('request', 'commit', outcome)]
    first, boot = ('POST', '/cart/items', rids[0]), ('boot', None, None, None)
    out = [('case', None, None, None), boot] + sent(*first, outcome='lost') + [boot] * (CASES[case][2] - 1)
    out += [('retry',) + first] + sent(*first)
    for rid in rids[1:]:
        out += sent('POST', '/cart/items', rid)
    return out + sent('GET', '/cart', None) + [('ui', None, None, None)]


def driver_draws(seed, run_id, adds):
    """What the pinned driver (lab_cart/replay.py) takes from the seed: the SKU every add asks for, one unit at a time, and
    the request id of each of its `adds` intended adds in this run."""
    rng = random.Random(seed)
    sku = 'W-%03d' % rng.randrange(1000)
    return sku, ['req-%s-%d-%08x' % (run_id, n, rng.getrandbits(32)) for n in range(1, adds + 1)]


def check_lab_fields(events, case, pinned, seed, run_id):
    """Blocked unless what the lab writes without asking the app is what this case and seed give: the header, the synthetic
    clock and the number of the retry. `events` are already in the order of the case."""
    header = {'kind': 'case', 'scenario': pinned['scenario']['id'], 'version': pinned['scenario']['version'],
              'script_digest': pinned['scenario']['digest'], 'variant': CASES[case][0] is None, 'seed': seed, 'run': run_id, 't': 0}
    if G.canon(events[0]) != G.canon(header):              # as JSON text: 17.0 is not the seed 17, nor 0 the flag false
        raise Blocked('the trace header is not the one of this case and seed')
    sent = 0
    for e in events:
        sent += e['kind'] == 'request'
        if type(e.get('t')) is not int or e['t'] != sent * TICK_MS:
            raise Blocked('the clock in the trace is not the lab clock of this case')
    if any(type(e.get('attempt')) is not int or e['attempt'] != 1 for e in events if e['kind'] == 'retry'):
        raise Blocked('the trace does not show a first retry')


def stored(path):
    """(sku, qty, request_id) of every row, with the values the file really holds. Opened as lab_grade.read_store opens it."""
    db = sqlite3.connect('file:%s?mode=ro&immutable=1' % quote(os.path.abspath(path)), uri=True)
    try:
        db.execute('PRAGMA trusted_schema=OFF')
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cart_items'").fetchone():
            return []
        return db.execute('SELECT sku, qty, request_id FROM cart_items ORDER BY id').fetchall()
    finally:
        db.close()


def judge(directory, case, seed):
    """Grade the stored files and recount from them. Blocked unless the trace and the store tell the same story."""
    pinned = contract(case)
    scenario, distinct, boots = CASES[case]
    spec = G.load_graders()[GRADER]
    files = {'trace': str(directory / 'trace.jsonl'), 'store': str(directory / 'store.sqlite3')}
    graded = {'seed': seed, 'scenario': pinned['scenario'], 'grader': pinned['grader']}
    expect = None
    if scenario is None:                                   # two intended adds: the grader must expect two, not one
        expect, graded['thresholds'] = {'rows': distinct}, {'max_mutations': distinct}
    grade = G.grade(graded, spec, files, expect=expect)
    if grade['status'] == 'blocked':
        raise Blocked('; '.join(grade['reasons']))
    events = G.read_trace(files['trace'])
    run_id = next(e for e in events if e['kind'] == 'case').get('run')
    if not isinstance(run_id, str) or not run_id or any(e.get('run') != run_id for e in events):
        raise Blocked('the trace does not carry one run id on every event')
    rows = grade['normalized']['rows']
    kinds = [e['kind'] for e in events]
    posts = [e for e in events if e['kind'] == 'commit' and e.get('method') == 'POST']
    views = [e.get('lines') for e in events if e['kind'] == 'ui']
    if not all(isinstance(e.get('rid'), str) and e['rid'] for e in posts):
        raise Blocked('an add in the trace has no request id')
    if not all(type(e.get('changes')) is int and e['changes'] >= 0 for e in events if e['kind'] == 'commit'):
        raise Blocked('a commit in the trace has no valid count of row changes')
    if (kinds.count('lost'), kinds.count('retry')) != (1, 1) or len(posts) != distinct + 1 or posts[0]['rid'] != posts[1]['rid'] \
            or len({e['rid'] for e in posts}) != distinct:
        raise Blocked('the trace does not show one lost acknowledgment, one retry of that request and %d distinct request(s)' % distinct)
    if kinds.count('boot') != boots:
        raise Blocked('the trace does not show the restarts of this case')
    if not all(type(e.get('status')) is int and 200 <= e['status'] < 300 for e in events if e['kind'] in ('commit', 'response')) \
            or not views or views[-1] is None:
        raise Blocked('a request in the trace did not succeed')
    rids = list(dict.fromkeys(e['rid'] for e in posts))
    if [tuple(e.get(k) for k in ('kind', 'method', 'path', 'rid')) for e in events] != transcript(case, rids):
        raise Blocked('the trace does not show the events of this case, in order and under one id per request')
    check_lab_fields(events, case, pinned, seed, run_id)
    if any(e.keys() != {'kind', 't', 'run', *FIELDS[e['kind']]} for e in events if e['kind'] != 'case'):
        raise Blocked('an event in the trace does not have the fields the lab writes')
    asked_sku, sent_ids = driver_draws(seed, run_id, distinct)
    if rids != sent_ids:
        raise Blocked('a request id in the trace is not the one the driver makes for this run and seed')
    if any(after['kind'] == 'response' and after['status'] != before['status'] for before, after in zip(events, events[1:])):
        raise Blocked('a response in the trace has another status than its commit')
    if any(e['changes'] for e in events if e['kind'] == 'commit' and e['method'] != 'POST'):
        raise Blocked('a view in the trace changed rows')    # only an add is asked to change the store
    per_request = {}                                       # request id -> rows it changed, over all its attempts
    for e in posts:
        per_request[e['rid']] = per_request.get(e['rid'], 0) + e['changes']
    effects = sum(per_request.values())
    held = stored(files['store'])
    if rows != [[sku, qty] for sku, qty, _ in held]:        # the grader casts: a unit and a half would count as one
        raise Blocked('the store holds a SKU or quantity that the grader does not read as it is')
    owners = collections.Counter(rid for _, _, rid in held if rid is not None)
    if not owners.keys() <= per_request.keys():
        raise Blocked('the store holds a row under a request id that is not in this trace')
    page = {}                                              # what the shipped carts show: one line per SKU, its largest quantity
    for sku, qty in rows:
        if qty > 0:
            page[sku] = max(qty, page.get(sku, qty))
    units = sum(qty for _, qty in rows if qty > 0)
    # Each row change is a stored row. A change without a new row (an add applied to a row already there) is believed only
    # when the store shows it, as more units than were asked for.
    changes_stored = effects == len(rows) or (len(rows) < effects <= units and units > distinct)
    lines = [{'sku': sku, 'qty': qty} for sku, qty in sorted(page.items())]
    if not changes_stored or G.canon(views[-1]) != G.canon(lines):     # as JSON text: true is not the quantity 1
        raise Blocked('the trace and the store do not match')
    as_requested = sorted(rows) == [[asked_sku, 1]] * distinct
    predicates = dict(grade['predicates'], one_effect_per_request=as_requested and all(n == 1 for n in per_request.values()))
    passed = grade['status'] == 'passed' and all(predicates.values())
    if passed and dict(owners) != per_request:             # a row without an id could come from any execution
        raise Blocked('the store does not hold one row under each request id of this trace')
    return {'run': run_id, 'status': 'PASS' if passed else 'FAIL', 'rows': len(rows),
            'units': units, 'effects': effects, 'requests': len(per_request), 'effects_per_request': list(per_request.values()),
            'ui_lines': len(views[-1]), 'predicates': predicates, 'outcome_digest': grade['outcome_digest']}


def receipt_for(raw, fixture, source, case, seed):
    """The receipt these raw bytes earn under this repository's files. They are graded from a private copy, so what is hashed
    is what is graded. `source` is the fixture's bytes: for a run, the very ones that were replayed."""
    pinned = contract(case)
    with tempfile.TemporaryDirectory() as tmp:
        for name in EVIDENCE:
            (Path(tmp) / name).write_bytes(raw[name])
        result = judge(Path(tmp), case, seed)
    return dict(result, format=FORMAT, synthetic=True, fixture=fixture, case=case, seed=seed,
                source_sha256=sha256(source), scenario=pinned['scenario'], driver=pinned['driver'],
                grader=dict(pinned['grader'], code_sha256=GRADER_SHA256),
                tool_sha256=TOOL_SHA256,
                files={name: {'bytes': len(raw[name]), 'sha256': sha256(raw[name])} for name in EVIDENCE})


def encode(receipt):
    return (json.dumps(receipt, indent=1, sort_keys=True) + '\n').encode()


def holds_result(directory):
    """Has a run written here: a complete result, or the raw files of a blocked one?"""
    return os.path.lexists(directory / 'receipt.json') or all(os.path.lexists(directory / name) for name in EVIDENCE)


def write_new(path, data):
    """`path`, in the directory this run made, appears whole or not at all: a full disk or an interrupted run never leaves a
    truncated file under that name."""
    part = path.with_name('.%s.part' % path.name)
    try:
        with open(part, 'xb') as f:
            f.write(data)
        os.replace(part, path)                              # after the close, which can report a full disk too
    finally:
        part.unlink(missing_ok=True)


def run(args):
    if args.seed < 0:
        raise Blocked('--seed is a non-negative integer')
    out = Path(args.out)
    if os.path.lexists(out):
        raise Blocked('--out already exists: previous results are never overwritten')
    where = out.resolve()
    if where.is_relative_to(WEB):
        raise Blocked('--out is inside the supplied sources')
    if any(holds_result(parent) for parent in where.parents):   # one more entry and check refuses that result
        raise Blocked('--out is inside a previous result, which is never written into')
    source = shipped(args.fixture)
    pinned = contract(args.case)
    job = {'scenario': {'id': pinned['scenario']['id'], 'version': pinned['scenario']['version']}, 'seed': args.seed,
           'run': {'id': uuid.uuid4().hex, 'clock_origin': 0}}
    if CASES[args.case][0] is None:
        job['variant'] = TWICE
    with tempfile.TemporaryDirectory() as tmp:
        done = replay(source, job, Path(tmp))
        raw = {name: (done / name).read_bytes() for name in EVIDENCE}
    out.mkdir()
    for name in EVIDENCE:
        write_new(out / name, raw[name])
    receipt = receipt_for(raw, args.fixture, source, args.case, args.seed)
    data = encode(receipt)
    write_new(out / 'receipt.json', data)                   # last: a directory without it is not evidence
    return dict(receipt, receipt_sha256=sha256(data))


def read_plain(directory_fd, name):
    """The bytes of one regular file directly in the open directory: no link is followed, nothing oversized is read."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Blocked('%s is not a regular file' % name)
        with open(fd, 'rb', closefd=False) as f:
            data = f.read(LIMITS[name] + 1)
    finally:
        os.close(fd)
    if len(data) > LIMITS[name]:
        raise Blocked('%s is too large' % name)
    return data


def check(args):
    """Recheck a result directory against a receipt digest kept apart from it. Reads only; runs no fixture."""
    want = args.digest.lower()
    if not re.fullmatch('[0-9a-f]{64}', want):
        raise Blocked('--digest is the 64 hex digits of a SHA-256')
    directory = os.open(Path(args.dir), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if sorted(os.listdir(directory)) != sorted(LIMITS):
            raise Blocked('the directory must hold exactly %s' % ', '.join(sorted(LIMITS)))
        data = read_plain(directory, 'receipt.json')
        args.receipt_sha256 = sha256(data)                  # reported even when the evidence is refused
        if args.receipt_sha256 != want:
            raise Blocked('receipt.json does not have the supplied digest')
        raw = {name: read_plain(directory, name) for name in EVIDENCE}
    finally:
        os.close(directory)
    receipt = json.loads(data)
    if receipt['format'] != FORMAT or receipt['fixture'] not in FIXTURES or receipt['case'] not in CASES or type(receipt['seed']) is not int:
        raise Blocked('receipt.json is not a receipt of this tool')
    for name in EVIDENCE:
        if receipt['files'][name] != {'bytes': len(raw[name]), 'sha256': sha256(raw[name])}:
            raise Blocked('%s is not the file the receipt lists' % name)
    expected = receipt_for(raw, receipt['fixture'], shipped(receipt['fixture']), receipt['case'], receipt['seed'])
    if encode(expected) != data:
        differ = sorted(k for k in set(expected) | set(receipt) if expected.get(k) != receipt.get(k))
        raise Blocked('the receipt is not what its files and this repository give (differs in: %s)' % (', '.join(differ) or 'encoding'))
    return dict(expected, receipt_sha256=want)


def main(argv=None):
    parser = Parser(description='Synthetic cart retry evidence (public inputs, local only).')
    commands = parser.add_subparsers(dest='command', required=True)
    p = commands.add_parser('run', help='replay one shipped fixture and write its evidence')
    p.add_argument('--fixture', required=True, choices=FIXTURES)
    p.add_argument('--case', required=True, choices=sorted(CASES))
    p.add_argument('--seed', required=True, type=int)
    p.add_argument('--out', required=True, help='a directory that does not exist yet')
    p = commands.add_parser('check', help='recheck a result directory against its separately kept receipt digest')
    p.add_argument('--dir', required=True)
    p.add_argument('--digest', required=True, help='SHA-256 of receipt.json, as run printed it')
    args = None
    try:
        if sys.version_info < (3, 12):
            raise Blocked('Python 3.12 or newer is required')
        args = parser.parse_args(argv)
        summary = {'run': run, 'check': check}[args.command](args)
    except Exception as e:                                 # anything unexpected is no verdict, never a pass or a fail
        summary = {'status': 'BLOCKED', 'reason': str(e) if isinstance(e, Blocked) else '%s: %s' % (type(e).__name__, e)}
        if getattr(args, 'receipt_sha256', None):
            summary['receipt_sha256'] = args.receipt_sha256
    return emit(summary)


if __name__ == '__main__':
    sys.exit(main())
