"""Sync only manifest dependencies, lock their checkouts and package a GKI workspace."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from kernel_targets import check_target

AOSP = 'https://android.googlesource.com/kernel'
PART_SIZE = 1800 * 1024**2
LOCK = 'manifest.lock.xml'
EXCLUDE = {'.git', '.repo', 'out', '.cache', '.ccache', '.gradle', '.bazel', '.sccache',
           'bazel-out', 'bazel-bin', 'bazel-testlogs', 'bazel-cache', '__pycache__', '.pytest_cache',
           '.ssh', '.gnupg', '.aws', '.config', '.netrc', '_netrc', '.env', '.npmrc', '.kube',
           '.git-credentials', '.gitcookies', '.gitconfig', '.credentials', 'credentials.json',
           'id_rsa', 'id_ed25519', '.pypirc', '.docker', '.bazelrc.user', '.bazelisk', '.m2'}


def relative(name):
    path = Path(name)
    if path.is_absolute() or '..' in path.parts or not path.parts:
        raise ValueError(f'路径超出工作树: {name}')
    return path


def excluded(path):
    return (path.parts[0] == 'common' or path.parts[0].startswith('bazel-')
            or bool(EXCLUDE.intersection(path.parts)) or path.name.startswith('.env.')
            or path.suffix in ('.p12', '.pfx', '.key', '.pem', '.keystore', '.pyc'))


def git(root, *args):
    return subprocess.check_output(['git', *args], cwd=root, text=True).rstrip('\n')


def projects(manifest):
    result = {}
    for p in manifest.findall('project'):
        path = relative(p.get('path', p.attrib['name']))
        if path in result or p.find('project') is not None:
            raise ValueError(f'重复或嵌套的 manifest 项目: {path}')
        result[path] = p
    return result


def exclude_common(root, manifest):
    """Remove common before repo sync. Its workspace links still belong at the root."""
    common = projects(manifest)[Path('common')]
    if common.get('name') != 'kernel/common' or common.find('copyfile') is not None:
        raise ValueError('无法安全排除 common 或其 copyfile')
    overlay = ET.Element('manifest')
    ET.SubElement(overlay, 'remove-project', name=common.attrib['name'])
    local = root / '.repo/local_manifests'
    local.mkdir(exist_ok=True)
    ET.ElementTree(overlay).write(local / 'no-common.xml')
    return common


def common_revision(project, branch):
    # Only bind a source when the manifest actually identifies its revision.
    ref = project.get('revision', '').removeprefix('refs/heads/')
    if re.fullmatch('[a-f0-9]{40}', ref):
        return ref
    if ref not in (branch, f'deprecated/{branch}'):
        return None
    names = [f'refs/heads/{ref}']
    if ref == branch:
        names.append(f'refs/heads/deprecated/{branch}')
    heads = git('.', 'ls-remote', '--heads', f'{AOSP}/common', *names)
    refs = {name: sha for sha, name in (line.split() for line in heads.splitlines())}
    for name in names:
        if name in refs:
            return refs[name]
    # Same fallback as the common-only job. Fetch just the superproject's gitlinks.
    with tempfile.TemporaryDirectory() as tmp:
        git(tmp, 'init', '-q')
        git(tmp, 'fetch', '--depth=1', '--no-tags', f'{AOSP}/superproject', f'refs/heads/common-{branch}')
        link = git(tmp, 'ls-tree', 'FETCH_HEAD', '--', 'common')
        match = re.fullmatch(r'160000 commit ([a-f0-9]{40})\tcommon', link)
        return match[1] if match else None


def sync(root, branch):
    root.mkdir()
    subprocess.run(['repo', 'init', '-u', f'{AOSP}/manifest', '-b', branch, '--depth=1',
                    '--no-clone-bundle', '--no-use-superproject'], cwd=root, check=True)

    def export(name, *flags):
        path = root.parent / name
        subprocess.run(['repo', 'manifest', *flags, '-o', str(path)], cwd=root, check=True)
        return ET.parse(path).getroot()

    original = export('original.xml')
    common = exclude_common(root, original)
    if 'revision' not in common.attrib:
        default = original.find('default')
        if default is not None:
            remote_name = common.get('remote', default.get('remote'))
            remote = next((r for r in original.findall('remote') if r.get('name') == remote_name), None)
            revision = remote.get('revision') if remote is not None else None
            common.set('revision', revision or default.get('revision', ''))
    deps = projects(export('dependencies.xml'))
    if not deps or any(p.parts[0] == 'common' or project.get('name') == 'kernel/common'
                       for p, project in deps.items()):
        raise ValueError('排除 common 失败，已停止同步')
    try:
        sha = common_revision(common, branch.removeprefix('common-'))
    except subprocess.CalledProcessError:
        print('::warning::无法确认 common 提交；此环境将不自动绑定源码')
        sha = None
    subprocess.run(['repo', 'sync', '-c', '-j4', '--no-tags', '--no-clone-bundle',
                    '--no-manifest-update', '--no-use-superproject', '--retry-fetches=3'],
                   cwd=root, check=True)
    return export('locked.xml', '-r'), common, sha


def checked_files(root, locked, common):
    """Whitelist tracked, clean files plus repo linkfile/copyfile outputs only."""
    files, pins, layout = set(), [], []
    deps = projects(locked)
    for path, project in sorted(deps.items()):
        name, sha = project.attrib['name'], project.attrib['revision']
        directory = root / path
        if (excluded(path) or name == 'kernel/common' or not directory.resolve().is_relative_to(root)
                or not re.fullmatch('[0-9a-f]{40}', sha) or git(directory, 'rev-parse', 'HEAD') != sha
                or git(directory, 'rev-parse', '--show-toplevel') != str(directory)):
            raise ValueError(f'项目未锁定或不允许打包: {name} @ {path}')
        git(directory, 'diff', '--quiet', 'HEAD', '--')
        pins.append((str(path), name, sha))
        for file in git(directory, 'ls-files', '-z').split('\0'):
            if file and not excluded(path / file):
                files.add(path / file)

    # Linkfiles owned by common must remain relative and may dangle until common is installed.
    for path, project in [*deps.items(), (Path('common'), common)]:
        for item in project.findall('linkfile') + project.findall('copyfile'):
            src = item.attrib['src']
            dest = relative(item.attrib['dest'])
            if excluded(dest):
                continue
            source = path if src == '.' else path / relative(src)
            target = root / dest
            if target.parent.resolve() != target.parent:
                raise ValueError(f'布局路径经过符号链接: {dest}')
            if item.tag == 'linkfile':
                link = os.path.relpath(root / source, target.parent)
                if path == Path('common'):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.symlink_to(link)
                if not target.is_symlink() or os.readlink(target) != link:
                    raise ValueError(f'linkfile 不匹配: {dest}')
            elif (source not in files or target.is_symlink() or
                  target.read_bytes() != (root / source).read_bytes()):
                raise ValueError(f'copyfile 不匹配: {dest}')
            layout.append([item.tag, str(source), str(dest)])
            files.add(dest)

    for path in files:
        file = root / path
        if file.is_symlink():
            link = os.readlink(file)
            if os.path.isabs(link) or not file.resolve().is_relative_to(root):
                raise ValueError(f'不安全的链接: {path} -> {link}')
        elif not file.is_file():
            raise ValueError(f'缺失文件或未展开的子模块: {path}')
    return files, pins, sorted(layout)


def check_tools(root, files, kernel):
    def executable(path):
        file = root / path
        return (file.is_file() and os.access(file, os.X_OK) and file.resolve().relative_to(root) in files
                and (Path(path) in files or any(parent in files for parent in Path(path).parents)))

    def require(*patterns):
        if not any(executable(p.relative_to(root)) for pattern in patterns for p in root.glob(pattern)):
            raise ValueError(f'缺少可执行依赖: {" 或 ".join(patterns)}')

    # Android 12 uses prebuilts-master; newer manifests move Bazel and Rust independently.
    for tool in ('clang', 'ld.lld'):
        require(f'prebuilts/clang/host/linux-x86/*/bin/{tool}',
                f'prebuilts-master/clang/host/linux-x86/*/bin/{tool}')
    rust_dirs = ('prebuilts/rust', 'prebuilts/rust-toolchain')
    if kernel in ('6.6', '6.12', '6.18') or any((root / d).exists() for d in rust_dirs):
        require(*(f'{d}/**/bin/rustc' for d in rust_dirs))
    if kernel.startswith('5.') and executable('build/build.sh'):
        return 'build.sh'
    require('tools/bazel')
    require('prebuilts/bazel/linux-x86_64/bazel', 'prebuilts/kernel-build-tools/bazel/linux-x86_64/bazel')
    if not any(p.is_relative_to('build/kernel/kleaf') for p in files):
        raise ValueError('缺少 build/kernel/kleaf')
    return 'bazel'


def prepare(root, android, kernel, patch, locked, common):
    check_target(android, kernel, patch)
    root = root.resolve()
    files, pins, layout = checked_files(root, locked, common)
    system = check_tools(root, files, kernel)
    # A moving manifest name, a new common revision or repo XML ordering is not a new toolchain.
    identity = dict(format=1, build_system=system, projects=pins, layout=layout)
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    env_id = f'{android}-{kernel}-{digest[:24]}'
    lock = ET.tostring(locked, encoding='utf-8', xml_declaration=True)
    if re.search(rb'https?://[^/\s"]+@|(?:\?|&amp;)(token|key|access_token)=', lock, re.I):
        raise ValueError('锁定 manifest 包含认证信息')
    meta = dict(schema_version=1, id=env_id, android_version=android, kernel_version=kernel,
                manifest_branch=f'common-{android}-{kernel}-{patch}', build_system=system,
                dependency_sha256=digest, manifest=LOCK, manifest_sha256=hashlib.sha256(lock).hexdigest(),
                layout=layout)
    with (root / LOCK).open('xb') as f:
        f.write(lock)
    with (root / 'environment.json').open('x') as f:
        print(json.dumps(meta, indent=2), file=f)
    files.update([Path(LOCK), Path('environment.json')])
    return meta, files


def pack(root, files, meta, output, part_size=PART_SIZE):
    if not 0 < part_size < 2**31:
        raise ValueError('分卷必须小于 2 GiB')
    archive = f'env-{meta["id"]}.tar.zst'
    total = hashlib.sha256()
    parts = []
    # Stream directly to parts so the runner never needs two copies of the archive.
    with tempfile.TemporaryFile() as names:
        for path in sorted(files):
            names.write(os.fsencode(path) + b'\0')
        names.seek(0)
        cmd = ['tar', '--format=gnu', '--mtime=@0', '--owner=0', '--group=0', '--no-recursion',
               '-I', 'zstd -T0 -6', '-cf', '-', '--null', '-T', '-']
        with subprocess.Popen(cmd, cwd=root, stdin=names, stdout=subprocess.PIPE) as proc:
            while chunk := proc.stdout.read(min(1024**2, part_size)):
                if len(parts) >= 1000:
                    raise ValueError('超过 1000 个分卷')
                name = f'{archive}.part{len(parts):03d}'
                digest = hashlib.sha256()
                with (output / name).open('xb') as f:
                    while chunk:
                        f.write(chunk)
                        digest.update(chunk)
                        total.update(chunk)
                        chunk = proc.stdout.read(min(1024**2, part_size - f.tell()))
                    parts.append(dict(name=name, size=f.tell(), sha256=digest.hexdigest()))
            if proc.wait() or not parts:
                raise RuntimeError('tar.zst 打包失败')
    return dict(meta, release_tag='gki-env-' + meta['id'], archive=archive,
                sha256=total.hexdigest(), parts=parts)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('android')
    parser.add_argument('kernel')
    parser.add_argument('patch')
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    check_target(args.android, args.kernel, args.patch)
    out = args.output.resolve()
    out.mkdir(parents=True)
    root = out.parent / 'workspace'
    branch = f'common-{args.android}-{args.kernel}-{args.patch}'
    locked, common, sha = sync(root, branch)
    meta, files = prepare(root, args.android, args.kernel, args.patch, locked, common)
    print(f'{branch} → {meta["id"]} ({meta["build_system"]})', flush=True)
    # Save the pack plan outside the workspace; the publish step can skip existing IDs.
    plan = dict(meta=meta, common=sha, files=sorted(map(str, files)))
    (out / 'plan.json').write_text(json.dumps(plan))


if __name__ == '__main__':
    main()
