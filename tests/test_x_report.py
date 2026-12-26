"""x-report.sh (0.3.1, installer plan I6): the report a tester sends back must carry no key, token, address or number that
identifies them, and must keep what helps (versions, plain yes/no states). The fake secrets below are built at run time."""
import os
import random
import string
import subprocess
import unittest
from pathlib import Path

X = Path(__file__).resolve().parents[1]
SCRIPT = X / 'x-report.sh'
rnd = random.Random(20261221)


def chars(n, alphabet=string.ascii_letters + string.digits):
    return ''.join(rnd.choice(alphabet) for _ in range(n))


def redact(text):
    return subprocess.run(['bash', str(SCRIPT), '--redact'], input=text, capture_output=True, text=True, timeout=30)


class Redaction(unittest.TestCase):
    def setUp(self):
        self.secrets = {
            'anthropic': 'sk-ant-' + 'api03-' + chars(40),
            'oauth': 'sk-ant-' + 'oat01-' + chars(40),
            'openai': 'sk-' + 'proj-' + chars(40),
            'github classic': 'ghp' + '_' + chars(36),
            'github fine-grained': 'github' + '_pat_' + chars(22) + '_' + chars(59),
            'telegram': str(rnd.randint(10 ** 8, 10 ** 9)) + ':' + chars(35, string.ascii_letters + string.digits + '_-'),
            'slack': 'xox' + 'b-' + chars(24),
            'aws': 'AKI' + 'A' + chars(16, string.ascii_uppercase + string.digits),
            'google': 'AI' + 'za' + chars(35),
            'bearer value': chars(40),
            'link token': chars(48, string.ascii_letters + string.digits + '_-'),
            'query token': chars(30),
            'password': chars(14),
        }
        s = self.secrets
        self.private_key = '-----BEGIN OPENSSH ' + 'PRIVATE KEY-----\n' + chars(64) + '\n' + chars(64) + '\n-----END OPENSSH ' + 'PRIVATE KEY-----'
        self.public = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI' + chars(43)
        self.sample = '\n'.join([
            'PROCURATOR 0.58.6',
            'worker 1.8.1 · claude token: present · github token: missing · Session: ok',
            'ANTHROPIC_API_KEY=' + s['anthropic'],
            'CLAUDE_CODE_OAUTH_TOKEN="' + s['oauth'] + '"',
            'openai ' + s['openai'],
            'gh says ' + s['github classic'] + ' and ' + s['github fine-grained'],
            'bot ' + s['telegram'],
            'slack ' + s['slack'] + ' aws ' + s['aws'] + ' google ' + s['google'],
            'Authorization: Bearer ' + s['bearer value'],
            'setup link https://203-0-113-7.sslip.io/assistant/dashboard/passkey/enroll/' + s['link token'],
            'https://example.org/cb?code=' + s['query token'] + '&state=1',
            'db_password = ' + s['password'],
            self.private_key,
            'builder key ' + self.public + ' procurator-builder-workbench',
            'mail alex.r' + 'ivera@gmail.com, server 198.51.100.23, phone +15555550123 and (555) 555-0199',
            'localhost 127.0.0.1 and commit 0123456789abcdef0123456789abcdef01234567',
        ])

    def test_no_secret_survives(self):
        r = redact(self.sample)
        self.assertEqual(r.returncode, 0, r.stderr)
        for name, value in self.secrets.items():
            self.assertNotIn(value, r.stdout, name)
        self.assertNotIn(self.private_key.splitlines()[1], r.stdout)
        self.assertIn('[private key removed]', r.stdout)
        for gone in ('@gmail.com', '198.51.100.23', '203-0-113-7', '+15555550123', '555-0199'):
            self.assertNotIn(gone, r.stdout)
        self.assertIn('<email>', r.stdout)
        self.assertIn('<ip>', r.stdout)
        self.assertIn('<phone>', r.stdout)

    def test_what_helps_is_kept(self):
        out = redact(self.sample).stdout
        for kept in ('PROCURATOR 0.58.6', 'worker 1.8.1', 'claude token: present', 'github token: missing', 'Session: ok',
                     'ANTHROPIC_API_KEY=[hidden]', '127.0.0.1', '0123456789abcdef0123456789abcdef01234567', 'procurator-builder-workbench'):
            self.assertIn(kept, out)
        self.assertIn('ssh-ed25519 …' + self.public[-6:], out, 'a public key keeps only its last six characters')
        self.assertNotIn(self.public, out)

    def test_a_key_shape_the_rules_miss_stops_the_report(self):
        """The rules need a word boundary; glued to a word a token would slip past them. The last check catches it and the
        report prints nothing rather than leak it."""
        r = redact('prefix' + 'ghp' + '_' + chars(36) + '\nordinary line\n')
        self.assertEqual(r.returncode, 3)
        self.assertEqual(r.stdout, '')
        self.assertIn('nothing is printed', r.stderr)

    def test_control_clean_text_passes_unchanged(self):
        text = 'PROCURATOR-X report 0.3.11\nThis box: none\nmemory: 7.8Gi total\n'
        self.assertEqual(redact(text).stdout, text)


class WholeReport(unittest.TestCase):
    def test_it_runs_on_a_machine_that_is_neither_box(self):
        if os.path.exists('/etc/procurator/instance.env') or os.path.exists('/home/procurator/Procurator/builder/worker.py'):
            self.skipTest('this machine is a PROCURATOR or workbench box')
        r = subprocess.run(['bash', str(SCRIPT)], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('This box: none', r.stdout)
        self.assertIn('procurator-x clone: PROCURATOR-X', r.stdout)
        self.assertTrue(r.stdout.rstrip().endswith('Read it before you send it.'))

    def test_options(self):
        self.assertEqual(subprocess.run(['bash', str(SCRIPT), '--frobnicate'], capture_output=True, text=True).returncode, 2)
        self.assertIn('What it never collects', subprocess.run(['bash', str(SCRIPT), '--help'], capture_output=True, text=True).stdout)

    def test_a_saved_log_is_included_and_filtered(self):
        import tempfile
        with tempfile.NamedTemporaryFile('w', suffix='.txt', delete=False) as f:
            f.write('==> 7/7 done\nGITHUB_TOKEN=' + 'ghp' + '_' + chars(36) + '\n')
        self.addCleanup(os.unlink, f.name)
        r = subprocess.run(['bash', str(SCRIPT), '--log', f.name], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('==> 7/7 done', r.stdout)
        self.assertIn('GITHUB_TOKEN=[hidden]', r.stdout)


if __name__ == '__main__':
    unittest.main()
