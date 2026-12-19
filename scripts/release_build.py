"""从隔离容器接收安装包，检查实际格式，按冻结提交构建双架构 OCI。"""

import hashlib
import json
import re
import subprocess
import tarfile
import zipfile
from pathlib import Path, PurePosixPath


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def check_binary(data, platform):
    system, arch = platform.split('/')
    if system == 'windows':
        offset = int.from_bytes(data[60:64], 'little')
        machine = {'amd64': b'd\x86', 'arm64': b'd\xaa'}[arch]
        valid = data[:2] == b'MZ' and data[offset : offset + 6] == b'PE\0\0' + machine
    elif system == 'darwin':
        valid = data[:8] == b'\xcf\xfa\xed\xfe' + (b'\x07' if arch == 'amd64' else b'\x0c') + b'\0\0\x01'
    else:
        valid = data[:6] == b'\x7fELF\x02\x01' and data[18:20] == (b'>\0' if arch == 'amd64' else b'\xb7\0')
    require(valid, '启动器格式与平台不匹配 ' + platform)


def check_archive(path, platform, sha, version):
    windows = platform.startswith('windows/')
    launcher = 'newslens.exe' if windows else 'newslens'
    required = {
        launcher,
        'web/dist/index.html',
        'LICENSE-web',
        'LICENSE-go',
        'INSTALL.md',
        'backend.env.example',
    }
    seen = set()
    total = 0
    with zipfile.ZipFile(path) if windows else tarfile.open(path, 'r|gz') as archive:
        for item in archive.infolist() if windows else archive:
            if windows:
                name, size = item.filename, item.file_size
                require(item.external_attr >> 16 & 0o170000 == 0o100000, 'ZIP 非普通文件')
            else:
                name, size = item.name, item.size
                require(
                    item.isfile() and item.mode == (0o755 if name == launcher else 0o644),
                    'TAR 权限或类型无效',
                )
            total += size
            require(
                total <= 128 * 1024**2
                and len(seen) < 4096
                and name not in seen
                and '\\' not in name
                and ':' not in name
                and '..' not in PurePosixPath(name).parts
                and str(PurePosixPath(name)) == name
                and (name in required or name.startswith('web/dist/')),
                '安装包路径、大小或文件集合异常',
            )
            seen.add(name)
            with archive.open(item) if windows else archive.extractfile(item) as stream:
                data = stream.read()
            require(len(data) == size, '安装包内容不完整')
            if name in required:
                require(size, '安装包必要文件为空')
            if name == launcher:
                check_binary(data, platform)
                require(sha.encode() in data and version.encode() in data, '启动器缺少冻结版本')
    require(required <= seen, '安装包缺少必要文件')


def check_packages(folder, context, candidate):
    version, sha = context['version'], context['source_sha']
    info = json.loads((folder / 'build.json').read_bytes())
    require(
        info['source_sha'] == sha
        and info['version'] == version
        and info['native_launcher'] in ('linux/amd64', 'linux/arm64'),
        '构建元数据不一致',
    )
    packages = []
    for platform in candidate.PLATFORMS:
        name = candidate.archive_name(version, platform)
        path = folder / name
        check_archive(path, platform, sha, version)
        packages.append({'name': name, 'sha256': sha256(path.read_bytes())})
    require(
        sorted(info['packages'], key=lambda p: p['name']) == sorted(packages, key=lambda p: p['name']),
        '候选安装包清单不一致',
    )
    sums = (folder / 'SHA256SUMS').read_text().splitlines()
    require(sorted(sums) == sorted(f'{p["sha256"]}  {p["name"]}' for p in packages), '校验和清单不一致')
    return packages, info['native_launcher']


def image_context(source, control, context, dest):
    dest.mkdir()
    files = ['app', 'alembic', 'alembic.ini', 'skills', 'pyproject.toml', 'uv.lock']
    command = ['git', '-C', str(source), 'archive', context['source_sha'] + ':backend', *files]
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        with tarfile.open(fileobj=process.stdout, mode='r|') as archive:
            for member in archive:
                if member.isdir():
                    continue
                path = PurePosixPath(member.name)
                require(
                    member.isfile()
                    and not path.is_absolute()
                    and '..' not in path.parts
                    and path.parts[0] in files
                    and not path.name.startswith('.env'),
                    '运行时上下文非法',
                )
                file = dest / path
                file.parent.mkdir(exist_ok=True, parents=True)
                with file.open('xb') as output:
                    output.write(archive.extractfile(member).read())
        require(process.wait() == 0, '无法导出冻结的后端文件')
    for name in ('pyproject.toml', 'uv.lock'):
        require(
            (dest / name).read_bytes() == (control / 'backend' / name).read_bytes(),
            '后端锁文件与可信提交不一致',
        )
    (dest / 'Dockerfile').write_bytes((control / 'deploy/Dockerfile.release').read_bytes())


def inspect_oci(layout, raw, context, repository):
    def blob(descriptor):
        digest = descriptor['digest']
        require(re.fullmatch('sha256:[a-f0-9]{64}', digest), '无效的 OCI 摘要')
        data = (layout / 'blobs/sha256' / digest[7:]).read_bytes()
        require(len(data) == descriptor['size'] and sha256(data) == digest[7:], 'OCI 数据与描述不一致')
        return json.loads(data)

    version = context['version']
    manifests = json.loads(raw)['manifests']
    require(len(manifests) == 2, '需要两个 OCI 子清单')
    platforms = {}
    tags = {}
    for descriptor in manifests:
        arch = descriptor['platform']['architecture']
        key = 'linux/' + arch
        require(
            descriptor['platform']['os'] == 'linux' and arch in ('amd64', 'arm64') and key not in platforms,
            '镜像架构缺失或重复',
        )
        manifest = blob(descriptor)
        cfg = blob(manifest['config'])
        labels = cfg['config']['Labels']
        require(
            cfg['os'] == 'linux'
            and cfg['architecture'] == arch
            and cfg['config']['User'] == '10001:10001'
            and labels['org.opencontainers.image.revision'] == context['source_sha']
            and labels['org.opencontainers.image.version'] == version,
            '镜像版本或运行身份不匹配',
        )
        platforms[key] = descriptor['digest']
        tags[key] = version + '-' + arch
    return {
        'ref': repository + ':' + version,
        'digest': 'sha256:' + sha256(raw),
        'platforms': platforms,
        'architecture_tags': tags,
    }


def build_image(candidate, *args):
    try:
        candidate.run('docker', 'buildx', 'build', '--progress=plain', *args, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError as error:
        # 只提取固定格式的步骤编号、架构和已知错误类别，避免透传候选进程的输出。
        log = error.stderr or ''
        steps = dict(re.findall(r'^#(\d+) \[(linux/(?:arm64|amd64) [\w-]+ +\d+/\d+)\]', log, re.MULTILINE))
        failed = re.search(r'^#(\d+) ERROR:', log, re.MULTILINE)
        step = steps.get(failed[1], 'BuildKit') if failed else 'BuildKit'
        categories = {
            'error while loading shared libraries': '缺少动态链接库',
            'exec format error': '缺少目标架构执行支持',
            'no space left on device': '磁盘空间不足',
            'Failed to download': '依赖下载失败',
            'Permission denied': '文件权限不足',
            'ModuleNotFoundError': '缺少 Python 模块',
        }
        reason = next((label for pattern, label in categories.items() if pattern in log), '构建命令失败')
        raise RuntimeError(f'双架构镜像构建失败，{step}，{reason}，退出码 {error.returncode}') from None


def build(context, folder, candidate, registry):
    control = Path.cwd()
    source = control / 'source'
    version = context['version']
    candidate.build_packages(source, control, context['source_sha'], context['control_sha'], version, folder)
    packages, native = check_packages(folder, context, candidate)
    runtime, layout = folder / 'runtime', folder / 'oci'
    image_context(source, control, context, runtime)
    print('六个平台包已校验，开始构建 Linux 双架构镜像', flush=True)
    build_image(
        candidate,
        '--builder',
        candidate.ensure_builder(),
        '--platform',
        'linux/amd64,linux/arm64',
        '--provenance=false',
        '--sbom=false',
        '--build-arg',
        'VERSION=' + version,
        '--build-arg',
        'REVISION=' + context['source_sha'],
        '--output',
        f'type=oci,tar=false,dest={layout}',
        str(runtime),
    )
    ref = 'oci:' + str(layout)
    raw = registry.run(['skopeo', 'inspect', '--raw', ref], '检查 OCI 索引').stdout
    image = inspect_oci(layout, raw, context, registry.GITEA_IMAGE)
    return {
        'packages': packages,
        'image': image,
        'verification': {
            'native_launcher': native,
            'cross_compiled': list(candidate.PLATFORMS),
            'checks': [
                'ruff',
                'pytest -m not integration',
                'alembic offline',
                'web lint',
                'vitest',
                'vue-tsc',
                'vite',
                'archive format and SHA256',
                'linux image imports and skills',
            ],
        },
    }
