"""X 0.3.2: the Builds and Projects pages in Spanish (i18n/pages_es.x.json, read by PROCURATOR 0.58.8's page_i18n.py beside its own)."""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
CAT = json.loads((HERE / 'i18n' / 'pages_es.x.json').read_text(encoding='utf8'))
CORE = (HERE / 'page_i18n.py').is_file()


class Catalogue(unittest.TestCase):
    def test_well_formed(self):
        place = lambda s: sorted(set(re.findall(r'\{(\w+)\}', s)))
        for en, es in CAT['patterns']:
            self.assertEqual(place(en), place(es), en)
            words = re.sub(r'\{\w+\}', '', en).strip()
            self.assertTrue(len(words) >= 7 or re.search(r'\{[nm]\}', en) or not en.startswith('{'), 'too little of our own words to be sure it is ours: ' + en)
        for k in ('text', 'js'):
            for en, es in CAT[k].items():
                self.assertTrue(es.strip(), en)
                for c in re.findall(r'(?<![\w<])/master[a-z]+', en):
                    self.assertIn(c, es)

    def test_the_words_in_the_scripts_are_there(self):
        src = (HERE / 'dashboard_builds.py').read_text() + (HERE / 'dashboard_projects.py').read_text()
        for en in CAT['js']:
            self.assertIn("'%s'" % en, src, 'the script changed: its Spanish must follow')


@unittest.skipUnless(CORE, "this PROCURATOR does not translate its pages (0.58.8 does)")
class Pages(unittest.TestCase):
    def test_words_change_and_nothing_that_is_sent(self):
        import page_i18n as P
        p = P.pages('es')
        page = ('<h2>Builds (3)</h2><button data-post="/builds/ab/approve" data-body=\'{"hash":"approve"}\' data-confirm="Discard this build? Nothing has run yet.">Approve with your passkey</button>'
                '<td>Do the thing 999 well.</td><code>approve</code><p>Merge blocked by this run: not verified. The draft PR is there for you to read.</p>')
        self.assertEqual(P.page(page, 'es'), (
            '<h2>Builds (3)</h2><button data-post="/builds/ab/approve" data-body=\'{"hash":"approve"}\' data-confirm="¿Descartar este build? Todavía no se ha ejecutado nada.">Aprobar con su llave de acceso</button>'
            '<td>Do the thing 999 well.</td><code>approve</code><p>Esta ejecución impide la fusión: no verificado. El PR en borrador está ahí para que lo lea.</p>'))
        self.assertEqual(P.page(page, 'en'), page)
        self.assertIsNotNone(p.phrase('Approve and queue'))

    def test_github_access_in_spanish(self):
        """0.3.8: no English sentence of ours is left; the token's own form on GitHub, and what is sent, stay as they are."""
        import time
        import dashboard_repos as DR
        import page_i18n as P

        class One(DR.RepoViews):
            def __init__(self, rows, can):
                self._repo_reader = type('R', (), {'accounts': lambda s: rows, 'suggested': lambda s: ['Lab'] if rows else []})()
                self.can = can

            def need_passkey(self, sid):
                if not self.can:
                    raise PermissionError()
        row = {'account': 'ada', 'repositories': 3, 'private': 1, 'expires': time.time() + 9 * 86400, 'days_left': 9, 'missing': ['issues'], 'refused': False}
        for view in (One([], True), One([], False), One([row, {**row, 'account': 'old', 'refused': True, 'missing': []}], True)):
            en = view.github_section('s')
            es = P.page(en, 'es')
            words = ' '.join(re.sub(r'<b>[^<]*</b>|<[^>]+>', ' ', es).split())
            self.assertNotRegex(words, r'\b(the|your|choose|then|account|repositories|token cannot|ends|ended|paste|connect)\b', words)
            self.assertEqual(re.findall(r'(?:href|name|data-post|data-body|data-gh-\w+)="[^"]*"', en), re.findall(r'(?:href|name|data-post|data-body|data-gh-\w+)="[^"]*"', es))

    @unittest.skipUnless(shutil.which('node'), 'no node')
    def test_the_scripts_still_parse(self):
        import dashboard_builds as B
        import page_i18n as P
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 'a.js'
            f.write_text(P.pages('es').script(B.JS))
            r = subprocess.run(['node', '--check', str(f)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr[:300])

    def test_a_conflict_is_still_a_conflict(self):
        """The page decides "reload" by the English words of the answer, which stay beside the Spanish ones."""
        import page_i18n as P
        en = 'The builder asked a newer question. Read it and answer again. The page will reload with the current state.'
        d = json.loads(P.answer(json.dumps({'ok': False, 'error': en}), 'es'))
        self.assertTrue(d['error'].startswith('La máquina hizo una pregunta más nueva.'))
        self.assertEqual(d['error_en'], en)


if __name__ == '__main__':
    unittest.main()
