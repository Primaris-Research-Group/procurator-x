"""Builder 1.8.12 (master 1.6.1): a tester's first build of an application (Dec 29 2026).
Her plan asked for .env.example. The builder refused it like .env, so the goal check that wanted it could not pass; "done" closed the
objective and the same question came back under the next number, three times; and the agent told her to lift a block that no setting lifts.
Run: python3 -m unittest -q test_env_example (from integrations/builder)."""
import json, os, unittest

import test_builder                      # by module, so that its test classes are not collected a second time from here
import test_workbench
from test_references import only_own

load_worker = test_builder.load_worker
CHECK = ('#!/bin/sh\n[ -f .env.example ] || { echo "falta .env.example"; exit 1; }\n'
         'grep -q "^DATABASE_URL=" .env.example || { echo "falta DATABASE_URL"; exit 1; }\n')
GOOD = '# Ajustes de la API\nNODE_ENV=development\nDATABASE_URL=postgresql://app:change-me@localhost:5432/app\nJWT_SECRET=\n'
KEY = 'a1B2c3D4' + 'e5F6g7H8' + 'i9J0k1L2'                                     # looks like one; it is not


class WhatMayBeWritten(unittest.TestCase):
    def setUp(self):
        self.W = load_worker()

    def test_an_example_is_allowed_and_a_real_one_never(self):
        for f in ('.env.example', 'apps/api/.env.example', '.env.sample', '.env.template', '.env.dist', '.env.production.example', '.ENV.EXAMPLE'):
            self.assertFalse(self.W.refused_file(f), f)
        for f in ('.env', 'apps/api/.env', '.env.local', '.env.production', '.env.example.local', '.env.example.bak', '.env.example/key.pem', 'key.pem', 'example.key',
                  '.npmrc', 'credentials.json', 'id_rsa', '.git/config', 'state/.env.example', '.ssh/.env.example'):
            self.assertTrue(self.W.refused_file(f), f)

    def diff(self, text, name='.env.example'):
        return 'diff --git a/%s b/%s\nnew file mode 100644\n--- /dev/null\n+++ b/%s\n@@ -0,0 +1,%d @@\n%s' % (
            name, name, name, text.count('\n'), ''.join('+' + l + '\n' for l in text.splitlines()))

    def test_the_values_are_read_and_named_but_never_repeated(self):
        fine = GOOD + ('REDIS_URL=redis://localhost:6379/0\nexport API_URL="https://api.example.com/v1/organizations"\nSESSION_SECRET=change-me-to-32-or-more-characters-000\n'
                       '# Genere uno con: openssl rand -base64 32\nTOKEN_TTL_SECONDS=900\nCLIENT_ID=00000000000000000000000000\nEMPTY=\n')
        self.assertEqual(self.W.env_values(self.diff(fine)), [])
        for line in ('JWT_SECRET=' + KEY, 'JWT_SECRET="%s"' % KEY, 'export JWT_SECRET=' + KEY, '# JWT_SECRET=' + KEY, 'JWT_SECRET: ' + KEY, 'JWT_SECRET=postgres://u:%s@db/app' % KEY):
            self.assertEqual(self.W.env_values(self.diff(GOOD + line + '\n')), ['.env.example: JWT_SECRET'], line)
        self.assertEqual(self.W.env_values(self.diff(KEY + '\n')), ['.env.example: a line'])
        self.assertEqual(self.W.env_values(self.diff('++ ' + KEY + '\n')), ['.env.example: a line'], 'a line that git shows as "+++"')
        self.assertEqual(self.W.env_values(self.diff('X=' + KEY + '\n', 'src/hashes.txt')), [], 'other files are read for known keys only, as before')
        said = '; '.join(self.W.check_changes(['.env.example'], [], [], self.diff('JWT_SECRET=' + KEY + '\n')))
        self.assertIn('a value that looks real in an example file (.env.example: JWT_SECRET)', said); self.assertNotIn(KEY, said)

    def test_a_known_key_is_still_found_and_a_refusal_says_that_nothing_lifts_it(self):
        W = self.W
        self.assertEqual(W.check_changes(['.env.example'], ['API_KEY=sk-ant-' + 'x' * 30], []), ['a line that looks like a key or token was added'])
        self.assertEqual(W.check_changes(['.env.example'], GOOD.splitlines(), [], self.diff(GOOD)), [])
        self.assertEqual(W.check_changes(['.env.example'], [], ['src/']), ['outside the allowed paths: .env.example'], 'the scope of the plan still decides')
        said = W.check_changes(['.env'], [], [])
        self.assertEqual(said[0], 'blocked file: .env'); self.assertIn('no setting, answer or approval changes that', said[1])


@only_own
class ARunThatNeedsOne(test_workbench.Fixture):
    def plan(self, check=CHECK):
        return self.master_plan(goals=[{'id': 'g1', 'text': 'The API says which settings it needs in .env.example.'}],
                                checks=[{'goal': 'g1', 'name': '01-entorno', 'script': check}],
                                objectives=[{'id': 'o1', 'title': 'Base del repositorio', 'goals': ['g1']}], paths=[])

    def says(self, *sessions):
        with open(self.t('say.json'), 'w') as f:         # src/hello.txt: what this demo's own test asks for
            json.dump([{'write': dict(w, **{'src/hello.txt': 'hola\n'}) if w else w, 'say': t} for w, t in sessions], f)
        return {'FAKE_SAY': self.t('say.json')}

    def state(self, i):
        with open(self.t('builds', i, 'master', 'state.json')) as f:
            return json.load(f)

    def waits(self, i, p, what):
        def ok():
            r = self.report(i)
            return r['question'] if r.get('status') == 'waiting_owner' and what in (r.get('question') or '') else None
        return self.until(ok, p)

    def test_a_real_value_and_a_real_file_are_thrown_away_and_the_example_is_kept(self):
        i = self.queue_master(master=self.plan())
        p = self.start(**self.says(({'.env.example': GOOD + 'API_TOKEN=%s\n' % KEY}, 'Listo.'), ({'.env.example': GOOD, '.env': 'A=1\n'}, 'Listo.'), ({'.env.example': GOOD}, 'Listo.')))
        self.assertEqual(p.wait(170), 0)
        r, j = self.report(i), self.journal(i)
        self.assertEqual(r['status'], 'done', (r, j)); self.assertTrue(r['verification']['passed'], r['verification'])
        self.assertIn('Cycle 1 (o1): discarded: a value that looks real in an example file (.env.example: API_TOKEN)', j); self.assertNotIn(KEY, j)
        self.assertIn('Cycle 2 (o1): discarded: blocked file: .env; (Key files and real environment files', j)
        self.assertIn('Cycle 3 (o1): kept, objective done', j)
        self.assertEqual(self.branch_file(i, '.env.example'), GOOD); self.assertEqual(self.branch_file(i, '.env'), '')
        first = self.prompts('cycle')[0]['prompt']
        self.assertIn('do not ask the owner to allow one', first); self.assertIn('An example of an environment file (.env.example) is fine', first)

    def test_an_example_that_gitignore_hides_reaches_the_branch(self):
        i = self.queue_master(master=self.plan())
        p = self.start(**self.says(({'.gitignore': 'node_modules/\n.env*\n', '.env': 'A=1\n', 'node_modules/x/.env.example': 'B=1\n', '.env.example': GOOD}, 'Listo.')))
        self.assertEqual(p.wait(170), 0)
        r = self.report(i)
        self.assertTrue(r['verification']['passed'], (r, self.journal(i)))
        self.assertEqual(self.branch_file(i, '.env.example'), GOOD, 'before 1.8.12 git left it out and the check here passed all the same')
        self.assertEqual((self.branch_file(i, '.env'), self.branch_file(i, 'node_modules/x/.env.example')), ('', ''))

    def test_done_leaves_a_check_failing_and_the_run_ends_not_verified_without_asking_again(self):
        i = self.queue_master(master=self.plan('#!/bin/sh\necho "falta la firma del contador"; exit 1\n'))
        p = self.start(**self.says(({'src/base.txt': 'base\n'}, 'Listo.\nBLOCKED: Can you sign it?'), ({}, 'BLOCKED: Can you sign it?')))
        q = self.waits(i, p, 'o1: ')
        self.assertIn('Or, when it is done as it is: /masteranswer %s o1 done' % i, q)
        self.note(i, 'ANSWER o1 done', 1)
        q = self.waits(i, p, 'k2: ')
        self.assertIn('Or leave that check failing and go on (the result then says NOT VERIFIED): /masteranswer %s k2 done' % i, q)
        self.note(i, 'ANSWER k2 done', 2)
        self.assertEqual(p.wait(170), 0)
        r, st, body = self.report(i), self.state(i), self.box_report(i)
        self.assertEqual((r['status'], [o['id'] for o in st['objectives']], st['left']), ('done', ['o1', 'k2'], ['g1-01-entorno.sh']))
        self.assertFalse(r['verification']['passed'])
        self.assertIn('the owner left goal check(s) failing: g1-01-entorno.sh', ' '.join(r['verification']['gaps']))
        self.assertIn('FAILED `g1-01-entorno.sh` (left failing by the owner)', body); self.assertIn('**NOT VERIFIED', body)
        self.assertEqual(len(self.prompts('cycle')), 2, 'no session was spent on it after that')
        self.assertEqual(self.branch_file(i, 'src/base.txt'), 'base\n', 'and the rest of the work is handed over')

    def test_a_check_that_was_left_and_passes_after_all_counts(self):
        """Left failing is not left out: it runs with the others, and what decides is whether it passes at the end."""
        flag = self.t('signed')
        i = self.queue_master(master=self.plan('#!/bin/sh\n[ -f %s ] || { echo "falta la firma"; exit 1; }\n' % flag))
        p = self.start(**self.says(({'src/base.txt': 'base\n'}, 'Listo.\nBLOCKED: Can you sign it?'), ({}, 'BLOCKED: Can you sign it?')))
        self.waits(i, p, 'o1: '); self.note(i, 'ANSWER o1 done', 1)
        self.waits(i, p, 'k2: '); open(flag, 'w').close(); self.note(i, 'ANSWER k2 done', 2)
        self.assertEqual(p.wait(170), 0)
        self.assertTrue(self.report(i)['verification']['passed'], self.report(i)['verification'])

    def test_a_run_that_an_older_builder_parked_over_it_goes_on_by_itself(self):
        i = self.queue_master(master=self.plan())
        p = self.start(**self.says(({'src/base.txt': 'base\n'}, 'BLOCKED: \u00bfPuede crear .env.example, o quitar el bloqueo de ese archivo en la configuraci\u00f3n de PROCURATOR?'), ({'.env.example': GOOD}, 'Listo.')))
        self.waits(i, p, '.env.example')
        p.kill(); p.wait(20)
        st = self.state(i); st['by'] = '1.5.0'
        with open(self.t('builds', i, 'master', 'state.json'), 'w') as f:
            json.dump(st, f)
        p = self.start(FAKE_SAY=self.t('say.json'))
        self.assertEqual(p.wait(170), 0)
        r, j = self.report(i), self.journal(i)
        self.assertEqual(r['status'], 'done', (r, j)); self.assertTrue(r['verification']['passed'], r['verification'])
        self.assertIn('This builder takes an example environment file (.env.example), which the one before refused: o1 goes on.', j)
        self.assertIn('It takes it now: write it', self.prompts('cycle')[-1]['prompt'])


if __name__ == '__main__':
    unittest.main()
