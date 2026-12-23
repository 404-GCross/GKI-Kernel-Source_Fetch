"""Publish immutable environment parts first; a single writer merges the public index."""

import argparse
import copy
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from build_environment import pack
from kernel_targets import check_target

INDEX_TAG = 'gki-build-environments'
INDEX = 'environments.json'
BACKUP = 'environments.previous.json'
ENTRY = 'entry.json'


def check_sha(value):
    if not re.fullmatch('[0-9a-f]{64}', value):
        raise ValueError('无效的 SHA256')


def check_branch(entry, branch):
    android, kernel = entry['android_version'], entry['kernel_version']
    prefix = f'common-{android}-{kernel}-'
    if not branch.startswith(prefix):
        raise ValueError(f'环境系列不匹配: {branch}')
    check_target(android, kernel, branch[len(prefix):])


def validate_entry(entry):
    eid = entry['id']
    prefix = f'{entry["android_version"]}-{entry["kernel_version"]}-'
    if not re.fullmatch(re.escape(prefix) + '[a-f0-9]{8,64}', eid):
        raise ValueError(f'环境 ID 无效: {eid}')
    if entry.get('schema_version', 1) != 1:
        raise ValueError('不支持的环境元数据版本')
    if 'dependency_sha256' in entry:
        check_sha(entry['dependency_sha256'])
        if not entry['dependency_sha256'].startswith(eid[len(prefix):]):
            raise ValueError('环境 ID 与依赖摘要不一致')
    check_branch(entry, entry['manifest_branch'])
    if not isinstance(entry.get('manifest_branches', []), list) or not isinstance(entry.get('source_commits', {}), dict):
        raise ValueError('无效的 manifest 映射')
    for branch in entry.get('manifest_branches', []):
        check_branch(entry, branch)
    for branch, sha in entry.get('source_commits', {}).items():
        check_branch(entry, branch)
        if not re.fullmatch('[0-9a-f]{40}', sha):
            raise ValueError(f'无效的源码绑定: {branch}')
    archive = f'env-{eid}.tar.zst'
    if (entry['archive'] != archive or not isinstance(entry['parts'], list) or not 1 <= len(entry['parts']) <= 1000 or
            entry['build_system'] not in ('build.sh', 'bazel') or
            not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9._-]*', entry['release_tag'])):
        raise ValueError(f'无效的环境条目: {eid}')
    check_sha(entry['sha256'])
    for n, part in enumerate(entry['parts']):
        if (part['name'] != f'{archive}.part{n:03d}' or type(part['size']) is not int
                or not 0 < part['size'] < 2**31):
            raise ValueError(f'分卷顺序或大小异常: {eid} #{n}')
        check_sha(part['sha256'])


def validate_index(index):
    if index['schema_version'] != 1 or not isinstance(index['environments'], list):
        raise ValueError('无法识别环境索引')
    seen = set()
    for entry in index['environments']:
        validate_entry(entry)
        if entry['id'] in seen:
            raise ValueError(f'索引存在重复 ID: {entry["id"]}')
        seen.add(entry['id'])
    return index['environments']


def verify_parts(directory, entry):
    """Verify downloads in index order without creating another full-size file."""
    validate_entry(entry)
    total = hashlib.sha256()
    for part in entry['parts']:
        path = directory / part['name']
        digest = hashlib.sha256()
        with path.open('rb') as f:
            while chunk := f.read(1024**2):
                total.update(chunk)
                digest.update(chunk)
            if f.tell() != part['size'] or digest.hexdigest() != part['sha256']:
                raise ValueError(f'本地分卷校验失败: {path}')
    if total.hexdigest() != entry['sha256']:
        raise ValueError('整包 SHA256 不匹配')


def merge_index(current, records, targets):
    """Keep old IDs. A manifest can move, and different manifests can share one archive."""
    expected = {'common-{android_version}-{kernel_version}-{os_patch_level}'.format(**t) for t in targets}
    if not expected or len(records) != len(expected) or {r['branch'] for r in records} != expected:
        raise ValueError('构建结果不完整或重复，不更新环境索引')
    result = copy.deepcopy(current)
    entries = {e['id']: e for e in validate_index(result)}
    for record in sorted(records, key=lambda r: r['branch']):
        new, branch = record['entry'], record['branch']
        validate_entry(new)
        check_branch(new, branch)
        for old in entries.values():
            active = old.get('manifest_branches', [old['manifest_branch']])
            if branch in active:
                old['manifest_branches'] = [b for b in active if b != branch]
                old.get('source_commits', {}).pop(branch, None)
        item = entries.pop(new['id'], copy.deepcopy(new))
        for key in ('release_tag', 'sha256', 'parts', 'manifest_branch', 'build_system', 'dependency_sha256'):
            if item.get(key) != new.get(key):
                raise ValueError(f'拒绝覆盖同一 ID 的不同内容: {new["id"]}')
        item['manifest_branches'] = sorted(set(item.get('manifest_branches', [])) | {branch})
        if record.get('common'):
            item.setdefault('source_commits', {})[branch] = record['common']
        entries = {item['id']: item, **entries}
    result['environments'] = list(entries.values())
    validate_index(result)
    return result


def gh(*args):
    return subprocess.check_output(['gh', *args], text=True, stderr=subprocess.PIPE)


class Release:
    """All writes are create-only or rename-by-asset-ID. Never clobber a live asset."""

    def __init__(self, tag):
        self.tag = tag
        self.repo = os.environ['GITHUB_REPOSITORY']
        self.api = f'repos/{self.repo}/releases'

    def assets(self):
        try:
            data = json.loads(gh('api', f'{self.api}/tags/{self.tag}'))
        except subprocess.CalledProcessError as exc:
            if 'HTTP 404' in exc.stderr:
                return None
            raise
        assets = data['assets']
        if len(assets) >= 30:
            pages = gh('api', '--paginate', '--slurp', f'{self.api}/{data["id"]}/assets?per_page=100')
            assets = [asset for page in json.loads(pages) for asset in page]
        return {a['name']: a for a in assets}

    def ensure(self):
        assets = self.assets()
        if assets is None:
            gh('release', 'create', self.tag, '--repo', self.repo, '--target', os.environ['GITHUB_SHA'],
               '--title', self.tag, '--notes', 'GKI build environments (without common/)', '--latest=false')
            assets = self.assets()
        if assets is None:
            raise RuntimeError(f'无法确认 Release: {self.tag}')
        return assets

    def read(self, asset):
        text = gh('api', '-H', 'Accept: application/octet-stream', f'{self.api}/assets/{asset["id"]}')
        if asset.get('digest') != 'sha256:' + hashlib.sha256(text.encode()).hexdigest():
            raise ValueError(f'远端 JSON 摘要不匹配: {asset["name"]}')
        return json.loads(text)

    def rename(self, asset, name):
        gh('api', '-X', 'PATCH', f'{self.api}/assets/{asset["id"]}', '-f', 'name=' + name)

    def upload(self, path):
        gh('release', 'upload', self.tag, str(path), '--repo', self.repo)

    def upload_json(self, name, data):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / name
            path.write_text(json.dumps(data, indent=2) + '\n')
            self.upload(path)
        asset = self.assets()[name]
        if self.read(asset) != data:
            raise ValueError(f'远端回读不一致: {name}')
        return asset


def check_parts(parts, assets):
    for part in parts:
        asset = assets[part['name']]
        if (asset['state'] != 'uploaded' or asset['size'] != part['size']
                or asset.get('digest') != 'sha256:' + part['sha256']):
            raise ValueError(f'分卷未就绪或校验失败: {part["name"]}')


def publish_package(directory, release):
    plan = json.loads((directory / 'plan.json').read_text())
    meta = plan['meta']
    assets = release.ensure()
    if ENTRY in assets:
        entry = release.read(assets[ENTRY])
        validate_entry(entry)
        if (entry['id'] != meta['id'] or entry['release_tag'] != release.tag or
                entry['dependency_sha256'] != meta['dependency_sha256']):
            raise ValueError('已存在的环境与本次依赖不一致')
        check_parts(entry['parts'], assets)
        print(f'复用已验证的 {meta["id"]}')
    else:
        entry = pack(directory.parent / 'workspace', plan['files'], meta, directory)
        validate_entry(entry)
        existing = [p for p in entry['parts'] if p['name'] in assets]
        check_parts(existing, assets)
        for part in entry['parts']:
            if part['name'] not in assets:
                release.upload(directory / part['name'])
        check_parts(entry['parts'], release.assets())
        # Commit marker: incomplete releases are never advertised as ready.
        release.upload_json(ENTRY, entry)
    return dict(branch=meta['manifest_branch'], common=plan['common'], entry=entry)


def publish_index(release, records, targets, run):
    assets = release.ensure()
    if INDEX not in assets and BACKUP in assets:
        # Interrupted after renaming the old asset. Restore it before merging again.
        validate_index(release.read(assets[BACKUP]))
        release.rename(assets[BACKUP], INDEX)
        assets = release.assets()
    old = assets.get(INDEX)
    if not old and assets:
        raise ValueError('已有 Release 缺少有效索引，拒绝以空索引覆盖')
    current = release.read(old) if old else dict(schema_version=1, environments=[])
    merged = merge_index(current, records, targets)
    if current == merged:
        return
    if not old:
        release.upload_json(INDEX, merged)
        return
    staged = release.upload_json(f'environments.{run}.json', merged)
    if release.assets()[INDEX]['id'] != old['id']:
        raise RuntimeError('索引已被其他任务修改')
    if BACKUP in assets:
        release.rename(assets[BACKUP], f'environments.backup-{assets[BACKUP]["id"]}.json')
    try:
        release.rename(old, BACKUP)
        release.rename(staged, INDEX)
    except Exception:
        live = release.assets()
        if INDEX not in live and live.get(BACKUP, {}).get('id') == old['id']:
            release.rename(live[BACKUP], INDEX)
        raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['package', 'index', 'verify'])
    parser.add_argument('directory', type=Path)
    parser.add_argument('--id')
    args = parser.parse_args()
    directory = args.directory
    if args.mode == 'verify':
        entries = validate_index(json.loads((directory / INDEX).read_text()))
        selected = next((e for e in entries if e['id'] == args.id), None)
        if selected is None:
            parser.error('请用 --id 指定索引中的环境 ID')
        verify_parts(directory, selected)
        print(f'{args.id}: 分卷大小、分卷和整包 SHA256 校验通过')
    elif args.mode == 'package':
        meta = json.loads((directory / 'plan.json').read_text())['meta']
        record = publish_package(directory, Release('gki-env-' + meta['id']))
        (directory / f'{record["branch"]}.json').write_text(json.dumps(record))
    else:
        records = [json.loads(p.read_text()) for p in directory.glob('common-*.json')]
        for record in records:
            entry = record['entry']
            validate_entry(entry)
            release = Release(entry['release_tag'])
            assets = release.assets()
            if release.read(assets[ENTRY]) != entry:
                raise ValueError('发布结果与远端条目不一致')
            check_parts(entry['parts'], assets)
        publish_index(Release(INDEX_TAG), records, json.loads(os.environ['TARGETS']),
                      os.environ['GITHUB_RUN_ID'] + '-' + os.environ['GITHUB_RUN_ATTEMPT'])
        for record in records:
            print(record['branch'], '→', record['entry']['id'])


if __name__ == '__main__':
    try:
        main()
    except subprocess.CalledProcessError as exc:
        raise SystemExit(exc.stderr or str(exc)) from exc
