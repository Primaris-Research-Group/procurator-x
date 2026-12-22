"""The builder installers on a new server (0.3.1). Two faults the install gate found on its first run (Dec 21), on a new
Ubuntu 24.04 machine:

1. The workbench installer read /etc/os-release into its own variables. That file sets NAME="Ubuntu", which replaced the
   builder's name (NAME="workbench"): the key was made for "Ubuntu", the line to paste said `machine add Ubuntu ...`, which
   the server refuses (names are lowercase), and the relay would refuse the builder too.
2. It ran commands as the service user (git config, Claude Code's installer, ssh-keygen) from the folder it was started in.
   Run as root from /root, or from any folder that user cannot read, git stops with "failed to stat" and the installer
   stops at step 2 of 7.
"""
import re
import subprocess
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


if __name__ == '__main__':
    unittest.main()
