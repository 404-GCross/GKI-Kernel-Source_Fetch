"""No network: use local Git checkouts, the real tar/zstd and an in-memory release."""

import base64
import copy
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'scripts'))

import build_environment as build
import environment_release as release
from kernel_targets import add_bindings, matrix, metadata


def fixture(name):
    return json.loads((HERE / 'fixtures' / name).read_text())


def digest(data):
    return hashlib.sha256(data).hexdigest()


class FakeRelease:
    def __init__(self, tag, index=None):
        self.tag = tag
        self.data = {}
        self.fail_swap = False
        self.uploads = 0
        if index:
            self.upload_json(release.INDEX, index)

    def assets(self):
        return {name: dict(id=digest(data), name=name, size=len(data), state='uploaded',
                           digest='sha256:' + digest(data)) for name, data in self.data.items()}

    ensure = assets

    def read(self, asset):
        return json.loads(self.data[asset['name']])

    def rename(self, asset, name):
        if self.fail_swap and name == release.INDEX and asset['name'] != release.BACKUP:
            raise RuntimeError('模拟索引切换中断')
        assert name not in self.data
        self.data[name] = self.data.pop(asset['name'])

    def upload(self, path):
        assert path.name not in self.data
        self.uploads += 1
        self.data[path.name] = path.read_bytes()

    def upload_json(self, name, data):
        assert name not in self.data
        self.data[name] = json.dumps(data).encode()
        return self.assets()[name]


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.out = self.base / 'package'
        self.out.mkdir()
        self.root = self.base / 'workspace'
        self.root.mkdir()
        self.lock = ET.Element('manifest')
        self.common = ET.fromstring('<project name="kernel/common" path="common" revision="lts">'
                                    '<linkfile src="bazel.WORKSPACE" dest="WORKSPACE"/></project>')
        self.project('build/kernel', ['kleaf/bazel.sh', 'build.sh'])
        ET.SubElement(self.lock[0], 'linkfile', src='kleaf/bazel.sh', dest='tools/bazel')
        (self.root / 'tools').mkdir()
        (self.root / 'tools/bazel').symlink_to('../build/kernel/kleaf/bazel.sh')
        self.project('prebuilts', ['clang/host/linux-x86/clang-r1/bin/clang',
                                   'clang/host/linux-x86/clang-r1/bin/ld.lld',
                                   'bazel/linux-x86_64/bazel', 'rust/linux-x86/r1/bin/rustc',
                                   '.netrc', 'out/cache', '.cache/secret', '.ssh/id_rsa'])

    def project(self, name, files):
        folder = self.root / name
        folder.mkdir(parents=True)
        build.git(folder, 'init', '-q')
        for file in files:
            path = folder / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'#!/bin/sh\nexit 0\n')
            path.chmod(0o755)
        build.git(folder, 'add', '-f', '.')
        build.git(folder, '-c', 'user.email=test@example.org', '-c', 'user.name=Test',
                  '-c', 'commit.gpgsign=false', 'commit', '-qm', 'fixture')
        ET.SubElement(self.lock, 'project', name='kernel/' + name, path=name,
                      revision=build.git(folder, 'rev-parse', 'HEAD'))

    def prepare(self, patch='lts'):
        return build.prepare(self.root, 'android16', '6.12', patch, self.lock, self.common)

    def test_archive_round_trip(self):
        for file in ('common/Makefile', '.repo/token', 'out/cache', 'prebuilts/token'):
            path = self.root / file
            path.parent.mkdir(exist_ok=True)
            path.touch()
        meta, files = self.prepare()
        entry = build.pack(self.root, files, meta, self.out, part_size=173)
        release.validate_entry(entry)
        self.assertGreater(len(entry['parts']), 1)
        data = b''
        for part in entry['parts']:
            chunk = (self.out / part['name']).read_bytes()
            self.assertEqual((len(chunk), digest(chunk)), (part['size'], part['sha256']))
            data += chunk
        self.assertEqual(digest(data), entry['sha256'])
        dest = self.base / 'extracted'
        dest.mkdir()
        subprocess.run(['tar', '--zstd', '-xf', '-'], cwd=dest, input=data, check=True)
        names = {p.relative_to(dest).as_posix() for p in dest.rglob('*')}
        self.assertFalse(names.intersection({'common', '.repo', 'out', 'prebuilts/.git', 'prebuilts/.ssh',
                                             'prebuilts/.netrc', 'prebuilts/.cache', 'prebuilts/out', 'prebuilts/token'}))
        self.assertEqual(os.readlink(dest / 'WORKSPACE'), 'common/bazel.WORKSPACE')
        self.assertEqual(os.readlink(dest / 'tools/bazel'), '../build/kernel/kleaf/bazel.sh')
        self.assertTrue(os.access(dest / 'tools/bazel', os.X_OK))
        self.assertEqual(json.loads((dest / 'environment.json').read_text()), meta)
        self.assertEqual(digest((dest / meta['manifest']).read_bytes()), meta['manifest_sha256'])
        self.assertEqual(len(ET.parse(dest / meta['manifest']).findall('project')), 2)

    def test_dependencies_define_id(self):
        def make(patch):
            meta, _ = self.prepare(patch)
            for path in ['environment.json', build.LOCK, 'WORKSPACE']:
                (self.root / path).unlink()
            return meta['id']
        original = make('lts')
        self.common.set('revision', 'b' * 40)
        self.lock[:] = list(reversed(self.lock[:]))
        self.assertEqual(original, make('2026-12'))
        self.common[0].set('src', 'another.WORKSPACE')
        changed = make('lts')
        self.assertNotEqual(original, changed)
        self.project('external/bazel-skylib', ['BUILD.bazel'])
        self.assertNotEqual(changed, make('lts'))

    def test_legacy_build_sh(self):
        ET.SubElement(self.lock[0], 'linkfile', src='build.sh', dest='build/build.sh')
        (self.root / 'build/build.sh').symlink_to('kernel/build.sh')
        meta, _ = build.prepare(self.root, 'android12', '5.10', 'lts', self.lock, self.common)
        self.assertEqual(meta['build_system'], 'build.sh')

    def test_aosp_tool_locations(self):
        self.project('prebuilts-master', ['clang/host/linux-x86/clang-r1/bin/clang',
                                          'clang/host/linux-x86/clang-r1/bin/ld.lld'])
        self.project('prebuilts/kernel-build-tools', ['bazel/linux-x86_64/bazel'])
        self.project('prebuilts/rust-toolchain', ['linux-x86/1.91.1.p5/bin/rustc'])
        ET.SubElement(self.lock[0], 'linkfile', src='build.sh', dest='build/build.sh')
        (self.root / 'build/build.sh').symlink_to('kernel/build.sh')
        files, _, _ = build.checked_files(self.root, self.lock, self.common)
        old = {p for p in files if not p.is_relative_to('prebuilts/clang')}
        self.assertEqual(build.check_tools(self.root, old, '5.10'), 'build.sh')
        newer = {p for p in files if not p.is_relative_to('prebuilts/bazel')}
        self.assertEqual(build.check_tools(self.root, newer, '6.12'), 'bazel')
        newest = {p for p in newer if not p.is_relative_to('prebuilts/rust')}
        self.assertEqual(build.check_tools(self.root, newest, '6.18'), 'bazel')

    def test_exclude_before_sync(self):
        (self.root / '.repo').mkdir()
        original = copy.deepcopy(self.lock)
        original.append(self.common)
        build.exclude_common(self.root, original)
        overlay = ET.parse(self.root / '.repo/local_manifests/no-common.xml')
        self.assertEqual(overlay.find('remove-project').get('name'), 'kernel/common')
        with self.assertRaises(ValueError):
            build.checked_files(self.root, original, self.common)

    def test_invalid_lock_and_missing_tools(self):
        files, _, _ = build.checked_files(self.root, self.lock, self.common)
        for name in ('clang', 'rustc', 'bazel'):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, name):
                build.check_tools(self.root, {p for p in files if p.name != name}, '6.12')
        self.lock[0].set('revision', 'main')
        with self.assertRaises(ValueError):
            self.prepare()

    def test_refuse_unsafe_layout(self):
        self.common[0].set('dest', '../escape')
        with self.assertRaisesRegex(ValueError, '工作树'):
            self.prepare()
        self.assertFalse((self.base / 'escape').is_symlink())
        self.common[0].set('dest', 'WORKSPACE')
        ET.SubElement(self.lock, 'remote', name='aosp', fetch='https://user:secret@example.org/')
        with self.assertRaisesRegex(ValueError, '认证信息'):
            self.prepare()

    def test_resume_and_validate_before_reuse(self):
        meta, files = self.prepare()
        (self.out / 'plan.json').write_text(json.dumps(dict(meta=meta, files=list(map(str, files)), common=None)))
        remote = FakeRelease('gki-env-' + meta['id'])
        first = release.publish_package(self.out, remote)
        self.assertEqual(release.publish_package(self.out, remote), first)
        self.assertEqual(remote.uploads, 1)
        # A previous job uploaded all parts, but died before publishing entry.json.
        del remote.data[release.ENTRY]
        for part in first['entry']['parts']:
            (self.out / part['name']).unlink()
        self.assertEqual(release.publish_package(self.out, remote), first)
        self.assertEqual(remote.uploads, 1)
        remote.data[first['entry']['parts'][0]['name']] = b'corrupted'
        with self.assertRaises(ValueError):
            release.publish_package(self.out, remote)

    def test_index_merge_and_recovery(self):
        old = fixture('environments.json')
        remote = FakeRelease(release.INDEX_TAG, old)
        meta, files = self.prepare()
        entry = build.pack(self.root, files, meta, self.out)
        record = dict(branch=meta['manifest_branch'], common='f'*40, entry=entry)
        targets = matrix('environment', 'android16-6.12', 'lts')
        with self.assertRaises(ValueError):
            release.publish_index(remote, [record], matrix('environment', 'all', 'lts'), '1')
        self.assertEqual(json.loads(remote.data[release.INDEX]), old)
        remote.fail_swap = True
        with self.assertRaises(RuntimeError):
            release.publish_index(remote, [record], targets, '2')
        self.assertEqual(json.loads(remote.data[release.INDEX]), old)
        remote.fail_swap = False
        release.publish_index(remote, [record], targets, '3')
        new = json.loads(remote.data[release.INDEX])
        self.assertEqual(len(new['environments']), 2)
        self.assertEqual(new['environments'][1]['manifest_branches'], ['common-android16-6.12-2026-12'])
        self.assertEqual(new, release.merge_index(new, [record], targets))
        conflict = copy.deepcopy(record)
        conflict['entry']['sha256'] = 'a' * 64
        with self.assertRaises(ValueError):
            release.merge_index(new, [conflict], targets)
        other = dict(record, branch='common-android16-6.12-2026-12')
        merged = release.merge_index(new, [other], matrix('environment', 'android16-6.12', '2026-12'))
        self.assertEqual(len(merged['environments']), 2)
        self.assertEqual(len(merged['environments'][0]['manifest_branches']), 2)

    def test_other_series_kept_and_empty_or_invalid_index_rejected(self):
        old = fixture('environments.json')
        meta, files = build.prepare(self.root, 'android15', '6.6', 'lts', self.lock, self.common)
        new = build.pack(self.root, files, meta, self.out)
        record = dict(branch=meta['manifest_branch'], entry=new)
        targets = matrix('environment', 'android15-6.6', 'lts')
        updated = release.merge_index(old, [record], targets)
        self.assertEqual(updated['environments'][1], old['environments'][0])
        remote = FakeRelease(release.INDEX_TAG)
        remote.upload_json(release.BACKUP, old)
        release.publish_index(remote, [record], targets, '4')
        self.assertEqual(json.loads(remote.data[release.INDEX]), updated)
        remote.data[release.INDEX] = b'broken'
        with self.assertRaises(ValueError):
            release.publish_index(remote, [record], targets, '5')
        self.assertEqual(remote.data[release.INDEX], b'broken')

    def test_cross_project_fixture(self):
        index = fixture('environments.json')
        entry, = release.validate_index(index)
        for key, value in fixture('environment.json').items():
            self.assertEqual(entry[key], value)
        data = base64.b64decode((HERE / 'fixtures/archive.b64').read_bytes())
        self.assertEqual(entry['sha256'], digest(data))
        offset = 0
        for part in entry['parts']:
            (self.out / part['name']).write_bytes(data[offset:offset+part['size']])
            offset += part['size']
        release.verify_parts(self.out, entry)
        subprocess.run(['tar', '--zstd', '-xf', '-'], input=data, cwd=self.out, check=True)
        self.assertEqual(json.loads((self.out / 'environment.json').read_text()), fixture('environment.json'))
        self.assertEqual(digest((self.out / entry['manifest']).read_bytes()), entry['manifest_sha256'])
        (self.out / entry['parts'][0]['name']).write_bytes(b'corrupt')
        with self.assertRaises(ValueError):
            release.verify_parts(self.out, entry)
        expected = fixture('source-metadata.json')
        mf = 'VERSION = 6\nPATCHLEVEL = 12\nSUBLEVEL = 97\n'
        args = ('android16', '6.12', '2026-12', '97')
        rows = matrix('source', 'android16-6.12', '2026-12')
        add_bindings(rows, index)
        self.assertEqual(metadata(*args, expected['aosp_commit'], mf, rows[0]['binding'])[0], expected)
        self.assertNotIn('environment_id', metadata(*args, 'e'*40, mf, rows[0]['binding'])[0])
        entry['parts'].reverse()
        with self.assertRaises(ValueError):
            release.validate_index(index)
