"""A read-only source archive of one commit, for a disposable lab (X-LAB packet 06). Standard library only.

The controller never runs the code under test. It only asks git for a tar of one commit's tree (`git archive`), which reads the
repository and runs nothing from it, then checks the result with lab_service.scan_archive before anything is sent to a lab.
"""
import re
import subprocess

SHA = re.compile(r'^[0-9a-f]{40}$')


class ArchiveError(ValueError):
    pass


def from_git(repo_dir, sha, max_bytes=64 * 1024 * 1024):
    """The tar bytes of commit `sha` in `repo_dir`: tracked files only, no .git, no working-tree changes."""
    if not SHA.match(str(sha)):
        raise ArchiveError('A source archive is for one 40-hex commit.')
    r = subprocess.run(['git', '-C', str(repo_dir), '-c', 'core.hooksPath=/dev/null', 'archive', '--format=tar', sha],
                       capture_output=True, timeout=120, env={'PATH': '/usr/bin:/bin', 'GIT_CONFIG_NOSYSTEM': '1', 'HOME': '/nonexistent'})
    if r.returncode != 0:
        raise ArchiveError('git archive failed: %s' % r.stderr.decode(errors='replace').strip()[:300])
    if len(r.stdout) > max_bytes:
        raise ArchiveError('The archive of %s is larger than %d MB.' % (sha[:12], max_bytes // 1048576))
    return r.stdout
