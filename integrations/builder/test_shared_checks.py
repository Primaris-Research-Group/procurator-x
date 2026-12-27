"""Builder 1.8.9 (master 1.4.0): what a second long run on a tester's workbench showed (Dec 26 2026).
Its plan had one closing check (index and clean-up) that most objectives named, and that check could not pass while the run's own
folder was on the branch. So no objective could ever close: each was done, was picked again, stalled the run every five cycles and
ended in "do you accept it as done?", and no answer could say yes.
Run: python3 -m unittest -q test_shared_checks (from integrations/builder)."""
import json, os, re, subprocess, sys, time, unittest

import test_builder                      # by module, so that its test classes are not collected a second time from here
from test_references import only_own

WORKER, load_worker = test_builder.WORKER, test_builder.load_worker

# A stand-in for Claude Code that works like the sessions of that run. Per objective: writes its document, touches it up, then says it is
# complete. HOW it says so is FAKE_WAY: "asks" (BLOCKED: do you accept it as done?, as on Dec 26), "done" (the DONE line it is now told
# to use), "silent" (changes nothing and says so in prose), "never" (touches the document up for ever).
AGENT = r'''#!/usr/bin/env python3
import json, os, re, shutil, sys
a = sys.argv[1:]
here = os.path.dirname(os.path.abspath(__file__))
prompt = a[a.index('-p') + 1] if '-p' in a and a.index('-p') + 1 < len(a) else ''
if "THIS CYCLE'S OBJECTIVE" not in prompt:
    os.execv(sys.executable, [sys.executable, os.path.join(here, 'claude-master-real')] + a)
log, way = os.environ['FAKE_LOG'], os.environ.get('FAKE_WAY', 'done')
o = re.search(r"THIS CYCLE'S OBJECTIVE \(([a-z0-9-]+)\)", prompt).group(1)
def count(name):
    p = os.path.join(os.path.dirname(log), 'n-' + name)
    n = int(open(p).read()) + 1 if os.path.exists(p) else 1
    open(p, 'w').write(str(n)); return n
n = count(o)
open(log, 'a').write(json.dumps(['master-cycle', count('all'), o]) + '\n')
open(log + '.prompts', 'a').write(json.dumps({'o': o, 'prompt': prompt}) + '\n')
def say(t): print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': t, 'total_cost_usd': 0.1})); sys.exit(0)
def write(p, t):
    os.makedirs(os.path.dirname(p) or '.', exist_ok=True); open(p, 'w').write(t)
DOC = {'o1': 'docs/riesgos.md', 'o2': 'docs/pagos.md', 'o3': 'docs/campos.csv', 'o4': 'docs/README.md'}
TEXT = {'o1': 'R-01 ejemplo\n', 'o2': 'POST /payments/orders\n', 'o3': ''.join('campo%d,texto\n' % i for i in range(5)),
        'o4': 'indice: riesgos.md pagos.md campos.csv\n'}
if o == 'o5':                                        # "take .procurator/ off the branch": it does what the goal says
    if way == 'done' and 'PROCURATOR takes its own folder' in prompt: say('DONE: nothing of mine is left under .procurator/.')
    shutil.rmtree('.procurator', ignore_errors=True); say('Retirada la carpeta .procurator/.')
if way == 'broken': print(json.dumps({'type': 'result', 'subtype': 'error_during_execution', 'is_error': True, 'result': 'Invalid API key. Please run /login. DONE: no'})); sys.exit(0)
if way == 'lost': say('No pude leer el archivo masterplan; no he cambiado nada.')
if o not in DOC: say('Nothing to do for %s.' % o)
if n == 1 and o == 'o1': write('src/hello.txt', 'hola\n')
if n == 1: write(DOC[o], TEXT[o] + ('borrador\n' if way != 'done' else '')); say('He creado %s.' % DOC[o] + ('' if way != 'done' else '\nDONE: %s covers it.' % DOC[o]))
if n == 2 or way == 'never': write(DOC[o], TEXT[o] + 'revision %d\n' % n); say('%s ya existia; ajuste una linea.' % DOC[o])
if way == 'asks': say('BLOCKED: \u00bfDa por cumplido %s con %s y contin\u00faa con el siguiente? No he cambiado ning\u00fan archivo.' % (o, DOC[o]))
if way == 'done': say('DONE: %s already covers it.' % DOC[o])
say('%s esta completo; no he cambiado nada.' % DOC[o])
'''

F01 = ('#!/bin/sh\nfor d in riesgos.md pagos.md campos.csv; do grep -q "$d" docs/README.md || { echo "el indice no enlaza $d"; exit 1; }; done\n'
       '[ -z "$(git ls-files .procurator)" ] || { echo ".procurator/ sigue en la rama"; exit 1; }\n[ ! -e .procurator ] || exit 1\n')
PLAN = {'goals': [{'id': 'a', 'text': 'docs/campos.csv tiene la matriz de campos.'}, {'id': 'c', 'text': 'docs/pagos.md documenta las rutas de pago.'},
                  {'id': 'f', 'text': 'Limpieza e \u00edndice: docs/README.md enlaza todos los documentos y la carpeta .procurator/ se retira de la rama.'}],
        'checks': [{'goal': 'a', 'name': '01-campos', 'script': '#!/bin/sh\n[ "$(grep -c . docs/campos.csv)" -ge 5 ]\n'},
                   {'goal': 'c', 'name': '01-rutas', 'script': '#!/bin/sh\ngrep -q /payments/orders docs/pagos.md\n'},
                   {'goal': 'f', 'name': '01-limpieza-indice', 'script': F01}],
        'objectives': [{'id': 'o1', 'title': 'Registro de riesgos', 'goals': ['f']}, {'id': 'o2', 'title': 'Pagos', 'goals': ['c', 'f']},
                       {'id': 'o3', 'title': 'Tabla de campos', 'goals': ['a', 'f']}, {'id': 'o4', 'title': '\u00cdndice', 'goals': ['f']},
                       {'id': 'o5', 'title': 'Retirar .procurator/', 'goals': ['f']}],
        'paths': [], 'frozen': [], 'rigor': {'passes': 1, 'reruns': 1, 'adversarial': False, 'reviewer': 'api'},
        'limits': {'cycle_minutes': 5, 'attempts': 3, 'stall': 5}}


@only_own
class Fixture(test_builder.MasterRunTests):
    def setUp(self):
        super().setUp()
        os.rename(self.t('bin', 'claude-master'), self.t('bin', 'claude-master-real'))
        with open(self.t('bin', 'claude-master'), 'w') as f:
            f.write(AGENT)
        os.chmod(self.t('bin', 'claude-master'), 0o755)
        self.env['PROCURATOR_BROWSER_FILE'] = self.t('browser.json')

    def start(self, plan=None, way='done', **extra):
        i = self.queue_master(master=plan or PLAN)
        self.log = open(self.t('worker.log'), 'a')
        self.proc = subprocess.Popen([sys.executable, WORKER, 'once'], env=dict(self.env, FAKE_MODE='ok', FAKE_WAY=way, **extra), stdout=self.log, stderr=self.log)
        self.addCleanup(self.stop)
        return i

    def stop(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(20)
        self.log.close()

    def until(self, i, what, seconds=90):
        """The first report that fits, or the last one there was."""
        end, r = time.time() + seconds, {}
        while time.time() < end:
            try:
                r = self.report(i)
            except (OSError, ValueError):
                r = {}
            if what(r) or self.proc.poll() is not None and r.get('status') in ('done', 'failed'):
                return r
            time.sleep(0.2)
        raise AssertionError('not reached: %s\n%s' % ({k: r.get(k) for k in ('status', 'message', 'question')}, '\n'.join(self.state(i).get('journal', [])[-14:])))

    def state(self, i):
        try:
            with open(self.t('builds', i, 'master', 'state.json')) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def tell(self, i, text):
        """What the droplet hands over for a command of the owner."""
        d = self.t('state', 'procurator-build', 'notes', i)
        os.makedirs(d, exist_ok=True)
        self.told = getattr(self, 'told', 0) + 1
        with open(os.path.join(d, '%013d-%04d.json' % (int(time.time() * 1000), self.told)), 'w') as f:
            json.dump({'text': text, 'at': int(time.time() * 1000)}, f)

    def journal(self, i):
        return '\n'.join(self.state(i).get('journal', []))

    def picked(self):
        return [c[2] for c in self.calls() if c[0] == 'master-cycle'] if os.path.exists(self.t('calls.log')) else []


@only_own
class ClosingTests(Fixture):
    """An objective closes when its own part is complete; the checks still decide when the run is over."""

    def finished(self, i, seconds=200):
        asked = []
        r = self.until(i, lambda r: (r.get('status') == 'waiting_owner' and asked.append(r['question'])) or r.get('status') in ('done', 'failed'), seconds)
        self.assertEqual((r['status'], asked[:1]), ('done', []), self.journal(i))
        return r

    def test_the_run_that_stalled_finishes_without_one_question(self):
        """The agent of Dec 26, which asks the owner to call every objective done, and deletes the run's own folder when a goal says so."""
        i = self.start(way='asks')
        r = self.finished(i)
        st, log = self.state(i), self.journal(i)
        self.assertEqual({o['id']: o['status'] for o in st['objectives']}, dict.fromkeys(('o1', 'o2', 'o3', 'o4', 'o5'), 'done'))
        self.assertEqual(st['passing'], ['a-01-campos.sh', 'c-01-rutas.sh', 'f-01-limpieza-indice.sh'])
        self.assertIn('Cycle 3 (o1): nothing more to change. Its part is done; f-01-limpieza-indice.sh waits for o2, o3, o4, o5. In its words: \u00bfDa por cumplido o1', log)
        self.assertRegex(self.box_report(i), r'- o1 Registro de riesgos \(done\)\. The agent, on closing it: \u00bfDa por cumplido o1 con docs/riesgos\.md')
        self.assertNotIn('Parked', log); self.assertNotIn('discarded', log)
        self.assertLessEqual(len(self.picked()), 11)
        self.assertTrue(r['verification']['passed'], r['verification'])

    def test_an_agent_that_says_done_needs_one_cycle_for_each(self):
        i = self.start(way='done')
        self.finished(i)
        self.assertEqual(self.picked(), ['o1', 'o2', 'o3', 'o4'], 'o5 (the folder) is met by the run itself')
        prompts = [json.loads(l) for l in open(self.t('calls.log.prompts'))]
        self.assertIn('- f-01-limpieza-indice.sh (failing; shared with o2, o3, o4, o5: it may go on failing until they are built)', prompts[0]['prompt'])
        self.assertIn('DONE: <what shows it>', prompts[0]['prompt']); self.assertIn('Leave that folder alone', prompts[0]['prompt'])
        self.assertNotIn('shared with', prompts[1]['prompt'].split('c-01-rutas.sh')[1].split('\n')[0], 'c is only o2\'s')

    def test_one_that_only_says_so_in_prose(self):
        i = self.start(way='silent')
        self.finished(i)
        self.assertEqual(self.picked()[:4], ['o1', 'o1', 'o1', 'o2'])

    def test_one_that_never_stops_touching_it_up(self):
        i = self.start(way='never')
        self.finished(i)
        self.assertEqual(self.picked()[:4], ['o1', 'o1', 'o1', 'o2'], 'three cycles without a check passing, and only shared ones left')

    def test_a_session_that_failed_or_could_not_work_closes_nothing(self):
        """No sign-in, or a file it could not read: nothing changed, and nothing is done."""
        for way in ('broken', 'lost'):
            with self.subTest(way):
                i = self.start(way=way)
                r = self.until(i, lambda r: r.get('status') == 'waiting_owner')
                self.assertNotIn('done', [o['status'] for o in self.state(i)['objectives']], self.journal(i))
                self.stop(); self.setUp()

    def test_the_run_takes_its_own_folder_off_in_the_last_step_only(self):
        i = self.start(way='done')
        r = self.finished(i)
        tree = subprocess.run(['git', 'ls-tree', '-r', '--name-only', 'procurator/' + i], cwd=self.t('remote.git'), capture_output=True, text=True).stdout.split()
        self.assertIn('docs/README.md', tree); self.assertEqual([f for f in tree if f.startswith('.procurator')], [])
        before = subprocess.run(['git', 'ls-tree', '-r', '--name-only', 'procurator/%s~1' % i], cwd=self.t('remote.git'), capture_output=True, text=True).stdout
        self.assertIn('.procurator/master/ledger.json', before, 'there until the candidate')
        self.assertIn('pass without PROCURATOR\'s own folder', self.journal(i))
        self.assertIn('a goal asks for this run\'s folder to be off the branch', self.box_report(i))
        self.assertEqual(r['tests']['commit'], self.branch_head(i), 'what was tested is what is handed over')
        self.assertEqual(os.listdir(self.t('builds', i, 'master', 'goals')).__len__(), 3)
        self.assertEqual([d for d in os.listdir(self.t('builds', i)) if d.startswith('procurator-own-')], [])

    def test_a_check_that_fails_for_another_reason_is_not_let_through(self):
        """The folder is only taken for the cause when the very same check passes without it."""
        plan = json.loads(json.dumps(PLAN))
        plan['checks'][2]['script'] = plan['checks'][2]['script'].replace('campos.csv;', 'campos.csv otro.md;')
        i = self.start(plan, way='done')
        r = self.until(i, lambda r: r.get('status') == 'waiting_owner')
        st = self.state(i)
        self.assertNotIn('f-01-limpieza-indice.sh', st['passing']); self.assertEqual(st['own_out'], [])
        self.assertIn('el indice no enlaza otro.md', r['question'])

    def test_complete_by_its_own_word_only_is_told_what_fails_and_then_the_owner_reads_about_the_check(self):
        plan = json.loads(json.dumps(PLAN))
        plan['goals'], plan['objectives'] = plan['goals'][1:2], [{'id': 'o2', 'title': 'Pagos', 'goals': ['c']}]
        plan['checks'] = [{'goal': 'c', 'name': '01-rutas', 'script': '#!/bin/sh\ngrep -q /reembolsos docs/pagos.md || { echo "falta /reembolsos"; exit 1; }\n'}]
        i = self.start(plan, way='done')
        r = self.until(i, lambda r: r.get('status') == 'waiting_owner')
        self.assertEqual(self.picked(), ['o2'] * 4, 'three times complete by its own word, once touched up')
        prompts = [json.loads(l)['prompt'] for l in open(self.t('calls.log.prompts'))]
        self.assertIn('You called this objective complete, but goal check(s) that it answers for still fail: c-01-rutas.sh: falta /reembolsos', prompts[1])
        self.assertIn('goal check c-01-rutas.sh: falta /reembolsos still fails', r['question'])
        self.assertNotRegex(r['question'], '<[a-z]')
        self.assertIn('/masteranswer %s o2 done' % i, r['question'].split('\n')[-2])
        self.tell(i, 'ANSWER o2 done')                   # the owner's word closes it, and the check still has to pass
        self.until(i, lambda r: any(o['id'] == 'k2' for o in self.state(i).get('objectives', [])))
        self.assertIn('The owner accepted o2 as done. Goal check(s) c-01-rutas.sh still fail', self.journal(i))


@only_own
class OwnerTests(Fixture):
    """What the owner reads when the run stops, and what gets it going again."""

    def stalled(self):
        """A run on one objective whose own check never passes."""
        plan = json.loads(json.dumps(PLAN))
        plan['checks'][1]['script'] = '#!/bin/sh\ngrep -q /reembolsos docs/pagos.md || { echo "falta /reembolsos"; exit 1; }\n'
        plan['objectives'] = [plan['objectives'][1], plan['objectives'][2]]
        i = self.start(plan, way='never')
        return i, self.until(i, lambda r: r.get('status') == 'waiting_owner')

    def test_the_question_names_what_fails_and_every_command_is_whole(self):
        i, r = self.stalled()
        lines = r['question'].split('\n')
        self.assertEqual(lines[0], 'Master run %s made no progress in 5 cycles.' % i)
        self.assertEqual(lines[1:3], ['It works on o2: Pagos', 'Still failing: c-01-rutas.sh (falta /reembolsos)'])
        self.assertEqual(lines[-4:], ['Let it go on: /mastercontinue ' + i, 'Or tell it what to do; it goes on with your words: /buildnote %s YOUR WORDS' % i,
                                      'If a goal check itself is wrong: /masterredraft %s WHAT IS WRONG' % i, '/buildcancel %s stops it for good.' % i])
        self.assertNotRegex(r['question'], '<[a-z]', 'the messenger drops what looks like a tag')
        self.assertLess(len(r['question']), 1500)
        n = len(self.picked())
        self.tell(i, 'Agregue la ruta /reembolsos.')     # words alone: no /mastercontinue behind them
        self.until(i, lambda r: len(self.picked()) > n)
        self.assertIn('Agregue la ruta /reembolsos.', [json.loads(l)['prompt'] for l in open(self.t('calls.log.prompts'))][n])

    def test_the_owner_can_name_the_next_objective(self):
        i, r = self.stalled()
        n = len(self.picked())
        self.tell(i, 'CONTROL: next o3'); self.tell(i, 'CONTROL: continue')
        self.until(i, lambda r: len(self.picked()) > n)
        self.assertEqual(self.picked()[n], 'o3')

    def test_a_run_that_an_older_builder_left_stuck_goes_on_by_itself(self):
        """Her run as it stood: o1 and o2 parked with "do you accept it as done?", waiting at a stall, no word in six commands."""
        i = self.start(way='never')
        self.until(i, lambda r: 'c-01-rutas.sh' in self.state(i).get('passing', []))
        self.stop()
        p = self.t('builds', i, 'master', 'state.json')
        st = self.state(i)
        for o in st['objectives'][:2]:
            o.update(status='parked', question='%s ya est\u00e1 cubierto por docs; \u00bfda %s por cumplido y contin\u00faa con el siguiente?' % (o['id'], o['id']))
        st.update(cycle=st['cycle'] + 9); st.pop('by')
        with open(p, 'w') as f:
            json.dump(st, f)
        self.log = open(self.t('worker.log'), 'a')
        self.proc = subprocess.Popen([sys.executable, WORKER, 'once'], env=dict(self.env, FAKE_MODE='ok', FAKE_WAY='done'), stdout=self.log, stderr=self.log)
        r = self.until(i, lambda r: r.get('status') in ('waiting_owner', 'done', 'failed'))
        self.assertEqual(r['status'], 'done', (r.get('question'), self.journal(i)))
        self.assertIn('Closed o1, o2: each was parked only to ask whether it counts as done.', self.journal(i))


class WordTests(unittest.TestCase):
    """Questions of the kind that run asked, and what an owner answers to them."""
    IDS = ['o%d' % n for n in range(1, 16)]
    ASKED = ['o6 ya est\u00e1 cubierto por docs/guia/h-instalacion.md (el proveedor sigue como NO VERIFICADO), algo que corresponde a o15, as\u00ed que \u00bfda o6 por cumplido y contin\u00faa con o7?',
             '\u00bfDa por cumplido o7 con docs/guia/i-resumen.md y contin\u00faa con o8? No he hecho cambios: al contrastarlo con \u00a72.1\u20132.4 no vi carencias.',
             'f-01 no puede pasar solo con o8, as\u00ed que \u00bflo da por cumplido y contin\u00faa con o9 (docs/guia/f-pendientes.md)?',
             'Do you accept o3 as done?', 'Can I close o4 and go on?', 'Should this objective be considered complete?']
    OTHER = ['Should paid orders count as closed?', '\u00bfSe da por terminado un pedido cuando se paga?', '\u00bfDa o5 por cumplido? \u00bfQu\u00e9 proveedor de pagos elige?', 'Spanish or Portuguese?']

    def setUp(self):
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import master
        self.M = master

    def test_what_only_asks_whether_it_is_done(self):
        for q in self.ASKED:
            self.assertTrue(self.M.asks_if_done(q, self.IDS), q)
        for q in self.OTHER:
            self.assertFalse(self.M.asks_if_done(q, self.IDS), q)

    def test_what_the_owner_answers(self):
        for w in ('s\u00ed', 'S\u00ed, contin\u00fae con o7.', 'done', 'hecho', 'D\u00e9 por cumplido o6 y contin\u00fae con o7.', 'Doy por cumplido el objetivo o6', 'yes, go on with o7', 'de acuerdo, siga'):
            self.assertTrue(self.M.says_done(w, self.ASKED[0], 'o6', self.IDS), w)
        for w in ('s\u00ed, pero agregue el respaldo', 'no', 'no est\u00e1 cumplido', 'contin\u00fae con o7', 'use la opci\u00f3n A'):
            self.assertFalse(self.M.says_done(w, self.ASKED[0], 'o6', self.IDS), w)
        self.assertFalse(self.M.says_done('s\u00ed', '\u00bfPuedo borrar la carpeta vieja?', 'o6', self.IDS), 'a yes to another question is an answer for the agent')
        self.assertTrue(self.M.says_done('cumplido', 'Tried 3 times without a change that passes the checks.', 'o6', self.IDS))

    def test_no_text_of_the_run_hides_words_from_the_messenger(self):
        """The gateway drops <two words or more> from every message (OpenClaw 2026.10.9, sanitizeForPlainText)."""
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'master.py')) as f:
            src = f.read()
        self.assertEqual(re.findall(r'/(?:build|master)[a-z]+ [^\n<>\']{0,40}<[a-z][^<>\n]*>', src), [])


if __name__ == '__main__':
    unittest.main()
