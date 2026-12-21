#!/usr/bin/env python3
"""CI helper for X's workflow (S00). Standard library only.

A green job must mean that the named suites ran, with real test counts, no failures and no unexplained skips. This
helper runs each suite in-process and writes one JSON summary per suite; the `required` job reads them all.

  suites.py run --name NAME --dir DIR [--discover START] [--min N] [--no-skips]
               [--allow-skip 'module.Class.test_or_glob=reason' ...] [MODULE ...]
      Run unittest modules (or discovery) from DIR. Fails on any failure or error, a module that does not import,
      fewer than N tests, or a skip that is not allowed by name with a reason (--no-skips allows none).
  suites.py manifest --manifest x.json --dir integrations/web [BASE_MODULE ...]
      Print BASE_MODULE plus every integrations/web/test_*.py the add-on manifest ships. Fails if one is missing.
  suites.py tap --name NAME [--min N] [--allow-skip 'test name=reason' ...] [--allow-todo 'test name=reason' ...]
      Read `node --test --test-reporter=tap` output, echo it, and summarise it the same way. A TODO test counts like a
      skip: it fails the suite unless it is allowed by name with a reason.
  suites.py aggregate --dir RESULTS --needs-json JSON --expect a,b,c
      Fail unless every job succeeded and every expected suite left a passing summary with tests in it.

Summaries go to $CI_RESULTS, or $RUNNER_TEMP/ci-results, never into the checkout.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path


def results_dir():
    base = os.environ.get('CI_RESULTS') or os.path.join(os.environ.get('RUNNER_TEMP') or tempfile.gettempdir(), 'ci-results')
    Path(base).mkdir(parents=True, exist_ok=True)
    return Path(base)


def parse_allow(items):
    allow = []
    for item in items or []:
        pattern, sep, reason = item.partition('=')
        if not sep or not pattern.strip() or not reason.strip():
            raise SystemExit('--allow-skip needs PATTERN=REASON, got %r' % item)
        allow.append((pattern.strip(), reason.strip()))
    return allow


def allowed(test_id, allow):
    return next((reason for pattern, reason in allow if fnmatch.fnmatchcase(test_id, pattern)), None)


def finish(summary, problems):
    summary['problems'] = problems
    summary['ok'] = not problems
    out = results_dir() / ('%s.json' % summary['name'])
    out.write_text(json.dumps(summary, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    todo = summary.get('todo') or []
    line = '%s: %d tests, %d failures, %d errors, %d skipped (%d allowed)%s%s' % (
        summary['name'], summary['tests'], summary['failures'], summary['errors'], len(summary['skipped']),
        sum(1 for s in summary['skipped'] if s['allowed']),
        ', %d TODO (%d allowed)' % (len(todo), sum(1 for s in todo if s['allowed'])) if todo else '',
        '' if not problems else ' -- FAIL: ' + '; '.join(problems))
    print(line, file=sys.stderr)
    step = os.environ.get('GITHUB_STEP_SUMMARY')
    if step:
        with open(step, 'a', encoding='utf-8') as fh:
            fh.write('- %s %s\n' % ('✅' if not problems else '❌', line))
            for s in summary['skipped']:
                fh.write('  - skipped `%s`: %s%s\n' % (s['id'], s['reason'], '' if s['allowed'] else ' (NOT ALLOWED)'))
            for s in summary.get('todo') or []:
                fh.write('  - TODO `%s`: %s%s\n' % (s['id'], s['reason'], '' if s['allowed'] else ' (NOT ALLOWED)'))
    return 0 if not problems else 1


def cmd_run(a):
    root = Path(a.dir).resolve()
    if not root.is_dir():
        raise SystemExit('No such directory: %s' % a.dir)
    os.chdir(root)
    sys.path[:0] = [str(root)]
    loader = unittest.TestLoader()
    if a.discover:
        start = (root / a.discover).resolve()
        if start != root:
            sys.path.insert(0, str(start))
        suite = loader.discover(str(start), top_level_dir=str(start))
    else:
        if not a.modules:
            raise SystemExit('Name the modules to run, or use --discover.')
        suite = loader.loadTestsFromNames(a.modules)
    allow = [] if a.no_skips else parse_allow(a.allow_skip)
    result = unittest.TextTestRunner(stream=sys.stderr, verbosity=2).run(suite)
    skipped = []
    for test, reason in result.skipped:
        tid = test.id()
        why = allowed(tid, allow)
        skipped.append({'id': tid, 'reason': reason, 'allowed': why is not None, 'allowed_because': why})
    summary = {'name': a.name, 'kind': 'unittest', 'dir': a.dir, 'modules': a.modules or ['discover:' + a.discover],
               'tests': result.testsRun, 'failures': len(result.failures) + len(result.unexpectedSuccesses),
               'errors': len(result.errors), 'skipped': skipped}
    problems = []
    if result.failures or result.unexpectedSuccesses:
        problems.append('%d failing test(s)' % summary['failures'])
    if result.errors:
        problems.append('%d error(s), import errors included' % len(result.errors))
    if result.testsRun < a.min:
        problems.append('only %d test(s) ran; at least %d are expected' % (result.testsRun, a.min))
    bad = [s['id'] for s in skipped if not s['allowed']]
    if bad:
        problems.append('%d skip(s) not allowed: %s' % (len(bad), ', '.join(bad[:5]) + (' …' if len(bad) > 5 else '')))
    return finish(summary, problems)


def cmd_manifest(a):
    m = json.loads(Path(a.manifest).read_text(encoding='utf-8'))
    prefix = a.dir.rstrip('/') + '/'
    mods, missing = list(a.base), []
    for f in m.get('files', []):
        if f.startswith(prefix) and re.fullmatch(r'test_[A-Za-z0-9_]+\.py', f[len(prefix):]):
            name = f[len(prefix):-3]
            if not Path(f).is_file():
                missing.append(f)
            if name not in mods:
                mods.append(name)
    for name in a.base:
        if not (Path(prefix) / (name + '.py')).is_file():
            missing.append(prefix + name + '.py')
    if missing:
        print('The manifest or the base list names test files that are not there: %s' % ', '.join(missing), file=sys.stderr)
        return 1
    print(' '.join(mods))
    return 0


TAP_COUNT = re.compile(r'^# (tests|suites|pass|fail|cancelled|skipped|todo) (\d+)\s*$')
TAP_SKIP = re.compile(r'^\s*ok \d+ - (.*?) # SKIP\b(.*)$')
TAP_TODO = re.compile(r'^\s*(?:not )?ok \d+ - (.*?) # TODO\b(.*)$')


def cmd_tap(a):
    counts, skipped, todo = {}, [], []
    allow = parse_allow(a.allow_skip)
    allow_todo = parse_allow(a.allow_todo)
    for line in sys.stdin:
        sys.stdout.write(line)
        m = TAP_COUNT.match(line)
        if m and not line.startswith(' '):
            counts[m.group(1)] = int(m.group(2))
        s = TAP_SKIP.match(line)
        if s:
            name, why = s.group(1).strip(), s.group(2).strip()
            ok = allowed(name, allow)
            skipped.append({'id': name, 'reason': why or 'no reason given', 'allowed': ok is not None, 'allowed_because': ok})
        t = TAP_TODO.match(line)
        if t:
            name, why = t.group(1).strip(), t.group(2).strip()
            ok = allowed(name, allow_todo)
            todo.append({'id': name, 'reason': why or 'no reason given', 'allowed': ok is not None, 'allowed_because': ok})
    summary = {'name': a.name, 'kind': 'node-tap', 'tests': counts.get('tests', 0),
               'failures': counts.get('fail', 0) + counts.get('cancelled', 0), 'errors': 0, 'skipped': skipped,
               'todo': todo}
    problems = []
    if 'tests' not in counts:
        problems.append('no TAP summary: the test run did not finish')
    if summary['failures']:
        problems.append('%d failing or cancelled test(s)' % summary['failures'])
    if summary['tests'] < a.min:
        problems.append('only %d test(s) ran; at least %d are expected' % (summary['tests'], a.min))
    if counts.get('skipped', 0) != len(skipped):
        problems.append('TAP reports %d skip(s) but %d were named' % (counts.get('skipped', 0), len(skipped)))
    bad = [s['id'] for s in skipped if not s['allowed']]
    if bad:
        problems.append('%d skip(s) not allowed: %s' % (len(bad), ', '.join(bad[:5])))
    if counts.get('todo', 0) != len(todo):
        problems.append('TAP reports %d TODO test(s) but %d were named' % (counts.get('todo', 0), len(todo)))
    bad = [s['id'] for s in todo if not s['allowed']]
    if bad:
        problems.append('%d TODO test(s) not allowed: %s' % (len(bad), ', '.join(bad[:5])))
    return finish(summary, problems)


def cmd_aggregate(a):
    problems = []
    try:
        needs = json.loads(a.needs_json or '{}')
    except ValueError:
        needs = None
        problems.append('the job results could not be read')
    for job, info in sorted((needs or {}).items()):
        if (info or {}).get('result') != 'success':
            problems.append('job %s finished as %s' % (job, (info or {}).get('result')))
    found = {}
    for p in sorted(Path(a.dir).glob('**/*.json')) if Path(a.dir).is_dir() else []:
        try:
            s = json.loads(p.read_text(encoding='utf-8'))
            found[s['name']] = s
        except (ValueError, KeyError):
            problems.append('unreadable summary %s' % p.name)
    rows = []
    for name in [n for n in a.expect.split(',') if n]:
        s = found.get(name)
        if s is None:
            problems.append('suite %s left no summary: it did not run' % name)
            rows.append('| %s | not run | | | |' % name)
            continue
        if not s.get('ok'):
            problems.append('suite %s failed: %s' % (name, '; '.join(s.get('problems') or ['no reason recorded'])))
        if not s.get('tests'):
            problems.append('suite %s ran no tests' % name)
        rows.append('| %s | %s | %d | %d | %d |' % (name, 'ok' if s.get('ok') else 'FAIL', s.get('tests', 0),
                                                 s.get('failures', 0) + s.get('errors', 0), len(s.get('skipped', []))))
    text = '\n'.join(['### Required check', '', '| Suite | Result | Tests | Failed | Skipped |', '|---|---|---|---|---|']
                     + rows + [''] + ['- ' + p for p in problems] + [''])
    print(text)
    step = os.environ.get('GITHUB_STEP_SUMMARY')
    if step:
        with open(step, 'a', encoding='utf-8') as fh:
            fh.write(text)
    return 1 if problems else 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('run')
    r.add_argument('--name', required=True)
    r.add_argument('--dir', required=True)
    r.add_argument('--discover')
    r.add_argument('--min', type=int, default=1)
    r.add_argument('--no-skips', action='store_true')
    r.add_argument('--allow-skip', action='append', default=[])
    r.add_argument('modules', nargs='*')
    m = sub.add_parser('manifest')
    m.add_argument('--manifest', required=True)
    m.add_argument('--dir', required=True)
    m.add_argument('base', nargs='*')
    t = sub.add_parser('tap')
    t.add_argument('--name', required=True)
    t.add_argument('--min', type=int, default=1)
    t.add_argument('--allow-skip', action='append', default=[])
    t.add_argument('--allow-todo', action='append', default=[])
    g = sub.add_parser('aggregate')
    g.add_argument('--dir', required=True)
    g.add_argument('--needs-json', default='{}')
    g.add_argument('--expect', required=True)
    a = p.parse_args(argv)
    return {'run': cmd_run, 'manifest': cmd_manifest, 'tap': cmd_tap, 'aggregate': cmd_aggregate}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
