"""LAB.md: an immutable lab plan (X-LAB packet 05). Standard library only.

A LAB.md holds exactly one fenced JSON object (```json or ~~~json). Prose around it is for people: it is never read, never run
and not part of the digest. No other fenced block is allowed, and nothing in the JSON is executed: images, scenarios, graders,
drivers and held-out suites are named from the controller's approved catalog, which resolves each name to an immutable digest.

    parse(text)                 -> the source object (strict: unknown or missing fields, duplicate keys, bad types fail)
    resolve(source, catalog)    -> the resolved plan: every reference checked and pinned to its catalog digest, defaults explicit
    canonical(resolved)         -> its canonical bytes;  digest(resolved) -> sha256 hex of them (what the owner approves)
    load(text, catalog)         -> {'source', 'resolved', 'canonical', 'digest'}: all of the above, or LabError before anything exists
    from_canonical(text)        -> (resolved, digest) for stored canonical bytes; refuses anything that is not canonical
    check_current(text, catalog) -> {'current': bool, 'changes': [...]}: the catalog moved under an approved plan (image, grader...)
    render(resolved)            -> LAB.md text that parses and resolves back to the same digest
    case_description(resolved, case_id, catalog) -> what a builder may see about a case: never expected results or held-out data

Version migration: see migrate(). A plan written for a newer format is refused; an older one is migrated step by step to the
current format before it is resolved, and the digest is always taken over the current, resolved form. A migration that changes
what a plan means therefore changes its digest, and the owner must approve it again.
"""
import hashlib
import json
import math
import re
import sys
from datetime import datetime, timezone

CURRENT = 1
FORMAT = 'procurator-x/lab@1'
MAX_BYTES = 64 * 1024
ID = re.compile(r'^[a-z0-9][a-z0-9-]{0,62}$')
REF = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$')
DIG = re.compile(r'^sha256:[0-9a-f]{64}$')
HEX64 = re.compile(r'^[0-9a-f]{64}$')
WHEN = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$')
FENCE = re.compile(r'^(?P<f>```+|~~~+)[ \t]*(?P<info>[^\n`]*)$')
EGRESS = ('none', 'fixture-only')          # nothing else exists in v1: an open or listed-host network is refused
DATA = ('synthetic-only',)
DELIVERY = ('draft-pr',)
BASELINE = ('any', 'pass', 'fail')
# Fields that would carry something to run. None is part of LAB.md: say so plainly instead of "unknown field".
EXEC_WORDS = ('command', 'commands', 'cmd', 'script', 'scripts', 'run', 'exec', 'shell', 'entrypoint', 'setup', 'install',
              'before', 'after', 'hook', 'hooks', 'dockerfile', 'image_build')

TOP = {'version': True, 'goal': True, 'template': True, 'provider': True, 'designer': True, 'data': True, 'network': True,
       'cases': True, 'evidence': True, 'limits': True, 'clean_rounds': True, 'delivery': True,
       'holdout_suite': False, 'deadline': False}
CASE = {'id': True, 'seed': True, 'scenario': True, 'grader': True, 'required': True,
        'enabled': False, 'driver': False, 'predicates': False, 'thresholds': False, 'expect_baseline': False}
LIMITS = ('concurrent_labs', 'allocation_minutes', 'total_usd', 'repair_attempts', 'artifact_mb', 'retention_days')


class LabError(ValueError):
    """The plan is refused. Nothing was created."""


# --------------------------------------------------------------------------------------------------------------- parsing
def _no_dupes(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise LabError('Duplicate key %r in the JSON.' % k)
        out[k] = v
    return out


def _no_nan(word):
    raise LabError('%s is not a number LAB.md accepts.' % word)


def fenced(text):
    """The one JSON block's text. Exactly one fence, tagged json; no other fenced block anywhere."""
    if not isinstance(text, str):
        raise LabError('LAB.md is text.')
    if len(text.encode('utf-8')) > MAX_BYTES:
        raise LabError('LAB.md is larger than %d KiB.' % (MAX_BYTES // 1024))
    blocks, cur = [], None
    for n, line in enumerate(text.split('\n'), 1):
        m = FENCE.match(line.strip()) if not line.startswith('    ') else None
        if cur is None and m:
            cur = {'fence': m.group('f'), 'info': m.group('info').strip().lower(), 'line': n, 'body': []}
        elif cur is not None and line.strip() == cur['fence'] and not line.startswith('    '):
            blocks.append(cur)
            cur = None
        elif cur is not None:
            cur['body'].append(line)
    if cur is not None:
        raise LabError('The fenced block that starts on line %d is not closed.' % cur['line'])
    if len(blocks) != 1:
        raise LabError('LAB.md holds exactly one fenced block (the JSON plan); found %d. Owner commands or scripts are not part of a lab plan.' % len(blocks))
    if blocks[0]['info'] != 'json':
        raise LabError('The fenced block is tagged %r; it must be json. Nothing in LAB.md is run.' % (blocks[0]['info'] or 'nothing'))
    return '\n'.join(blocks[0]['body'])


def parse(text):
    """The source object of a LAB.md, migrated to the current format, with its fields checked (not yet its references)."""
    body = fenced(text)
    try:
        obj = json.loads(body, object_pairs_hook=_no_dupes, parse_constant=_no_nan)
    except LabError:
        raise
    except ValueError as e:
        raise LabError('The JSON does not parse: %s.' % e)
    if not isinstance(obj, dict):
        raise LabError('The plan is one JSON object.')
    return shape(migrate(obj))


# --------------------------------------------------------------------------------------------------------------- migration
# {from_version: function(plan) -> plan of from_version + 1}. Rules:
#   1. version is an integer; a version newer than CURRENT is refused (this X is older than the plan).
#   2. Each step is a pure function and the steps run in order up to CURRENT; a version without a step is refused.
#   3. The digest is taken after migration and resolution, over the current format only; there is no per-version digest.
#   4. A step that only renames or restates must leave the resolved plan unchanged, so earlier approvals stay valid.
#      A step that changes meaning changes the digest, and the owner approves the plan again.
MIGRATIONS = {}


def migrate(obj):
    v = obj.get('version')
    if isinstance(v, bool) or not isinstance(v, int):
        raise LabError('version is a whole number (this X writes version %d).' % CURRENT)
    if v > CURRENT:
        raise LabError('This plan is LAB.md version %d; this X reads up to version %d. Update X before using it.' % (v, CURRENT))
    while v < CURRENT:
        step = MIGRATIONS.get(v)
        if not step:
            raise LabError('LAB.md version %d has no migration to version %d.' % (v, v + 1))
        obj = step(dict(obj))
        if obj.get('version') != v + 1:
            raise LabError('The migration from version %d did not produce version %d.' % (v, v + 1))
        v += 1
    return obj


# --------------------------------------------------------------------------------------------------------------- field checks
def _fields(obj, spec, where):
    for k in obj:
        if k in spec:
            continue
        if str(k).lower() in EXEC_WORDS:
            raise LabError('%s: %r would be something to run. LAB.md runs nothing: executables are named from the approved catalog only.' % (where, k))
        raise LabError('%s: unknown field %r. LAB.md version %d has %s.' % (where, k, CURRENT, ', '.join(spec)))
    missing = [k for k, need in spec.items() if need and k not in obj]
    if missing:
        raise LabError('%s: missing %s.' % (where, ', '.join(missing)))


def _int(v, name, lo, hi):
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise LabError('%s is a whole number from %d to %d.' % (name, lo, hi))
    return v


def _num(v, name, lo, hi, lo_open=False):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v > hi or v < lo or (lo_open and v <= lo):
        raise LabError('%s is a number %s %s and at most %s.' % (name, 'above' if lo_open else 'from', lo, hi))
    return float(v)


def _ref(v, name):
    if not isinstance(v, str) or not REF.match(v):
        raise LabError('%s is a catalog name (letters, digits, . _ -).' % name)
    return v


def shape(obj):
    """Field names, kinds and basic ranges, independent of the catalog."""
    _fields(obj, TOP, 'plan')
    if not isinstance(obj['goal'], str) or not ID.match(obj['goal']):
        raise LabError('goal is a goal id (lower-case letters, digits and -).')
    for k in ('template', 'provider', 'designer'):
        _ref(obj[k], k)
    if obj['data'] not in DATA:
        raise LabError('data must be %s: labs use synthetic data only.' % ' or '.join(DATA))
    if obj['network'] not in EGRESS:
        raise LabError('network %r is refused: a lab reaches %s, never an open network or named outside hosts.' % (obj['network'], ' or '.join(EGRESS)))
    if obj['delivery'] not in DELIVERY:
        raise LabError('delivery must be %s: merging stays with the owner.' % ' or '.join(DELIVERY))
    if not isinstance(obj['cases'], list) or not obj['cases']:
        raise LabError('cases is a list of at least one case.')
    seen = set()
    for i, c in enumerate(obj['cases']):
        if not isinstance(c, dict):
            raise LabError('cases[%d] is an object.' % i)
        _fields(c, CASE, 'case %s' % (c.get('id') if isinstance(c.get('id'), str) else i))
        if not isinstance(c['id'], str) or not ID.match(c['id']):
            raise LabError('A case id is lower-case letters, digits and -.')
        if c['id'] in seen:
            raise LabError('Duplicate case id %r.' % c['id'])
        seen.add(c['id'])
        _int(c['seed'], 'case %s seed' % c['id'], 0, 2 ** 31 - 1)
        _ref(c['scenario'], 'case %s scenario' % c['id'])
        _ref(c['grader'], 'case %s grader' % c['id'])
        if not isinstance(c['required'], bool) or not isinstance(c.get('enabled', True), bool):
            raise LabError('case %s: required and enabled are true or false.' % c['id'])
        if c['required'] and c.get('enabled', True) is False:
            raise LabError('case %s is required and disabled: a required case cannot be switched off. Make it optional first.' % c['id'])
        if c.get('driver') is not None:
            _ref(c['driver'], 'case %s driver' % c['id'])
        if c.get('expect_baseline', 'any') not in BASELINE:
            raise LabError('case %s: expect_baseline is %s.' % (c['id'], ', '.join(BASELINE)))
        if 'predicates' in c and (not isinstance(c['predicates'], list) or not c['predicates'] or len(set(map(str, c['predicates']))) != len(c['predicates'])):
            raise LabError('case %s: predicates is a non-empty list without repeats.' % c['id'])
        if 'thresholds' in c and not isinstance(c['thresholds'], dict):
            raise LabError('case %s: thresholds is an object.' % c['id'])
    if not any(c['required'] for c in obj['cases']):
        raise LabError('At least one case is required: a lab with only optional cases cannot verify anything.')
    if obj.get('holdout_suite') is not None:
        _ref(obj['holdout_suite'], 'holdout_suite')
    ev = obj['evidence']
    if not isinstance(ev, list) or not ev or len(set(map(str, ev))) != len(ev):
        raise LabError('evidence is a non-empty list of evidence kinds without repeats.')
    if 'cleanup-receipt' not in ev:
        raise LabError('evidence must include cleanup-receipt: a run is not complete until its lab is accounted for.')
    lim = obj['limits']
    if not isinstance(lim, dict):
        raise LabError('limits is an object.')
    _fields(lim, {k: True for k in LIMITS}, 'limits')
    if obj.get('deadline') is not None and (not isinstance(obj['deadline'], str) or not WHEN.match(obj['deadline'])):
        raise LabError('deadline is a UTC time like 2027-01-31T17:00:00Z.')
    return obj


# --------------------------------------------------------------------------------------------------------------- resolution
def resolve(src, catalog, now=None):
    """Check every reference against the approved catalog and pin it to its digest. Budget and deadline are checked here."""
    cat = catalog or {}

    def get(kind, name, what):
        e = (cat.get(kind) or {}).get(name)
        if not isinstance(e, dict):
            raise LabError('%s %r is not in the approved catalog.' % (what, name))
        return e
    tpl = get('templates', src['template'], 'template')
    if not DIG.match(str(tpl.get('image'))):
        raise LabError('template %r has no pinned image digest in the catalog.' % src['template'])
    prov = get('providers', src['provider'], 'provider')
    if src['provider'] not in (tpl.get('providers') or []):
        raise LabError('template %r does not run on provider %r.' % (src['template'], src['provider']))
    if src['network'] not in (prov.get('egress') or []):
        raise LabError('provider %r does not offer network %r.' % (src['provider'], src['network']))
    if src['designer'] not in (cat.get('designers') or []):
        raise LabError('designer %r is not in the approved catalog.' % src['designer'])
    kinds = cat.get('evidence_kinds') or []
    for k in src['evidence']:
        if k not in kinds:
            raise LabError('evidence kind %r is not in the approved catalog.' % k)
    caps = cat.get('limits') or {}
    lim = src['limits']
    limits = {'concurrent_labs': _int(lim['concurrent_labs'], 'limits.concurrent_labs', 1, int(prov.get('max_concurrent_labs', 1))),
              'allocation_minutes': _int(lim['allocation_minutes'], 'limits.allocation_minutes', 1, int(prov.get('max_allocation_minutes', 60))),
              'total_usd': round(_num(lim['total_usd'], 'limits.total_usd', 0, float(caps.get('total_usd', 0)), lo_open=True), 2),
              'repair_attempts': _int(lim['repair_attempts'], 'limits.repair_attempts', 0, int(caps.get('repair_attempts', 2))),
              'artifact_mb': _int(lim['artifact_mb'], 'limits.artifact_mb', 1, int(caps.get('artifact_mb', 50))),
              'retention_days': _int(lim['retention_days'], 'limits.retention_days', 1, int(caps.get('retention_days', 7)))}
    lo, hi = (caps.get('clean_rounds') or [2, 2])[:2]
    clean = _int(src['clean_rounds'], 'clean_rounds', int(lo), int(hi))
    if src.get('deadline') is not None and now is not None:
        when = datetime.strptime(src['deadline'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc).timestamp()
        if when <= now:
            raise LabError('deadline %s has passed.' % src['deadline'])
    cases = []
    for c in src['cases']:
        sc = get('scenarios', c['scenario'], 'case %s scenario' % c['id'])
        if c['scenario'] not in (tpl.get('scenarios') or []):
            raise LabError('case %s: scenario %r is not part of template %r.' % (c['id'], c['scenario'], src['template']))
        if c['grader'] not in (sc.get('graders') or []):
            raise LabError('case %s: grader %r is not approved for scenario %r.' % (c['id'], c['grader'], c['scenario']))
        gr = get('graders', c['grader'], 'case %s grader' % c['id'])
        s_lo, s_hi = (sc.get('seeds') or [0, -1])[:2]
        if not s_lo <= c['seed'] <= s_hi:
            raise LabError('case %s: seed %d is outside the approved synthetic seeds %d-%d for %s.' % (c['id'], c['seed'], s_lo, s_hi, c['scenario']))
        driver = None
        if c.get('driver') is not None:
            ex = (cat.get('executables') or {}).get(c['driver'])
            if not isinstance(ex, dict) or c['driver'] not in (sc.get('drivers') or []) or not DIG.match(str(ex.get('digest'))):
                raise LabError('case %s: driver %r is not an approved executable for %s.' % (c['id'], c['driver'], c['scenario']))
            driver = {'id': c['driver'], 'digest': ex['digest']}
        allp = list(gr.get('predicates') or [])
        preds = sorted(c.get('predicates') or allp)
        bad = [p for p in preds if p not in allp]
        if bad:
            raise LabError('case %s: predicate %s is not offered by grader %s.' % (c['id'], ', '.join(map(repr, bad)), c['grader']))
        th = {}
        spec = gr.get('thresholds') or {}
        for k, v in (c.get('thresholds') or {}).items():
            if k not in spec:
                raise LabError('case %s: grader %s has no threshold %r.' % (c['id'], c['grader'], k))
            th[k] = _num(v, 'case %s threshold %s' % (c['id'], k), spec[k][0], spec[k][1])
        for k, (t_lo, t_hi, dflt) in spec.items():
            th.setdefault(k, float(dflt))
        for k in ('digest',):
            if not DIG.match(str(sc.get(k))) or not DIG.match(str(gr.get(k))):
                raise LabError('case %s: scenario or grader has no pinned digest in the catalog.' % c['id'])
        cases.append({'id': c['id'], 'seed': c['seed'], 'required': c['required'], 'enabled': c.get('enabled', True),
                      'expect_baseline': c.get('expect_baseline', 'any'),
                      'scenario': {'id': c['scenario'], 'version': str(sc.get('version')), 'digest': sc['digest']},
                      'grader': {'id': c['grader'], 'digest': gr['digest']}, 'driver': driver, 'predicates': preds, 'thresholds': th})
    hold = None
    if src.get('holdout_suite') is not None:
        h = get('holdout_suites', src['holdout_suite'], 'holdout_suite')
        if not DIG.match(str(h.get('digest'))) or not set(h.get('scenarios') or []) <= set(tpl.get('scenarios') or []):
            raise LabError('holdout_suite %r does not fit template %r.' % (src['holdout_suite'], src['template']))
        hold = {'id': src['holdout_suite'], 'digest': h['digest']}
    return {'format': FORMAT, 'version': CURRENT, 'goal': src['goal'], 'template': {'id': src['template'], 'image': tpl['image']},
            'provider': src['provider'], 'designer': src['designer'], 'data': src['data'], 'network': src['network'],
            'deadline': src.get('deadline'), 'cases': sorted(cases, key=lambda c: c['id']), 'holdout_suite': hold,
            'evidence': sorted(src['evidence']), 'limits': limits, 'clean_rounds': clean, 'delivery': src['delivery']}


def canonical(resolved):
    return json.dumps(resolved, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def digest(resolved):
    return hashlib.sha256(canonical(resolved)).hexdigest()


def load(text, catalog, now=None):
    src = parse(text)
    res = resolve(src, catalog, now)
    return {'source': src, 'resolved': res, 'canonical': canonical(res), 'digest': digest(res)}


# --------------------------------------------------------------------------------------------------------------- stored plans
RESOLVED_KEYS = ('format', 'version', 'goal', 'template', 'provider', 'designer', 'data', 'network', 'deadline', 'cases',
                 'holdout_suite', 'evidence', 'limits', 'clean_rounds', 'delivery')


def from_canonical(text):
    """(resolved, digest) for canonical bytes kept by the controller. Anything that is not exactly canonical is refused."""
    raw = text.encode('ascii') if isinstance(text, str) else bytes(text)
    if len(raw) > MAX_BYTES:
        raise LabError('A stored plan is at most %d KiB.' % (MAX_BYTES // 1024))
    try:
        res = json.loads(raw.decode('ascii'), object_pairs_hook=_no_dupes, parse_constant=_no_nan)
    except (UnicodeDecodeError, ValueError) as e:
        raise LabError('A stored plan is canonical ASCII JSON: %s.' % e)
    if not isinstance(res, dict) or tuple(sorted(res)) != tuple(sorted(RESOLVED_KEYS)) or res.get('format') != FORMAT:
        raise LabError('Not a resolved LAB.md version %d plan.' % CURRENT)
    if canonical(res) != raw:
        raise LabError('Not canonical bytes: the controller stores plans exactly as canonical() writes them.')
    shape(to_source(res))               # the same field rules as a fresh plan
    pins = [res['template'].get('image')] + [c['scenario'].get('digest') for c in res['cases']] + [c['grader'].get('digest') for c in res['cases']]
    pins += [c['driver'].get('digest') for c in res['cases'] if c.get('driver')] + ([res['holdout_suite'].get('digest')] if res.get('holdout_suite') else [])
    if not all(DIG.match(str(x)) for x in pins):
        raise LabError('A stored plan pins every image, scenario, grader, driver and held-out suite to a sha256 digest.')
    return res, digest(res)


def to_source(resolved):
    """The LAB.md source that resolves to this plan (references by name, every default written out)."""
    out = {k: resolved[k] for k in ('goal', 'provider', 'designer', 'data', 'network', 'evidence', 'clean_rounds', 'delivery')}
    out.update({'version': CURRENT, 'template': resolved['template']['id'], 'limits': dict(resolved['limits'])})
    if resolved.get('deadline') is not None:
        out['deadline'] = resolved['deadline']
    if resolved.get('holdout_suite'):
        out['holdout_suite'] = resolved['holdout_suite']['id']
    out['cases'] = []
    for c in resolved['cases']:
        s = {'id': c['id'], 'seed': c['seed'], 'scenario': c['scenario']['id'], 'grader': c['grader']['id'], 'required': c['required'],
             'enabled': c['enabled'], 'expect_baseline': c['expect_baseline'], 'predicates': list(c['predicates']), 'thresholds': dict(c['thresholds'])}
        if c.get('driver'):
            s['driver'] = c['driver']['id']
        out['cases'].append(s)
    return out


def check_current(text, catalog):
    """Does an approved plan still resolve to itself under today's catalog? An image, scenario, grader, driver or held-out suite
    whose digest moved makes it stale: its approval no longer covers what would run."""
    res, d = from_canonical(text)
    try:
        now_res = resolve(shape(to_source(res)), catalog)
    except LabError as e:
        return {'current': False, 'digest': d, 'changes': ['no longer valid: %s' % e]}
    changes = []
    if now_res['template']['image'] != res['template']['image']:
        changes.append('template %s image %s -> %s' % (res['template']['id'], res['template']['image'], now_res['template']['image']))
    for a, b in zip(res['cases'], now_res['cases']):
        for part in ('scenario', 'grader', 'driver'):
            if a[part] != b[part]:
                changes.append('case %s %s %s changed' % (a['id'], part, (a[part] or {}).get('id')))
    if res['holdout_suite'] != now_res['holdout_suite']:
        changes.append('holdout_suite changed')
    if not changes and digest(now_res) != d:
        changes.append('the catalog changes what this plan resolves to')
    return {'current': not changes, 'digest': d, 'changes': changes}


def render(resolved, note=None):
    """LAB.md text for a resolved plan; parsing and resolving it gives the same digest."""
    body = json.dumps(to_source(resolved), indent=2, sort_keys=True, ensure_ascii=False)
    head = '# LAB.md (version %d)\n\n%s\n\n' % (CURRENT, note or 'Generated by the controller. The JSON below is the whole plan; nothing here is run.')
    return head + '```json\n' + body + '\n```\n'


# --------------------------------------------------------------------------------------------------------------- what a builder sees
def case_description(resolved, case_id, catalog):
    """A case as a builder or designer may see it: the scenario's public summary and steps, the seed and the predicate names.
    Never the scenario's private expectations, grader thresholds, grader internals or anything about the held-out suite."""
    c = next((x for x in resolved['cases'] if x['id'] == case_id), None)
    if c is None:
        raise LabError('No case %r in this plan.' % case_id)
    pub = ((catalog.get('scenarios') or {}).get(c['scenario']['id']) or {}).get('public') or {}
    return {'case': c['id'], 'scenario': {'id': c['scenario']['id'], 'version': c['scenario']['version']},
            'summary': str(pub.get('summary') or ''), 'steps': [str(s) for s in pub.get('steps') or []],
            'seed': c['seed'], 'checks': list(c['predicates']), 'required': c['required'], 'evidence': list(resolved['evidence'])}


def main(argv):
    """python3 lab_plan.py LAB.md catalog.json  -> the plan's digest and canonical bytes, or why it is refused (exit 2)."""
    if len(argv) != 3:
        print('usage: lab_plan.py LAB.md catalog.json', file=sys.stderr)
        return 2
    try:
        with open(argv[1], encoding='utf-8') as f:
            text = f.read()
        with open(argv[2], encoding='utf-8') as f:
            cat = json.load(f)
        lab = load(text, cat, now=datetime.now(timezone.utc).timestamp())
    except (OSError, ValueError) as e:
        print('refused: %s' % e, file=sys.stderr)
        return 2
    print(lab['digest'])
    print(lab['canonical'].decode('ascii'))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
