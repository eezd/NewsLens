"""在离线候选容器中检查项目、交叉编译启动器并生成安装包。"""

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path

CONTROL = Path(__file__).resolve().parent
PLATFORMS = [(system, arch) for system in ('linux', 'darwin', 'windows') for arch in ('amd64', 'arm64')]


def run(*args, cwd=None, **kwargs):
    return subprocess.run(args, cwd=cwd, check=True, **kwargs)


def check_project(root):
    backend = root / 'backend'
    web = root / 'web'
    for name in ('pyproject.toml', 'uv.lock'):
        if (backend / name).read_bytes() != (Path('/deps/backend') / name).read_bytes():
            raise ValueError('候选后端依赖与离线工具镜像不一致')
    tools = Path('/deps/backend/.venv/bin')
    run(tools / 'ruff', 'check', '.', cwd=backend)
    run(tools / 'ruff', 'format', '--check', '.', cwd=backend)
    run(tools / 'python', '-m', 'pytest', '-q', '-m', 'not integration', cwd=backend)
    sql = run(
        tools / 'alembic', 'upgrade', 'head', '--sql', cwd=backend, stdout=subprocess.PIPE, text=True
    ).stdout
    if (
        set(re.findall(r'CREATE TABLE (\w+)', sql))
        != {
            'app_settings',
            'alembic_version',
            'news_articles',
            'news_analyses',
            'daily_reports',
            'source_states',
            'jobs',
        }
        or re.search(r'FOREIGN KEY|DROP (TABLE|SCHEMA)|TRUNCATE', sql, re.IGNORECASE)
        or not all(source in sql for source in ('wallstreetcn', 'cls', 'jin10'))
    ):
        raise ValueError('离线迁移 SQL 不符合项目约束')
    shutil.copyfile(web / '.env.example', web / '.env')
    # pnpm 按 registry 隔离元数据缓存，离线校验必须和预装阶段一致。
    run(
        'pnpm', 'install', '--offline', '--frozen-lockfile', '--registry=https://registry.npmjs.org/', cwd=web
    )
    run('pnpm', 'lint:check', cwd=web)
    run('pnpm', 'test', '--run', cwd=web)
    run('pnpm', 'build', cwd=web)
    if not (web / 'dist/index.html').is_file():
        raise ValueError('前端缺少入口')


def package(root, output, sha, version):
    if not re.fullmatch('[0-9a-f]{40}', sha) or not re.fullmatch(r'[0-9]{8}-' + sha[:8], version):
        raise ValueError('候选版本不匹配')
    output.mkdir()
    packages = []
    native = {'x86_64': 'amd64', 'aarch64': 'arm64'}.get(platform.machine())
    if platform.system() != 'Linux' or not native:
        raise ValueError('候选构建需要 Linux amd64 或 arm64')
    with tempfile.TemporaryDirectory() as folder:
        stage = Path(folder)
        shutil.copytree(root / 'web/dist', stage / 'web/dist')
        shutil.copyfile(root / 'web/LICENSE', stage / 'LICENSE-web')
        goroot = run('go', 'env', 'GOROOT', text=True, stdout=subprocess.PIPE).stdout.strip()
        shutil.copyfile(Path(goroot) / 'LICENSE', stage / 'LICENSE-go')
        shutil.copyfile(root / 'backend/.env.example', stage / 'backend.env.example')
        shutil.copyfile(CONTROL / 'INSTALL.md', stage / 'INSTALL.md')
        for system, arch in PLATFORMS:
            windows = system == 'windows'
            binary = stage / ('newslens.exe' if windows else 'newslens')
            target = f'{system}/{arch}'
            name = f'NewsLens_{version}_{system}_{arch}' + ('.zip' if windows else '.tar.gz')
            env = dict(
                os.environ, GOOS=system, GOARCH=arch, CGO_ENABLED='0', GO111MODULE='off', GOPROXY='off'
            )
            run(
                'go',
                'build',
                '-trimpath',
                '-buildvcs=false',
                '-ldflags',
                f'-s -w -X main.version={version} -X main.revision={sha}',
                '-o',
                binary,
                CONTROL / 'launcher.go',
                env=env,
            )
            if target == 'linux/' + native:
                info = run(binary, 'version', text=True, stdout=subprocess.PIPE).stdout.strip()
                if info != f'NewsLens {version} {sha} {target}':
                    raise ValueError('原生启动器版本校验失败')
            archive = output / name
            files = sorted(p for p in stage.rglob('*') if p.is_file())
            if windows:
                with zipfile.ZipFile(archive, 'x', zipfile.ZIP_DEFLATED) as z:
                    for p in files:
                        z.write(p, p.relative_to(stage))
            else:
                with tarfile.open(archive, 'x:gz') as tar:
                    for p in files:
                        entry = tar.gettarinfo(str(p), str(p.relative_to(stage)))
                        entry.mode = 0o755 if p == binary else 0o644
                        with p.open('rb') as f:
                            tar.addfile(entry, f)
            binary.unlink()
            packages.append({'name': name, 'sha256': hashlib.sha256(archive.read_bytes()).hexdigest()})
    (output / 'SHA256SUMS').write_text(''.join(f'{item["sha256"]}  {item["name"]}\n' for item in packages))
    (output / 'build.json').write_text(
        json.dumps(
            {
                'version': version,
                'source_sha': sha,
                'packages': packages,
                'native_launcher': 'linux/' + native,
            }
        )
        + '\n'
    )


if __name__ == '__main__':
    root = Path('/work')
    check_project(root)
    package(root, root / 'downloads', os.environ['NEWSLENS_BUILD_SHA'], os.environ['NEWSLENS_BUILD_VERSION'])
