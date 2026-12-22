"""install-x.sh against a PROCURATOR core checkout (Dec 3, the layer seam): core decides whether it takes the add-on; an install
saves what it replaces; --undo puts the box back as it was; --remove takes the add-on off. Nothing here needs root or a box:
PROCURATOR_INSTALL_X_TEST makes the script skip the root check and the restart.

    PROCURATOR_CORE_DIR=/path/to/procurator-core python3 -m unittest discover -s tests
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

X = Path(__file__).resolve().parents[1]
CORE = os.environ.get('PROCURATOR_CORE_DIR')


@unittest.skipUnless(CORE and Path(CORE, 'integrations/web/addons.py').is_file(), 'set PROCURATOR_CORE_DIR to a procurator-core checkout')
class InstallX(unittest.TestCase):
    def setUp(self):
        self.td = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.td, True)
        self.dest = self.td / 'opt'
        shutil.copytree(CORE, self.dest, ignore=shutil.ignore_patterns('.git', 'node_modules', '__pycache__'))
        self.inst = self.td / 'instance.env'
        self.inst.write_text('INSTALL_DIR=%s\nDOMAIN=\nTIMEZONE=\n' % self.dest)
        self.files = json.loads((X / 'integrations/web/addons/x.json').read_text())['files']

    def run_x(self, *args, env_extra=None):
        env = dict(os.environ, PROCURATOR_INSTALL_X_TEST='1', PROCURATOR_INSTANCE_ENV=str(self.inst),
                   PROCURATOR_ADDON_BACKUPS=str(self.td / 'backups'), PROCURATOR_STATE=str(self.td / 'no-state'),
                   PROCURATOR_LANG_FILE=str(self.td / 'no-language'))
        env.update(env_extra or {})
        return subprocess.run(['bash', str(X / 'install-x.sh')] + list(args), env=env, capture_output=True, text=True)

    def test_installing_x_switches_its_conversations_on_and_removing_it_switches_them_off(self):
        """v0.4.0 MA-03: with a PROCURATOR that has conversations, the X install turns on conversations and shared_recall (two
        agents sharing context); --remove turns them off. An older PROCURATOR has nothing to switch and installs as before."""
        feats = self.dest / 'integrations/web/features.py'
        state = self.td / 'state'
        state.mkdir()
        env = dict(os.environ, PROCURATOR_STATE=str(state))
        listing = subprocess.run(['python3', str(feats), 'list'], capture_output=True, text=True, env=env).stdout if feats.exists() else ''
        has = bool(re.search(r'^shared_recall +(on|off) ', listing, re.M))
        r = self.run_x(env_extra={'PROCURATOR_STATE': str(state)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        on = json.loads((state / 'features.json').read_text())['on'] if (state / 'features.json').exists() else {}
        if not has:
            self.assertEqual(on, {}, 'a PROCURATOR without conversations: nothing switched')
            return
        self.assertEqual(on, {'conversations': True, 'shared_recall': True})
        self.assertIn('/x in Telegram', r.stdout)
        r = self.run_x('--remove', env_extra={'PROCURATOR_STATE': str(state)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(json.loads((state / 'features.json').read_text())['on'], {})
        # 0.3.2 meets MA-03: on a Spanish server the conversation lines are in Spanish too.
        self.inst.write_text(self.inst.read_text() + 'PROCURATOR_LANGUAGE=es\n')
        r = self.run_x(env_extra={'PROCURATOR_STATE': str(state)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('conversaciones activadas: hable con PROCURATOR-X con /x en Telegram', r.stdout)
        self.assertNotIn('/x in Telegram', r.stdout)
        r = self.run_x('--remove', env_extra={'PROCURATOR_STATE': str(state)})
        self.assertIn('conversaciones desactivadas', r.stdout)
        self.assertNotIn('conversations off', r.stdout)

    def switches(self, state):
        """The switches that are on in this state folder; None when this PROCURATOR has no conversations to switch."""
        feats = self.dest / 'integrations/web/features.py'
        if not feats.exists():
            return None
        out = subprocess.run(['python3', str(feats), 'list'], capture_output=True, text=True, env=dict(os.environ, PROCURATOR_STATE=str(state))).stdout
        return {l.split()[0] for l in out.splitlines() if l.split()[1:2] == ['on']} if re.search(r'^shared_recall +(on|off) ', out, re.M) else None

    def test_removing_x_turns_off_what_needs_its_conversations_too(self):
        """0.4.0 (Dec 22): features.py refuses to turn a switch off while another one needs it. With the progress email or the run
        controls on, --remove and --undo left all of them on. They go off in the order that is accepted: what needs, then what is needed."""
        state = self.td / 'state'
        if self.switches(state) is None:
            self.skipTest('this PROCURATOR has no feature switches')
        feats, env = str(self.dest / 'integrations/web/features.py'), {'PROCURATOR_STATE': str(state)}
        for finish in ('--remove', '--undo'):
            with self.subTest(finish):
                self.assertEqual(self.run_x(env_extra=env).returncode, 0)
                for name in ('progress_drafts', 'controls'):
                    subprocess.run(['python3', feats, 'on', name], check=True, capture_output=True, env=dict(os.environ, **env))
                self.assertEqual(self.switches(state), {'conversations', 'shared_recall', 'progress_drafts', 'controls'})
                r = self.run_x(finish, env_extra=env)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(self.switches(state), set(), r.stdout)
                self.assertIn('conversations off', r.stdout)

    def test_an_update_from_an_x_without_conversations_and_back(self):
        """0.4.0 (Dec 22): 0.3.4 -> 0.4.0 in place, then --undo: the files, the tool contracts and the switches are 0.3.4's again.
        --undo used to leave both agents switched on (an X was still installed) and 0.4.0's own tool in the tool contracts.
        Undoing a second install of an X that has conversations leaves them on."""
        state = self.td / 'state'
        if self.switches(state) is None:
            self.skipTest('this PROCURATOR has no feature switches')
        env = {'PROCURATOR_STATE': str(state)}
        old = self.td / 'older-x'                                          # this X as it was before conversations: no roles, no tool, no module
        shutil.copytree(X, old, ignore=shutil.ignore_patterns('.git', 'node_modules', '__pycache__'))
        man, con = old / 'integrations/web/addons/x.json', old / 'integrations/web/connectors/builds.json'
        m = json.loads(man.read_text())
        for k in ('conversation_roles', 'context_providers'):
            del m[k]
        m['files'] = [f for f in m['files'] if 'controls' not in f and 'run_context' not in f]
        man.write_text(json.dumps(m, indent=1))
        c = json.loads(con.read_text()); del c['tools']['run_change_propose']; con.write_text(json.dumps(c, indent=1))
        sh = old / 'install-x.sh'; self.assertIn('\nx_conversations on\n', sh.read_text())
        sh.write_text(sh.read_text().replace('\nx_conversations on\n', '\n'))
        contract = self.dest / 'integrations/web-plugin/openclaw.plugin.json'

        def restart():                                                     # what the installer's restart does to the files
            g = subprocess.run(['python3', str(self.dest / 'integrations/web/addons.py'), 'generate'], capture_output=True, text=True, cwd=self.dest)
            self.assertEqual(g.returncode, 0, g.stdout + g.stderr)

        def tree():
            return {str(p.relative_to(self.dest)): p.read_bytes() for p in self.dest.rglob('*') if p.is_file() and '__pycache__' not in p.parts}
        r = subprocess.run(['bash', str(sh)], capture_output=True, text=True, env=dict(
            os.environ, PROCURATOR_INSTALL_X_TEST='1', PROCURATOR_INSTANCE_ENV=str(self.inst), PROCURATOR_ADDON_BACKUPS=str(self.td / 'backups'),
            PROCURATOR_LANG_FILE=str(self.td / 'no-language'), **env))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        restart()
        self.assertEqual(self.switches(state), set(), 'the older X switches nothing on')
        before = tree()
        r = self.run_x(env_extra=env); restart()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.switches(state), {'conversations', 'shared_recall'})
        self.assertIn('"run_change_propose"', contract.read_text())
        self.assertEqual(self.run_x(env_extra=env).returncode, 0)          # the same X once more, and back: still an X with conversations
        r = self.run_x('--undo', env_extra=env); restart()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.switches(state), {'conversations', 'shared_recall'}, 'one install back is this X again')
        self.assertIn('"run_change_propose"', contract.read_text())
        r = self.run_x('--undo', env_extra=env); restart()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.switches(state), set(), 'the older X has no conversations')
        self.assertNotIn('"run_change_propose"', contract.read_text())
        after = tree()
        self.assertEqual(sorted(set(before) ^ set(after)), [])
        self.assertEqual([f for f in before if before[f] != after[f]], [])

    def test_undo_and_remove_take_x_tools_out_of_the_tool_contracts(self):
        """0.3.1: the PROCURATOR installer declares an add-on's tools in the plugin's tool contracts (addons.py generate) and
        never takes a name out. The install gate found openclaw.plugin.json different after --undo. Both --undo and --remove
        now leave it byte for byte as the release has it."""
        contract = self.dest / 'integrations/web-plugin/openclaw.plugin.json'
        original = contract.read_bytes()
        gen = lambda: subprocess.run(['python3', str(self.dest / 'integrations/web/addons.py'), 'generate'], capture_output=True, text=True, cwd=self.dest)
        for finish in ('--undo', '--remove'):
            self.assertEqual(self.run_x().returncode, 0)
            g = gen()                                                      # what the installer's restart does
            self.assertEqual(g.returncode, 0, g.stdout + g.stderr)
            self.assertIn('"build_prepare"', contract.read_text())
            r = self.run_x(finish)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            gen()                                                          # the restart again, with X gone
            self.assertEqual(contract.read_bytes(), original, finish + ' left X tool names in the tool contracts')

    def test_it_speaks_the_language_the_box_has(self):
        """0.3.2: nobody is asked twice: the language file the web broker keeps, else what was chosen while installing."""
        lang = self.td / 'language'
        run = lambda *a: subprocess.run(['bash', str(X / 'install-x.sh')] + list(a), capture_output=True, text=True, env=dict(
            os.environ, PROCURATOR_INSTALL_X_TEST='1', PROCURATOR_INSTANCE_ENV=str(self.inst), PROCURATOR_ADDON_BACKUPS=str(self.td / 'backups'), PROCURATOR_LANG_FILE=str(lang), PROCURATOR_STATE=str(self.td / 'no-state')))
        self.assertIn('STOP:\033[0m PROCURATOR-X is not installed on this box.', run('--remove').stderr)
        self.inst.write_text(self.inst.read_text() + 'PROCURATOR_LANGUAGE=es\n')
        self.assertIn('ALTO:\033[0m PROCURATOR-X no está instalado en este servidor.', run('--remove').stderr)
        r = run()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('PROCURATOR-X está instalado.', r.stdout)
        self.assertNotIn('PROCURATOR-X is installed', r.stdout)
        lang.write_text('en\n')                                             # what the owner has chosen since wins
        self.assertIn('PROCURATOR-X is off this box.', run('--remove').stdout)

    def test_remove_and_undo_finish_when_the_switches_cannot_be_turned_off(self):
        """0.4.0 (Dec 22): `features.py off` refused (an ordinary user; a state folder that cannot be written) ended --remove under
        set -e after the files were gone and before the restart and the last message. Both now finish and say what to run."""
        if not (self.dest / 'integrations/web/features.py').exists():
            self.skipTest('this PROCURATOR has no feature switches')
        blocked = self.td / 'a-file'
        blocked.write_text('not a folder\n')
        env = {'PROCURATOR_STATE': str(blocked / 'state')}
        for finish, last in (('--remove', 'PROCURATOR-X is off this box.'), ('--undo', None)):
            self.assertEqual(self.run_x(env_extra=env).returncode, 0)
            r = self.run_x(finish, env_extra=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('conversations could not be switched off: sudo procurator features off shared_recall', r.stdout)
            if last:
                self.assertIn(last, r.stdout)
            self.assertFalse((self.dest / 'integrations/web/addons/x.json').exists(), finish + ' left the add-on in place')

    def test_the_window_opens_with_its_name(self):
        """0.3.3: the wordmark and what the window does, in the box's language; plain text when nobody looks at a terminal."""
        self.assertTrue(self.run_x().stdout.startswith('\n  PROCURATOR-X\n  Add-on setup\n\n'))
        self.inst.write_text(self.inst.read_text() + 'PROCURATOR_LANGUAGE=es\n')
        self.assertTrue(self.run_x('--undo').stdout.startswith('\n  PROCURATOR-X\n  Deshacer la última instalación\n\n'))
        for f in ('install-x.sh', 'integrations/builder/install-server.sh.in', 'integrations/builder/install-wsl.sh.in'):
            self.assertIn("printf '\\n  %sPROCURATOR-%s%sX%s\\n", (X / f).read_text(), f)

    def test_every_message_is_written_twice(self):
        text = (X / 'install-x.sh').read_text().replace('\\\n', ' ')
        said = re.findall(r'(?<![\w-])(?:say|fail) "((?:\$\([^)]*\)|[^"\\]|\\.)*)"(\s+"((?:\$\([^)]*\)|[^"\\]|\\.)*)")?', text)
        said = [x for x in said if x[0] != '$answer']                        # Core's own answer, as Core wrote it
        self.assertGreater(len(said), 16)
        for en, second, es in said:
            self.assertTrue(second, 'no Spanish: ' + en[:80])
            self.assertEqual(sorted(re.findall(r'\$\{?[A-Za-z_1]+', en)), sorted(re.findall(r'\$\{?[A-Za-z_1]+', es)), en[:80])

    def test_install_undo_remove(self):
        self.assertFalse((self.dest / 'integrations/web/addons/x.json').exists(), 'core alone carries no X file')
        before = (self.dest / 'integrations/web-plugin/package.json').read_bytes()
        r = self.run_x()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('ok: x fits PROCURATOR', r.stdout)
        for f in self.files:
            self.assertEqual((self.dest / f).read_bytes(), (X / f).read_bytes(), f)
        self.assertEqual((self.dest / 'integrations/web-plugin/package.json').read_bytes(), before, 'nothing outside the list is touched')
        r = subprocess.run(['python3', str(self.dest / 'integrations/web/addons.py'), 'list'], capture_output=True, text=True)
        self.assertIn('layer interface', r.stdout)
        # a second install over the first saves the X files it replaces; --undo then puts those back
        (self.dest / self.files[1]).write_text('changed on the box\n')
        self.assertEqual(self.run_x().returncode, 0)
        r = self.run_x('--undo')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.dest / self.files[1]).read_text(), 'changed on the box\n')
        # --undo of the first install: the box is core alone again
        r = self.run_x('--undo')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for f in self.files:
            self.assertFalse((self.dest / f).exists(), f)
        self.assertEqual(self.run_x('--undo').returncode, 1, 'nothing left to undo')
        # install again, then remove
        self.assertEqual(self.run_x().returncode, 0)
        r = self.run_x('--remove')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for f in self.files:
            self.assertFalse((self.dest / f).exists(), f)

    def test_a_core_that_does_not_take_it_is_left_untouched(self):
        pkg = self.dest / 'integrations/web-plugin/package.json'
        d = json.loads(pkg.read_text()); d['version'] = '0.40.0'; pkg.write_text(json.dumps(d))
        r = self.run_x()
        self.assertEqual(r.returncode, 1)
        self.assertIn('this box runs 0.40.0', r.stderr)
        for f in self.files:
            self.assertFalse((self.dest / f).exists(), f)
        self.assertFalse((self.td / 'backups').exists())


    def test_a_core_without_a_capability_the_add_on_needs_is_left_untouched(self):
        """v0.4.0 MA-00: a manifest that needs a Core capability this Core lacks is refused before anything is copied. A Core
        from before capabilities (0.58.6 and older) ignores the key, which is why such a release also narrows its range."""
        xcopy = self.td / 'x'
        shutil.copytree(X, xcopy, ignore=shutil.ignore_patterns('.git', 'node_modules', '__pycache__'))
        man = xcopy / 'integrations/web/addons/x.json'
        m = json.loads(man.read_text()); m['capabilities'] = {'requires': ['conversations.v9']}; man.write_text(json.dumps(m))
        env = dict(os.environ, PROCURATOR_INSTALL_X_TEST='1', PROCURATOR_INSTANCE_ENV=str(self.inst),
                   PROCURATOR_ADDON_BACKUPS=str(self.td / 'backups'), PROCURATOR_STATE=str(self.td / 'no-state'))
        r = subprocess.run(['bash', str(xcopy / 'install-x.sh')], env=env, capture_output=True, text=True)
        knows = 'core_capabilities' in (self.dest / 'integrations/web/addons.py').read_text()
        if knows:
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn('needs PROCURATOR capability conversations.v9', r.stderr)
            self.assertIn('upgrade PROCURATOR', r.stderr)
            for f in self.files:
                self.assertFalse((self.dest / f).exists(), f)
            self.assertFalse((self.td / 'backups').exists())
        else:
            self.assertEqual(r.returncode, 0, 'a Core from before capabilities ignores the key: ' + r.stdout + r.stderr)

if __name__ == '__main__':
    unittest.main()
