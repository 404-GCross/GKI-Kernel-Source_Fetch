"""Shared target selection and provenance for common snapshots and build environments."""

import argparse
import json
import os
import re
import sys
from pathlib import Path

from gki_fetch import DATA_DIR, TARGETS, parse_version


def check_target(android, kernel, patch):
    if (android, kernel) not in TARGETS or not re.fullmatch(r'lts|\d{4}-(?:0[1-9]|1[0-2])', patch):
        raise ValueError(f'不支持的目标: {android}-{kernel}-{patch}')


def source_rows(android, kernel, data_dir=DATA_DIR):
    path = Path(data_dir) / android / f'{kernel}.json'
    data = json.loads(path.read_text())
    if (data['android_version'], data['kernel_version']) != (android, kernel):
        raise ValueError(f'{path}: 版本组合不一致')
    dates = {}
    for item in data['entries']:
        patch = item['date']
        check_target(android, kernel, patch)
        prefix, _, sub = item['kernel'].rpartition('.')
        if (prefix != kernel or not sub.isdecimal() or patch == 'lts'
                or (patch in dates and dates[patch] != sub)):
            raise ValueError(f'{path}: 无效或冲突的记录 {item}')
        dates[patch] = sub
    # LTS 是移动分支，不能把上次扫描的子版本当作当前版本。
    if data.get('lts'):
        dates['lts'] = 'X'
    return dates


def matrix(mode, series='all', patch='all', data_dir=DATA_DIR):
    rows = []
    for android, kernel in TARGETS:
        if series not in ('all', f'{android}-{kernel}'):
            continue
        base = dict(android_version=android, kernel_version=kernel)
        if mode == 'environment':
            check_target(android, kernel, patch)
            rows.append(dict(base, os_patch_level=patch))
        else:
            for date, sub in sorted(source_rows(android, kernel, data_dir).items()):
                if patch in ('all', date):
                    rows.append(dict(base, os_patch_level=date, sub_level=sub))
    if not 1 <= len(rows) <= 256:
        raise ValueError(f'矩阵大小 {len(rows)}，需要 1~256 个目标：{series} / {patch}')
    return rows


def add_bindings(rows, index):
    # A branch name alone is insufficient for LTS: pass the observed SHA along with the ID.
    from environment_release import validate_index
    entries = validate_index(index)
    for row in rows:
        branch = 'common-{android_version}-{kernel_version}-{os_patch_level}'.format(**row)
        matches = [(e['source_commits'][branch], e['id']) for e in entries
                   if branch in e.get('source_commits', {})
                   and branch in e.get('manifest_branches', [e['manifest_branch']])]
        if len(matches) == 1:
            row['binding'] = ':'.join(matches[0])


def metadata(android, kernel, patch, expected, commit, makefile, binding='', data_dir=DATA_DIR):
    check_target(android, kernel, patch)
    dates = source_rows(android, kernel, data_dir)
    if dates.get(patch) != expected or not re.fullmatch('[0-9a-f]{40}', commit):
        raise ValueError('源码目标或 AOSP 提交无效')
    actual = parse_version(makefile)
    if not actual or '.'.join(actual[:2]) != kernel or expected not in ('X', actual[2]):
        raise ValueError(f'内核版本不匹配：期望 {kernel}.{expected}，实际 {actual}')
    sub = actual[2]
    branch = f'common-{android}-{kernel}-{patch}'
    info = dict(schema_version=1, android_version=android, kernel_version=kernel,
                sub_level=sub, os_patch_level=patch, aosp_commit=commit, manifest_branch=branch)
    bound_sha, _, eid = binding.partition(':')
    if bound_sha == commit and re.fullmatch(re.escape(f'{android}-{kernel}-') + '[0-9a-f]{8,64}', eid):
        info['environment_id'] = eid
    prefix = f'{android}-{kernel}-{sub}'
    # 归属按完整数据计算，单独重跑较早月份也不会抢占旧别名。
    owner = max((d for d, level in dates.items() if level == sub), default='lts')
    return info, f'{prefix}-{patch}-common', f'{prefix}-common' if patch == owner else ''


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['source', 'environment', 'metadata'])
    parser.add_argument('--series', default='all')
    parser.add_argument('--patch', default='all')
    parser.add_argument('--index', type=Path)
    args = parser.parse_args()
    if args.mode != 'metadata':
        rows = matrix(args.mode, args.series, args.patch)
        if args.mode == 'source' and args.index and args.index.is_file():
            try:
                add_bindings(rows, json.loads(args.index.read_text()))
            except (OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
                print(f'::warning::环境索引无效，仅同步源码：{exc}', file=sys.stderr)
        print(json.dumps(rows, separators=(',', ':')))
        return

    env = os.environ
    root = Path(env['RUNNER_TEMP'])
    common = root / 'common'
    info, branch, alias = metadata(
        env['ANDROID_VERSION'], env['KERNEL_VERSION'], env['OS_PATCH_LEVEL'],
        env['SUB_LEVEL'], env['AOSP_COMMIT'], (common / 'Makefile').read_text(),
        env.get('ENV_BINDING', ''))
    with (common / 'source-metadata.json').open('x') as f:
        print(json.dumps(info, indent=2), file=f)
    with open(env['GITHUB_ENV'], 'a') as f:
        print(f'TARGET_BRANCH={branch}\nLEGACY_BRANCH={alias}', file=f)
    print(f'{info["aosp_commit"]} → {branch} {alias}')


if __name__ == '__main__':
    main()
