#!/usr/bin/env python3
"""Reviewer demo: what the invented cart really persisted when an add's acknowledgment is lost and the client retries.

    python3 -B tools/xlab_demo.py run --fixture fixed|faulty|overfit --case retry --seed N --out NEW_DIRECTORY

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
CASES = {'retry': ('cart.retry.v1', 'persisted-once.v1')}
EVIDENCE = ('trace.jsonl', 'store.sqlite3')


class Blocked(Exception):
    """No verdict can be given."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Blocked(message)


def contract(case):
    """The case as the lab's catalog pins it: the grader refuses a script or grader spec that no longer matches."""
    scenario, grader = CASES[case]
    catalog = json.loads((WEB / 'lab_cart' / 'catalog.json').read_text())
    return {'scenario': dict(catalog['scenarios'][scenario], id=scenario), 'grader': {'id': grader, 'digest': catalog['graders'][grader]['digest']}}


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
    spec = G.load_graders()[pinned['grader']['id']]
    files = {'trace': str(directory / 'trace.jsonl'), 'store': str(directory / 'store.sqlite3')}
    grade = G.grade({'seed': seed, 'scenario': pinned['scenario'], 'grader': pinned['grader']}, spec, files)
    if grade['status'] == 'blocked':
        raise Blocked('; '.join(grade['reasons']))
    events = G.read_trace(files['trace'])
    rows = grade['normalized']['rows']
    posts = [e for e in events if e['kind'] == 'commit' and e.get('method') == 'POST']
    views = [e.get('lines') for e in events if e['kind'] == 'ui']
    if [sum(e['kind'] == k for e in events) for k in ('lost', 'retry')] != [1, 1] or len(posts) != 2 or posts[0]['rid'] != posts[1]['rid']:
        raise Blocked('the trace does not show one lost acknowledgment and one retry of the same request')
    if not all(200 <= e['status'] < 300 for e in posts) or not views or views[-1] is None:
        raise Blocked('a request in the trace did not succeed')
    effects = sum(e['changes'] for e in posts)
    if effects != len(rows) or sorted(line['sku'] for line in views[-1]) != sorted({sku for sku, _ in rows}):
        raise Blocked('the trace and the store do not match')
    return {'status': 'PASS' if grade['status'] == 'passed' else 'FAIL', 'rows': len(rows), 'effects': effects,
            'ui_lines': len(views[-1]), 'predicates': grade['predicates'], 'outcome_digest': grade['outcome_digest']}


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
