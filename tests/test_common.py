"""Exercise the actual common job against temporary file:// remotes only."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

from kernel_targets import TARGETS, matrix, metadata


def makefile(kernel, sub):
    major, minor = kernel.split('.')
    return f'VERSION = {major}\nPATCHLEVEL = {minor}\nSUBLEVEL = {sub}\n'


class SourceTests(unittest.TestCase):
    def test_matrix_and_aliases(self):
        rows = matrix('source')
        self.assertEqual(len(matrix('environment', 'all', 'lts')), len(TARGETS))
        self.assertEqual(len(matrix('source', 'android16-6.12', '2026-12')), 1)
        with self.assertRaises(ValueError):
            matrix('environment', 'android16-6.6', 'lts')
        with self.assertRaises(ValueError):
            matrix('environment', 'all', '2026-13')
        outputs, aliases = set(), set()
        for row in rows:
            android, kernel = row['android_version'], row['kernel_version']
            sub, patch = row['sub_level'], row['os_patch_level']
            # Deliberately collide every LTS with a dated snapshot.
            actual = sub if sub != 'X' else next(r['sub_level'] for r in rows if r['android_version'] == android)
            info, branch, alias = metadata(android, kernel, patch, sub, 'a'*40, makefile(kernel, actual))
            self.assertEqual(info['sub_level'], actual)
            self.assertNotIn(branch, outputs)
            outputs.add(branch)
            if alias:
                self.assertNotIn(alias, aliases)
                aliases.add(alias)
                self.assertNotEqual(patch, 'lts')
        self.assertIn('android16-6.12-97-2026-12-common', outputs)
        self.assertIn('android16-6.12-38-2025-08-common', outputs)
        self.assertIn('android16-6.12-38-2025-09-common', outputs)
        self.assertIn('android16-6.12-38-common', aliases)
        self.assertEqual(len(aliases), len({(r['android_version'], r['sub_level']) for r in rows if r['sub_level'] != 'X'}))

    def test_monthly_version_guards(self):
        for text in ['', makefile('6.12', '98'), makefile('6.6', '97')]:
            with self.assertRaises(ValueError):
                metadata('android16', '6.12', '2026-12', '97', 'a'*40, text)
        args = ('android16', '6.12', 'lts', 'X', 'a'*40)
        self.assertEqual(metadata(*args, makefile('6.12', '97'))[1:], ('android16-6.12-97-lts-common', ''))
        self.assertEqual(metadata(*args, makefile('6.12', '999'))[2], 'android16-6.12-999-common')

    def test_offline_checkout_and_atomic_push(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        workflow = yaml.safe_load((ROOT / '.github/workflows/build.yml').read_text())
        steps = {s['name']: s['run'] for s in workflow['jobs']['publish-source']['steps'] if 'run' in s}
        env = dict(PATH=os.environ['PATH'], HOME=str(base), GIT_ALLOW_PROTOCOL='file',
                   GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1',
                   GIT_CONFIG_COUNT='1', GIT_CONFIG_KEY_0=f'url.{base.as_uri()}/.insteadOf',
                   GIT_CONFIG_VALUE_0='https://android.googlesource.com/kernel/',
                   GITHUB_SERVER_URL=base.as_uri(), GITHUB_REPOSITORY='snapshots',
                   ANDROID_VERSION='android16', KERNEL_VERSION='6.12', OS_PATCH_LEVEL='2026-12',
                   SUB_LEVEL='97', PYTHONDONTWRITEBYTECODE='1')

        def git(repo, *args, data=None):
            return subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.org', *args],
                                  cwd=base / repo, env=env, text=True, input=data, check=True,
                                  stdout=subprocess.PIPE).stdout.strip()

        for repo in ('common', 'superproject', 'snapshots.git'):
            git('.', 'init', '--bare', '-q', repo)
        branch = 'android16-6.12-2026-12'
        normal = 'refs/heads/' + branch
        deprecated = 'refs/heads/deprecated/' + branch
        super_ref = 'refs/heads/common-' + branch
        blob = git('common', 'hash-object', '-w', '--stdin', data=makefile('6.12', '97'))
        tree = git('common', 'mktree', data=f'100644 blob {blob}\tMakefile\n')
        commits = [git('common', 'commit-tree', tree, '-m', label) for label in ['normal', 'old', 'archived']]
        git('common', 'update-ref', normal, commits[0])
        git('common', 'update-ref', deprecated, commits[1])
        git('common', 'update-ref', 'refs/heads/archive', commits[2])
        super_tree = git('superproject', 'mktree', data=f'160000 commit {commits[2]}\tcommon\n')
        git('superproject', 'update-ref', super_ref, git('superproject', 'commit-tree', super_tree, '-m', 'pin'))
        for i, ref in enumerate([normal, deprecated, super_ref, None]):
            path = base / str(i)
            path.mkdir()
            env.update(RUNNER_TEMP=str(path), GITHUB_ENV=str(path / 'env'), GITHUB_STEP_SUMMARY=str(path / 'summary'))
            proc = subprocess.run(['bash', '-ec', 'sleep() { :; }\n' + steps['同步内核源码']],
                                  env=env, cwd=path, text=True, capture_output=True)
            if ref is None:
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn('::error::', proc.stdout)
                self.assertFalse((path / 'env').exists())
                break
            self.assertEqual(proc.returncode, 0, proc.stderr)
            env['AOSP_COMMIT'] = git(path / 'common', 'rev-parse', 'HEAD')
            self.assertEqual(env['AOSP_COMMIT'], commits[i])
            subprocess.run([sys.executable, '-B', 'scripts/kernel_targets.py', 'metadata'], cwd=ROOT, env=env, check=True)
            env.update(line.split('=', 1) for line in (path / 'env').read_text().splitlines())
            subprocess.run(['bash', '-ec', 'sleep() { :; }\n' + steps['推送源码到代码仓库']],
                           cwd=path / 'common', env=env, check=True, capture_output=True)
            snapshot = git('snapshots.git', 'rev-parse', env['TARGET_BRANCH'])
            self.assertEqual(snapshot, git('snapshots.git', 'rev-parse', env['LEGACY_BRANCH']))
            self.assertEqual(git('snapshots.git', 'rev-list', '--count', snapshot), '1')
            info = json.loads(git('snapshots.git', 'show', snapshot + ':source-metadata.json'))
            self.assertEqual(info['aosp_commit'], commits[i])
            git('superproject' if ref == super_ref else 'common', 'update-ref', '-d', ref)
