"""The builder installers on a new server (0.3.1). Two faults the install gate found on its first run (Dec 21), on a new
Ubuntu 24.04 machine:

1. The workbench installer read /etc/os-release into its own variables. That file sets NAME="Ubuntu", which replaced the
   builder's name (NAME="workbench"): the key was made for "Ubuntu", the line to paste said `machine add Ubuntu ...`, which
   the server refuses (names are lowercase), and the relay would refuse the builder too.
2. It ran commands as the service user (git config, Claude Code's installer, ssh-keygen) from the folder it was started in.
   Run as root from /root, or from any folder that user cannot read, git stops with "failed to stat" and the installer
   stops at step 2 of 7.
"""
import base64
import json
import os
import re
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

X = Path(__file__).resolve().parents[1]
BUILDER = X / 'integrations' / 'builder'
SERVER = [BUILDER / 'install-server.sh.in', BUILDER / 'dist' / 'install-procurator-builder-server.sh']
WSL = [BUILDER / 'install-wsl.sh.in', BUILDER / 'dist' / 'install-procurator-builder-wsl.sh']


def os_release_lines(text):
    return [l for l in text.splitlines() if 'os-release' in l and not l.lstrip().startswith('#')]


class OsRelease(unittest.TestCase):
    def test_reading_os_release_leaves_the_builder_name_alone(self):
        """Each line that reads /etc/os-release, run in bash after the installer's own NAME, keeps NAME as it was. The
        control: sourcing the file at top level does replace NAME on a machine whose os-release sets one."""
        fake = Path(self.id().replace('.', '_') + '.os-release')
        tmp = Path('/tmp') / fake.name
        tmp.write_text('NAME="Ubuntu"\nID=ubuntu\nVERSION_ID="24.04"\n')
        self.addCleanup(tmp.unlink)
        run = lambda body: subprocess.run(['bash', '-c', 'NAME=workbench\n' + body + '\necho "$NAME"'], capture_output=True, text=True).stdout.strip()
        self.assertEqual(run('. %s 2>/dev/null || true' % tmp), 'Ubuntu', 'control: the old line replaced the name')
        for path in SERVER + WSL:
            lines = os_release_lines(path.read_text())
            for line in lines:
                with self.subTest(path=path.name, line=line.strip()):
                    self.assertEqual(run(line.replace('/etc/os-release', str(tmp))), 'workbench')

    def test_the_server_installer_still_tells_a_non_ubuntu_machine(self):
        text = SERVER[0].read_text()
        self.assertRegex(text, r'OS_ID=')
        self.assertIn('Not Ubuntu', text)


class StartingFolder(unittest.TestCase):
    def test_the_server_installer_leaves_its_starting_folder_before_acting_as_the_service_user(self):
        for path in SERVER:
            lines = path.read_text().splitlines()
            first_sudo_u = next(i for i, l in enumerate(lines) if re.search(r'\bsudo -u \$U\b', l) and not l.lstrip().startswith('#'))
            cd_root = [i for i, l in enumerate(lines) if re.match(r'\s*cd /(\s|$)', l)]
            with self.subTest(path=path.name):
                self.assertTrue(cd_root and cd_root[0] < first_sudo_u, 'cd / must come before the first sudo -u $U')

    def test_the_messages_still_name_the_installer_the_user_ran(self):
        """After cd /, $0 is printed as the user typed it; the installer reads nothing through it."""
        text = SERVER[0].read_text()
        for use in re.findall(r'.*\$0.*', text):
            self.assertRegex(use, r'(fail|echo|say|Run as|  The web terminal)', use)



def functions(path):
    """The installer's functions on their own (they are defined before it does anything): from the service part to the --browser option."""
    text = path.read_text()
    return text[text.index('worker_version() {'):text.index('if [[ "${1:-}" == "--browser" ]]')]


class Machine(unittest.TestCase):
    """The installer's own functions, run in bash with stand-ins for systemctl, dpkg and the rest."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.home = Path(t.name)
        self.base = self.home / 'Procurator' / 'builder'
        self.base.mkdir(parents=True)
        (self.home / 'bin').mkdir()
        self.log = self.home / 'log'
        self.log.write_text('')

    def tool(self, name, body):
        p = self.home / 'bin' / name
        p.write_text('#!/bin/bash\necho "%s $*" >> "%s"\n%s\n' % (name, self.log, body))
        p.chmod(0o755)

    def service(self, started):
        self.tool('systemctl', 'case "$1" in show) echo "%s" ;; esac; exit 0' % time.strftime('%a %Y-%m-%d %H:%M:%S %Z', time.localtime(started)))

    def run_in(self, body, path=SERVER[0], **env):
        script = 'set -euo pipefail\nU=procurator; UH=%s; BASE=%s\nsay() { echo "==> $*"; }; fail() { echo "STOP: $*" >&2; exit 1; }\n%s\n%s' % (self.home, self.base, functions(path), body)
        return subprocess.run(['bash', '-c', script], capture_output=True, text=True, env=dict(os.environ, PATH='%s:%s' % (self.home / 'bin', os.environ['PATH']), **env))

    def open_run(self, phase='cycles', version='1.8.7', master=True, worker_age=100):
        (self.base / 'worker.py').write_text("VERSION = '%s'  # words\n" % version)
        os.utime(self.base / 'worker.py', (time.time() - worker_age,) * 2)
        (self.base / 'config.json').write_text(json.dumps({'builds_dir': '~/Procurator/builds'}))
        (self.base / 'current.json').write_text(json.dumps({'id': 'd' * 16}))
        m = self.home / 'Procurator' / 'builds' / ('d' * 16) / 'master'
        m.mkdir(parents=True, exist_ok=True)
        for name, body in (('packet.json', {'id': 'd' * 16}), ('state.json', {'phase': phase})):
            (m / name).unlink(missing_ok=True)
            if master and (name != 'state.json' or phase):
                (m / name).write_text(json.dumps(body))


class StoppingTheBuilder(Machine):
    """0.3.12 (error E22): until builder 1.8.6 a normal stop cancelled an open master run. An update has to stop the builder."""

    def restart(self):
        self.log.write_text('')
        r = self.run_in('plan_stop; restart_builder')
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout, [l for l in self.log.read_text().splitlines() if l.startswith(('systemctl kill', 'systemctl restart'))]

    def test_a_builder_that_pauses_is_stopped_normally_and_an_older_one_abruptly(self):
        self.service(time.time() - 50)
        self.open_run()
        out, did = self.restart()
        self.assertIn('Master run dddddddddddddddd is open. It is paused for the restart and carries on by itself.', out)
        self.assertEqual(did, ['systemctl restart procurator-builder'])
        for version in ('1.8.6', '1.8.4', '1.8.0'):
            self.open_run(version=version)
            out, did = self.restart()
            self.assertIn('this builder (%s) would cancel it on a normal stop' % version, out)
            self.assertEqual(did, ['systemctl kill -s KILL procurator-builder', 'systemctl restart procurator-builder'])
        self.open_run(version='1.10.0')
        self.assertEqual(self.restart()[1], ['systemctl restart procurator-builder'], '1.10 is newer than 1.8.7')

    def test_an_install_that_stopped_half_way_left_an_older_builder_running(self):
        """worker.py is the new one, but the service started before it was written."""
        self.service(time.time() - 500)
        self.open_run(version='1.8.7', worker_age=100)
        self.assertEqual(self.restart()[1][0], 'systemctl kill -s KILL procurator-builder')

    def test_without_an_open_run_it_is_an_ordinary_restart(self):
        self.service(time.time() - 50)
        for phase in ('done', 'failed', 'stopped'):
            self.open_run(phase=phase, version='1.8.6')
            out, did = self.restart()
            self.assertEqual((out, did), ('', ['systemctl restart procurator-builder']), phase)
        self.open_run(phase=None, version='1.8.6')
        self.assertIn('would cancel it', self.restart()[0], 'a run that is still cloning is open too')
        self.open_run(master=False, version='1.8.6')
        self.assertIn('Build dddddddddddddddd is running now. The restart stops it; approve it again afterwards.', self.restart()[0])
        for bad in ('', '[]', '{"id": "../../x"}'):
            (self.base / 'current.json').write_text(bad)
            self.assertEqual(self.restart()[0], '', bad)

    def test_the_way_to_stop_is_chosen_before_the_files_are_replaced(self):
        for path in SERVER:
            text = path.read_text()
            self.assertLess(text.index('|| plan_stop'), text.index("base64 -d > $BASE/worker.py.new"))
            self.assertEqual(len(re.findall(r'^\s*systemctl restart procurator-builder', text, re.M)), 1, 'only restart_builder restarts it')

    def test_an_update_knows_the_server_from_the_boxs_own_settings(self):
        line = next(l for l in SERVER[0].read_text().splitlines() if l.startswith('[[ -n "$HOST" ]] || HOST="$(python3'))
        run = lambda host: subprocess.run(['bash', '-c', 'set -euo pipefail\nBASE=%s\nHOST=%s\n%s\necho "[$HOST]"' % (self.base, host, line)], capture_output=True, text=True).stdout.strip()
        self.assertEqual(run(''), '[]', 'a new box has no settings yet')
        (self.base / 'config.json').write_text(json.dumps({'relay': ['ssh', '-i', 'key', 'root@192.0.2.10']}))
        self.assertEqual((run(''), run('root@192.0.2.20')), ('[root@192.0.2.10]', '[root@192.0.2.20]'))


class TheBrowser(Machine):
    """0.3.12: --browser. The real installation is in the install gate; here what must never change, and what it says when it cannot."""

    def test_the_sandbox_is_never_turned_off_and_ubuntus_limit_is_never_touched(self):
        for path in [*SERVER, BUILDER / 'worker.py']:
            code = [l for l in path.read_text().splitlines() if not l.lstrip().startswith(('#', '//'))]
            for word in ('--no-sandbox', 'chromiumSandbox: false', 'apparmor_restrict', 'kernel.apparmor', 'sysctl -w', 'aa-disable', 'apparmor_parser'):
                self.assertEqual([l for l in code if word in l], [], '%s in %s' % (word, path.name))
        self.assertIn('-p NoNewPrivileges=yes -p PrivateTmp=yes -p ProtectSystem=full', SERVER[0].read_text(), 'proven under the service\'s own restrictions')

    def test_playwright_is_the_version_the_checks_on_github_use_and_its_content_is_known(self):
        text = SERVER[0].read_text()
        version = re.search(r'^PW_VERSION=(\S+)$', text, re.M).group(1)
        self.assertEqual(version, re.search(r"PLAYWRIGHT_NODE_VERSION: '?([\d.]+)", (X / '.github' / 'workflows' / 'tests.yml').read_text()).group(1))
        self.assertEqual(len(base64.b64decode(re.search(r"^PW_SHA512='([^']+)'$", text, re.M).group(1), validate=True)), 64)
        self.assertLess(text.index('== "$PW_SHA512" ]]'), text.index('tar -xzf "$tmp/pw.tgz"'), 'compared before it is unpacked')

    def why(self, **env):
        r = self.run_in('browser_on || echo "WHY: $WHY"', **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_what_it_says_when_it_cannot(self):
        (self.base / 'worker.py').write_text("VERSION = '1.8.7'\n")
        for name in ('apt-get', 'curl', 'systemd-run'):
            self.tool(name, 'exit 1')
        self.tool('dpkg', 'echo arm64')
        self.assertIn('WHY: Google makes Chrome for Linux servers with an amd64 processor only, and this one is arm64.', self.why())
        self.tool('dpkg', 'echo amd64')
        (self.base / 'worker.py').write_text("VERSION = '1.8.6'\n")
        self.assertIn('The builder here is 1.8.6, and the browser needs 1.8.7. Run this installer without options first', self.why())
        self.assertEqual([l for l in self.log.read_text().splitlines() if l.startswith(('apt-get', 'curl', 'systemd-run'))], [], 'and nothing was installed')


if __name__ == '__main__':
    unittest.main()
