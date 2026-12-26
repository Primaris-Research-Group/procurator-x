"""Preview 1 (PROCURATOR-X 0.3.0): what ships on, what stays off, and that the release says so. Needs nothing but this repository.

    python3 -m unittest discover -s tests

On in this preview: Builds and Master Runs on your machines and the workbench box, and the read-only project review page.
Off: the lab (X-LAB), parallel builders and the integration queue, multi-repository publishing, experiments, team schedules
and model-designed scenarios. Their code ships (it is tested here and in the add-on's suites), but nothing a running process
starts can dispatch them, and a plan that asks for the lab ends incomplete and says the lab is not in this preview.
"""
import ast
import json
import os
import re
import sys
import unittest
from pathlib import Path

X = Path(__file__).resolve().parents[1]
WEB, BUILDER, PLUGIN = X / 'integrations' / 'web', X / 'integrations' / 'builder', X / 'integrations' / 'web-plugin'
sys.path[:0] = [str(WEB), str(BUILDER)]

RELEASE = json.loads((X / 'RELEASE.json').read_text())
MANIFEST = json.loads((WEB / 'addons' / 'x.json').read_text())
PREVIEW = 'not available in this preview'
# The dormant modules: shipped and tested, but no entry point of the add-on may reach them in this preview.
DORMANT = {'coordinator': 'parallel builders and the integration queue', 'multirepo': 'multi-repository publishing',
           'experiments': 'optimization experiments', 'team': 'team roles and schedules'}
OFF = ('lab', 'parallel-builders', 'multi-repo-publishing', 'experiments', 'schedules', 'designed-scenarios')


def local_module(name):
    for d in (WEB, BUILDER):
        if (d / (name + '.py')).is_file():
            return d / (name + '.py')
    return None


def imports_of(path):
    """Every module a file imports, at any depth of the file (function-level imports included)."""
    out = set()
    for node in ast.walk(ast.parse(path.read_text(), str(path))):
        if isinstance(node, ast.Import):
            out |= {a.name.split('.')[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            out.add(node.module.split('.')[0])
    return out


def closure(entry_names):
    seen, todo = set(), [n for n in entry_names if local_module(n)]
    while todo:
        n = todo.pop()
        if n in seen:
            continue
        seen.add(n)
        todo += [m for m in imports_of(local_module(n)) if local_module(m) and m not in seen]
    return seen


def entry_points():
    """The add-on's entry points: its broker actions, its dashboard mixin, and the builder's worker and master."""
    names = {v.split(':')[0] for v in MANIFEST['broker']['actions'].values()}
    names.add(MANIFEST['dashboard']['mixin'].split(':')[0])
    return names | {'worker', 'master'}


class Release(unittest.TestCase):
    def test_the_release_and_the_manifest_say_the_same_thing(self):
        self.assertEqual((RELEASE['version'], RELEASE['channel']), ('0.3.10', 'preview'))
        self.assertEqual(RELEASE['requires']['procurator'], MANIFEST['requires']['core'])
        self.assertEqual(RELEASE['requires']['layer_api'], MANIFEST['requires']['layer_api'])
        self.assertEqual(tuple(RELEASE['preview']['off']), OFF)
        worker = re.search(r"^VERSION = '([^']+)'", (BUILDER / 'worker.py').read_text(), re.M).group(1)
        master = re.search(r"^VERSION = '([^']+)'", (BUILDER / 'master.py').read_text(), re.M).group(1)
        self.assertEqual((RELEASE['components']['builder-worker'], RELEASE['components']['builder-master']), (worker, master))
        for name in ('install-procurator-builder-server.sh', 'install-procurator-builder-wsl.sh'):
            self.assertIn('with worker %s' % worker, (BUILDER / 'dist' / name).read_text(), name + ' carries this worker')

    def test_the_core_range_is_what_ci_tested(self):
        """The range starts at the Core release X's CI is pinned on and stops before the next minor release, untested."""
        wf = (X / '.github' / 'workflows' / 'tests.yml').read_text()
        tested = re.search(r'Core release/(\d+)\.(\d+)\.(\d+)', wf)
        self.assertIsNotNone(tested, 'the CI pin names the Core release it is built on')
        major, minor, patch = (int(v) for v in tested.groups())
        self.assertEqual(MANIFEST['requires']['core'], '>=%d.%d.%d <%d.%d.0' % (major, minor, patch, major, minor + 1))

    def test_the_docs_describe_this_preview(self):
        doc = (X / 'docs' / 'preview-1.md').read_text()
        for want in ('0.3.10', 'What works', 'What is off', 'Known limits', 'Report a problem', 'install-x.sh --undo', MANIFEST['requires']['core']):
            self.assertIn(want, doc)
        guide = (X / 'docs' / 'tester-guide.md').read_text()
        for want in ('install-procurator-builder-server.sh', 'sudo procurator machine add workbench', '--builder', 'SHA256SUMS.txt', 'claude setup-token',
                     'add-repo', 'protected', 'install-x.sh --undo', 'x-report.sh'):
            self.assertIn(want, guide)
        readme = (X / 'README.md').read_text()
        self.assertIn('docs/preview-1.md', readme)
        self.assertIn('--branch v%s' % RELEASE['version'], readme)
        for f in (X / 'README.md', BUILDER / 'README.md', X / 'docs' / 'master-runs.md', BUILDER / 'install-server.sh.in', BUILDER / 'install-wsl.sh.in'):
            self.assertNotRegex(f.read_text(), r'deploy[- ]folder', '%s still sends testers to the owner\'s deploy folder' % f.name)


class Dormant(unittest.TestCase):
    def test_no_entry_point_reaches_a_dormant_module(self):
        reach = closure(entry_points())
        self.assertIn('lab_incidents', reach, 'control: the closure follows function-level imports (master_orchestrator -> lab_incidents)')
        self.assertIn('dashboard_projects', reach, 'control: the read-only project page is reached')
        for name, what in DORMANT.items():
            with self.subTest(name):
                self.assertTrue(local_module(name), '%s ships' % name)
                self.assertNotIn(name, reach, '%s (%s) is reachable from an entry point' % (name, what))

    def test_no_shipped_file_starts_a_dormant_module(self):
        pat = re.compile(r'\b(%s)(\.py|\.main|:broker_action)\b' % '|'.join(DORMANT))
        for f in MANIFEST['files'] + ['install-x.sh', 'x-terminal.sh']:
            p = X / f
            name = p.name
            if name.startswith('test_') or name.endswith('.md') or p.stem in DORMANT or p == WEB / 'addons' / 'x.json' or not p.is_file():
                continue
            with self.subTest(f):
                hits = [m.group(0) for m in pat.finditer(p.read_text(errors='replace'))]
                self.assertEqual(hits, [], '%s starts or names a dormant module as a program' % f)
        self.assertFalse(set(DORMANT) & {v.split(':')[0] for v in MANIFEST['broker']['actions'].values()}, 'no broker action is a dormant module')

    def test_the_designer_only_reports_and_replays(self):
        import lab_design
        env = {k: v for k, v in os.environ.items() if not k.startswith('PROCURATOR_LAB')}
        old = dict(os.environ)
        try:
            os.environ.clear()
            os.environ.update(env)
            st = lab_design.broker_action('lab_design', {'kind': 'status'}, True)
            self.assertEqual((st['provider'], st['ready']), ('disabled', False))
            self.assertIn(PREVIEW, st['why'])
            for kind in ('propose', 'design', 'promote', 'calibrate'):
                with self.subTest(kind), self.assertRaisesRegex(ValueError, 'kinds are status and replay'):
                    lab_design.broker_action('lab_design', {'kind': kind}, True)
        finally:
            os.environ.clear()
            os.environ.update(old)


class LabOff(unittest.TestCase):
    def test_an_enrolled_run_with_no_lab_on_the_controller_ends_incomplete_and_says_so(self):
        import master
        import master_orchestrator as MO
        saved = os.environ.pop('PROCURATOR_LAB_CONFIG', None)
        try:
            ans = MO.broker_action('master_orchestrate', {'kind': 'lab', 'candidate': 'c' * 40, 'base': 'b' * 40, 'run': 'd' * 16,
                                                         'repo': 'example-user/demo', 'round': 1, 'repaired': []}, True)
        finally:
            if saved is not None:
                os.environ['PROCURATOR_LAB_CONFIG'] = saved
        self.assertIn(PREVIEW, ans.get('error', ''), ans)
        chk, findings, parks = master.lab_outcome(ans, 'c' * 40, [], run='d' * 16, base='b' * 40, project='example-user/demo')
        self.assertEqual((chk['outcome'], findings, parks), ('incomplete', [], []))
        self.assertIn(PREVIEW, chk['reason'])
        self.assertEqual(master.normalize_spec({'goals': [{'id': 'g1', 'text': 'src/hello.txt says hola.'}], 'rigor': {'lab': 'required'}})['rigor']['lab'],
                         'required', 'the plan is still accepted: it simply cannot be verified in this preview')

    def test_the_plan_review_and_the_dashboard_say_so(self):
        src = (PLUGIN / 'master.mjs').read_text()
        lab_line = next((l for l in src.splitlines() if "R.lab === 'required'" in l), '')
        self.assertIn(PREVIEW, lab_line, 'the MASTER RUN REVIEW of an enrolled plan says the lab is not in this preview')
        dash = (WEB / 'dashboard_builds.py').read_text()
        self.assertIn('PREVIEW_OFF', dash)
        for words in ('the lab', 'parallel builders', 'multi-repository publishing', 'experiments', 'schedules', 'designed scenarios'):
            self.assertIn(words, dash)


if __name__ == '__main__':
    unittest.main()
