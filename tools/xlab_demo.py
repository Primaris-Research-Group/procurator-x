#!/usr/bin/env python3
"""Reviewer demo: what the invented cart really persisted when an add's acknowledgment is lost and the client retries.

    python3 -B tools/xlab_demo.py run --fixture fixed|faulty|overfit --case retry|restart|twice --seed N --out NEW_DIRECTORY

retry is the catalog's cart.retry.v1; restart is cart.restart.v1 (the app restarts between the commit and the retry); twice is
a public variant defined here: two intended adds of one SKU under distinct request ids, the first acknowledgment lost. PASS
needs exactly one persisted effect per distinct request id: a repeat of a request that changes nothing is expected, and rows
are counted in the store even when the page collapses them into one line.

One shipped synthetic fixture is copied as cart/app.py into a fresh temporary source and replayed by lab_cart/replay.py in an
isolated Python process. After that process exits, lab_grade.py grades the stored trace and SQLite store. NEW_DIRECTORY gets
trace.jsonl, store.sqlite3 and, last, receipt.json. Exit 0 is PASS, 1 an observed FAIL, 2 blocked or invalid (no verdict).
This is a local demonstration on public, synthetic inputs: it certifies no deployment and is not a blind trial.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

sys.dont_write_bytecode = True
WEB = Path(__file__).resolve().parents[1] / 'integrations' / 'web'
sys.path.insert(0, str(WEB))

import lab_grade as G  # noqa: E402

FIXTURES = ('fixed', 'faulty', 'overfit')                 # the only sources this tool ever runs
GRADER = 'persisted-once.v1'
TWICE = {'version': '1.0.0', 'steps': [                    # a public job variant: the second add is a new intent, not a retry
    {'op': 'add', 'sku': '$sku', 'qty': 1, 'lose_response': 1},
    {'op': 'add', 'sku': '$sku', 'qty': 1},
    {'op': 'view'}]}
# case: (catalog scenario, or None for TWICE; distinct requests the script makes; times the app boots)
CASES = {'retry': ('cart.retry.v1', 1, 1), 'restart': ('cart.restart.v1', 1, 2), 'twice': (None, 2, 1)}
EVIDENCE = ('trace.jsonl', 'store.sqlite3')


class Blocked(Exception):
    """No verdict can be given."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Blocked(message)


def contract(case):
    """The case the grader holds the run to: it refuses a script or grader spec that no longer matches. Scenarios and the
    grader are pinned by the lab's catalog; the twice variant is pinned by its own digest."""
    scenario = CASES[case][0]
    catalog = json.loads((WEB / 'lab_cart' / 'catalog.json').read_text())
    pinned = dict(catalog['scenarios'][scenario], id=scenario) if scenario else \
        {'id': 'xlab-demo.twice', 'version': TWICE['version'], 'digest': G.spec_digest(TWICE)}
    return {'scenario': pinned, 'grader': {'id': GRADER, 'digest': catalog['graders'][GRADER]['digest']}}


def replay(source, job, work):
    """Run the lab's replay over `source` (the fixture's bytes) in an isolated process; the directory holding its output."""
    app, raw = work / 'source' / 'cart' / 'app.py', work / 'raw'
    app.parent.mkdir(parents=True)
    app.write_bytes(source)
    (work / 'job.json').write_text(json.dumps(job))
    done = subprocess.run([sys.executable, '-I', '-B', str(WEB / 'lab_cart' / 'replay.py'), str(work / 'job.json'), str(work / 'source'), str(raw)],
                          cwd=work, env={'PATH': '/usr/bin:/bin'}, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    if done.returncode != 0 or not all((raw / name).is_file() for name in EVIDENCE):
        raise Blocked('the replay did not finish (exit %d)' % done.returncode)
    return raw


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
    rows = grade['normalized']['rows']
    kinds = [e['kind'] for e in events]
    at = [i for i, e in enumerate(events) if e['kind'] == 'commit' and e.get('method') == 'POST']
    posts = [events[i] for i in at]
    views = [e.get('lines') for e in events if e['kind'] == 'ui']
    if (kinds.count('lost'), kinds.count('retry')) != (1, 1) or len(posts) != distinct + 1 or posts[0]['rid'] != posts[1]['rid'] \
            or len({e['rid'] for e in posts}) != distinct:
        raise Blocked('the trace does not show one lost acknowledgment, one retry of that request and %d distinct request(s)' % distinct)
    if kinds.count('boot') != boots or (boots > 1 and 'boot' not in kinds[at[0]:at[1]]):
        raise Blocked('the trace does not show the restarts of this case')
    if not all(200 <= e['status'] < 300 for e in posts) or not views or views[-1] is None:
        raise Blocked('a request in the trace did not succeed')
    per_request = {}                                       # request id -> rows it changed, over all its attempts
    for e in posts:
        per_request[e['rid']] = per_request.get(e['rid'], 0) + e['changes']
    effects = sum(per_request.values())
    if effects != len(rows) or sorted(line['sku'] for line in views[-1]) != sorted({sku for sku, _ in rows}):
        raise Blocked('the trace and the store do not match')
    predicates = dict(grade['predicates'], one_effect_per_request=all(n == 1 for n in per_request.values()))
    return {'status': 'PASS' if grade['status'] == 'passed' and all(predicates.values()) else 'FAIL', 'rows': len(rows),
            'effects': effects, 'requests': len(per_request), 'effects_per_request': list(per_request.values()),
            'ui_lines': len(views[-1]), 'predicates': predicates, 'outcome_digest': grade['outcome_digest']}


def run(args):
    if args.seed < 0:
        raise Blocked('--seed is a non-negative integer')
    out = Path(args.out)
    if os.path.lexists(out):
        raise Blocked('--out already exists: previous results are never overwritten')
    source = (WEB / 'lab_fixtures' / 'cart' / (args.fixture + '.py')).read_bytes()
    pinned = contract(args.case)
    run_id = uuid.uuid4().hex
    job = {'scenario': {'id': pinned['scenario']['id'], 'version': pinned['scenario']['version']}, 'seed': args.seed,
           'run': {'id': run_id, 'clock_origin': 0}}
    if CASES[args.case][0] is None:
        job['variant'] = TWICE
    with tempfile.TemporaryDirectory() as tmp:
        raw = replay(source, job, Path(tmp))
        out.mkdir()
        for name in EVIDENCE:
            (out / name).write_bytes((raw / name).read_bytes())
    receipt = dict(judge(out, args.case, args.seed), synthetic=True, fixture=args.fixture, case=args.case, seed=args.seed,
                   run=run_id, source_sha256=hashlib.sha256(source).hexdigest())
    data = (json.dumps(receipt, indent=1, sort_keys=True) + '\n').encode()
    with open(out / 'receipt.json', 'xb') as f:
        f.write(data)
    return dict(receipt, receipt_sha256=hashlib.sha256(data).hexdigest())


def main(argv=None):
    parser = Parser(description='Synthetic cart retry evidence (public inputs, local only).')
    commands = parser.add_subparsers(dest='command', required=True)
    p = commands.add_parser('run', help='replay one shipped fixture and write its evidence')
    p.add_argument('--fixture', required=True, choices=FIXTURES)
    p.add_argument('--case', required=True, choices=sorted(CASES))
    p.add_argument('--seed', required=True, type=int)
    p.add_argument('--out', required=True, help='a directory that does not exist yet')
    try:
        if sys.version_info < (3, 12):
            raise Blocked('Python 3.12 or newer is required')
        summary = run(parser.parse_args(argv))
    except Exception as e:                                 # anything unexpected is no verdict, never a pass or a fail
        summary = {'status': 'BLOCKED', 'reason': str(e) if isinstance(e, Blocked) else '%s: %s' % (type(e).__name__, e)}
    print(json.dumps(summary, sort_keys=True))
    return {'PASS': 0, 'FAIL': 1}.get(summary['status'], 2)


if __name__ == '__main__':
    sys.exit(main())
