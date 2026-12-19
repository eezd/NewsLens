"""Actions 专用原件同步；认证目录须为 RUNNER_TEMP/newslens-sync-{run_id}-{attempt}。"""

import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

GITEA_API = 'https://git.134333.xyz/api/v1'
GITEA_OWNER = 'eezd'
GITEA_REPO = 'NewsLens'
GITEA_GIT = 'https://git.134333.xyz/eezd/NewsLens.git'
GITEA_IMAGE = 'git.134333.xyz/eezd/newslens'
GITHUB_OWNER = 'eezd'
GITHUB_REPO = 'NewsLens'
GITHUB_GIT = 'https://github.com/eezd/NewsLens.git'
GITHUB_PRIVATE = 'false'
BRANCHES_JSON = '["main", "dev"]'
BRANCHES = None  # 在 main 中解析已确认的分支范围
USE_LFS = 'false'
GITEA_DOWNLOAD_HOSTS = ()  # 如有对象存储，填入已核实的 HTTPS authority；不发送令牌
GITHUB_DOWNLOAD_HOSTS = ('release-assets.githubusercontent.com', 'objects.githubusercontent.com')

VERSION = re.compile(r'[0-9]{8}-[0-9a-f]{8}')
SHA = re.compile(r'[0-9a-f]{40}')
HASH = re.compile(r'[0-9a-f]{64}')
PLATFORMS = ('linux/amd64', 'linux/arm64')
BUILD = 'build.json'
COMPLETE = 'release-complete.json'
SUMS = 'SHA256SUMS'


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def github_release_body(body, tag, snapshot=None):
    source = GITEA_GIT.removesuffix('.git')
    target = GITHUB_GIT.removesuffix('.git')
    # 只匹配独立的本站仓库 URL，不改写第三方 URL 参数中的嵌套地址。
    link = re.compile(
        r'''(?<![\w./?&=%+#-])''' + re.escape(source) +
        r'''(?=$|[/#?\s<>"'`)\]，。；：]|[.,;:!](?=\s|$))'''
        r'''(?:/src/(branch|tag|commit)/([^/?#\s<>"'`)\]]+)(/[^?#\s<>"'`)\]，。；]*)?)?'''
    )

    def replace(match):
        kind, ref, path = match.groups()
        if not kind:
            return target
        path = path or ''
        # Gitea 的 src 路由同时表示文件和目录，用冻结的 Git 快照区分。
        route = 'tree'
        if path.strip('/'):
            require(snapshot is not None, '转换源码链接需要冻结的 Git 快照')
            route = snapshot.source_route(kind, ref, path)
        return f'{target}/{route}/{ref}{path}'

    body = link.sub(replace, body)
    if len(body) <= 125_000:
        return body
    body = body.replace('\r\n', '\n')
    url = f'{target}/commits/{encode(tag)}'
    suffix = ("\n\n> These release notes exceed GitHub's 125,000-character limit. "
              f'Browse the [commit history on GitHub]({url}).\n')
    limit = 124_000 - len(suffix)
    boundary = body.rfind('\n', 0, limit)
    return body[:boundary if boundary >= 0 else limit].rstrip() + suffix


def load_token(variable):
    token = os.environ.get(variable, '').strip()
    require(token, f'缺少非空 {variable} Actions Secret')
    return token


def ci_auth_directory():
    require(os.environ.get('CONTROL_REF') == 'refs/heads/main', '控制代码必须来自 refs/heads/main')
    run_id = os.environ.get('CI_RUN_ID', '')
    attempt = os.environ.get('CI_RUN_ATTEMPT', '1')
    require(re.fullmatch(r'[1-9][0-9]*', run_id) and re.fullmatch(r'[1-9][0-9]*', attempt),
            'CI run ID 和 attempt 必须为正整数')
    runner_temp = os.environ.get('RUNNER_TEMP', '')
    value = os.environ.get('CI_AUTH_DIR', '')
    require(runner_temp and value, '缺少 RUNNER_TEMP 或 CI_AUTH_DIR')
    parent = Path(runner_temp).resolve()
    path = Path(value)
    # 只接受 run/attempt 专属的直接子目录；不复用既有目录或跟随符号链接。
    require(path.is_absolute() and path.resolve() == parent / f'newslens-sync-{run_id}-{attempt}'
            and path.parent.resolve() == parent and not os.path.lexists(path), 'CI_AUTH_DIR 不属于本次 run/attempt')
    require(parent.is_dir(), 'RUNNER_TEMP 必须为现有目录')
    return path


def encode(value):
    return urllib.parse.quote(value, safe='')


def authority(url):
    parsed = urllib.parse.urlsplit(url)
    require(parsed.scheme == 'https' and parsed.hostname and parsed.username is None
            and parsed.password is None, 'API 或下载地址必须是无凭据的 HTTPS 地址')
    return parsed.netloc


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class API:
    def __init__(self, root, authorization, download_hosts=()):
        self.root = root
        self.host = authority(root)
        self.auth = authorization
        self.download_hosts = download_hosts
        self.opener = urllib.request.build_opener(NoRedirect)

    def open(self, url, phase, *, method='GET', data=None, headers=None, download=False):
        headers = {'Authorization': self.auth, 'User-Agent': 'git-init-manual-sync',
                   'Accept': 'application/json', **(headers or {})}
        require(authority(url) == self.host or (method == 'POST' and
                self.host == 'api.github.com' and authority(url) == 'uploads.github.com'),
                phase + '：拒绝向非预期站点发送凭据')
        for _ in range(4):
            request = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                return self.opener.open(request, timeout=60)
            except urllib.error.HTTPError as err:
                code, location = err.code, err.headers.get('Location')
                err.close()
                if download and code in (301, 302, 303, 307, 308) and location:
                    url = urllib.parse.urljoin(url, location)
                    require(authority(url) in (self.host, *self.download_hosts),
                            phase + '：拒绝未批准的下载跳转')
                    headers.pop('Authorization', None)
                    continue
                raise RuntimeError(f'{phase}失败：HTTP {code}；未自动重试') from None
            except (OSError, urllib.error.URLError):
                raise RuntimeError(f'{phase}失败：网络或超时错误；未自动重试') from None
        raise RuntimeError(phase + '：下载跳转过多')

    def json(self, path, phase, *, method='GET', payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        headers = {'Content-Type': 'application/json'} if data is not None else None
        with self.open(self.root + path, phase, method=method, data=data, headers=headers) as response:
            return json.load(response)

    def pages(self, path, phase, *, size_key):
        items = []
        ids = set()
        expected = None
        page = 1
        while True:
            url = f'{self.root}{path}?{size_key}=50&page={page}'
            with self.open(url, phase) as response:
                batch = json.load(response)
                link = response.headers.get('Link', '')
                total = response.headers.get('X-Total-Count')
            if total is not None:
                require(total.isdecimal() and (expected is None or expected == int(total)),
                        phase + '：分页总数变化')
                expected = int(total)
            require(isinstance(batch, list), phase + '：分页结果不是列表')
            if not batch:
                require('rel="next"' not in link and (expected is None or len(items) == expected),
                        phase + '：分页结果不完整')
                return items
            for item in batch:
                entry_id = item['id']
                require(type(entry_id) is int and entry_id > 0 and entry_id not in ids,
                        phase + '：分页 ID 无效或重复')
                ids.add(entry_id)
                items.append(item)
            if expected is not None:
                require(len(items) <= expected and (len(items) < expected or 'rel="next"' not in link),
                        phase + '：分页结果与总数冲突')
                if len(items) == expected:
                    return items
            page += 1

    def gitea_asset(self, asset, path):
        url = urllib.parse.urljoin(self.root + '/', asset['browser_download_url'])
        return self.download(url, path, '下载 Gitea 附件')

    def github_asset(self, asset, path):
        return self.download(f'{self.root}/releases/assets/{asset["id"]}', path, '下载 GitHub 附件')

    def download(self, url, path, phase):
        digest = hashlib.sha256()
        with self.open(url, phase, headers={'Accept': 'application/octet-stream'}, download=True) as response:
            if path is None:
                for block in iter(lambda: response.read(1024 * 1024), b''):
                    digest.update(block)
            else:
                with path.open('wb') as output:
                    for block in iter(lambda: response.read(1024 * 1024), b''):
                        digest.update(block)
                        output.write(block)
        return digest.hexdigest()

    def upload(self, release, name, path):
        url = release['upload_url'].removesuffix('{?name,label}')
        route = f'https://uploads.github.com{urllib.parse.urlsplit(self.root).path}/releases/{release["id"]}/assets'
        require(url.lower() == route.lower(), 'GitHub 附件上传地址不属于目标 Release')
        headers = {'Content-Type': 'application/octet-stream', 'Content-Length': str(path.stat().st_size)}
        with path.open('rb') as content, self.open(url + '?name=' + encode(name), '上传 GitHub 附件',
                                                    method='POST', data=content, headers=headers) as response:
            asset = json.load(response)
        require(asset.get('name') == name and asset.get('state') == 'uploaded' and
                type(asset.get('id')) is int and asset['id'] > 0, 'GitHub 附件上传响应不完整')
        return asset


def index(items, key, phase):
    result = {}
    for item in items:
        value = item[key]
        require(isinstance(value, str) and value and value not in result, phase + '：名称无效或重复')
        result[value] = item
    return result


class Runtime:
    def __init__(self, directory):
        self.directory = directory
        self.config = directory / 'gitconfig'
        self.authfile = directory / 'registry.json'

    def run(self, args, phase, *, cwd=None, allowed=(0,), input=None, anonymous_home=None):
        # 不继承宿主 HOME、Git 配置、credential helper、askpass 或 API Secret。
        environment = {
            'PATH': os.environ.get('PATH', os.defpath), 'HOME': str(self.directory),
            'XDG_CONFIG_HOME': str(self.directory), 'LC_ALL': 'C', 'GIT_TERMINAL_PROMPT': '0',
            'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_SYSTEM': '/dev/null',
            'GIT_CONFIG_GLOBAL': str(self.config), 'REGISTRY_AUTH_FILE': str(self.authfile),
        }
        if anonymous_home is not None:
            environment.update(HOME=str(anonymous_home), XDG_CONFIG_HOME=str(anonymous_home),
                               DOCKER_CONFIG=str(anonymous_home), GIT_CONFIG_GLOBAL='/dev/null',
                               REGISTRY_AUTH_FILE=str(Path(anonymous_home) / 'registry.json'))
        result = subprocess.run(args, cwd=cwd or self.directory, input=input, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=environment)
        require(result.returncode in allowed, f'{phase}失败（退出码 {result.returncode}）')
        return result

    def configure_git(self, source_login, target_login, gitea_token, github_token):
        config = ['[credential]', '\thelper =', '\tuseHttpPath = true',
                  '[core]', '\thooksPath = /dev/null', '[init]', '\ttemplateDir =']
        credentials = [('source', GITEA_GIT, source_login, gitea_token)]
        if target_login is not None or github_token is not None:
            require(target_login and github_token, 'GitHub Git 凭据不完整')
            credentials.append(('destination', GITHUB_GIT, target_login, github_token))
        for name, url, login, token in credentials:
            path = self.directory / (name + '.credentials')
            parsed = urllib.parse.urlsplit(url)
            credential = f'https://{encode(login)}:{encode(token)}@{parsed.netloc}{parsed.path}\n'
            self.write_private(path, credential)
            # Git 配置的双引号值接受此处 JSON 使用的转义形式。
            helper = 'store --file=' + shlex.quote(str(path))
            config.extend([f'[credential "{url}"]', '\thelper = ' + json.dumps(helper)])
        self.write_private(self.config, '\n'.join(config) + '\n')

    @staticmethod
    def write_private(path, content):
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as output:
            output.write(content)

    def login_registry(self, registry, login, token):
        self.run(['skopeo', 'login', '--authfile', str(self.authfile), '--username', login,
                  '--password-stdin', registry], '登录 Registry', input=(token + '\n').encode())
        os.chmod(self.authfile, 0o600)


# main 只在 CI 校验后绑定本次运行的隔离环境；测试可替换此传输边界。
run = None


class Snapshot:
    def __init__(self, directory):
        self.directory = directory
        self.git('init', '--bare', str(directory), phase='创建临时仓库')
        self.git('remote', 'add', 'source', GITEA_GIT)
        self.git('remote', 'add', 'destination', GITHUB_GIT)
        self.git('fetch', '--no-tags', 'source', 'refs/heads/*:refs/heads/*', 'refs/tags/*:refs/tags/*',
                 phase='读取 Gitea 引用')
        self.refs = self.parse(self.git('for-each-ref', '--format=%(objectname)%09%(refname)',
                                       'refs/heads', 'refs/tags').stdout)
        self.heads = {r: sha for r, sha in self.refs.items() if r.startswith('refs/heads/') and
                      (BRANCHES == ['*'] or r.removeprefix('refs/heads/') in BRANCHES)}
        require('refs/heads/main' in self.heads, '同步范围或 Gitea 快照缺少 main')
        if BRANCHES != ['*']:
            missing = sorted(name for name in BRANCHES if 'refs/heads/' + name not in self.heads)
            require(not missing, f'Gitea 快照缺少指定分支：{missing!r}')

    def git(self, *args, phase='读取 Git 快照', allowed=(0,)):
        # 不执行宿主全局钩子；所有 GitHub 写入均在显式同步阶段执行。
        cwd = self.directory if self.directory.exists() else self.directory.parent
        return run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'push.followTags=false',
                    '-c', 'push.pushOption=', *args], phase, cwd=cwd, allowed=allowed)

    @staticmethod
    def parse(output):
        refs = {}
        for line in output.decode().splitlines():
            sha, ref = line.split('\t', 1)
            require(SHA.fullmatch(sha) and ref.startswith(('refs/heads/', 'refs/tags/')) and
                    ref not in refs, 'Git 返回无效或重复的引用')
            refs[ref] = sha
        return refs

    def source_route(self, kind, ref, path):
        if kind == 'commit':
            require(re.fullmatch(r'[0-9a-f]{7,40}', ref), '发布说明中的提交引用无效')
            sha = self.commit(ref)
        else:
            prefix = 'refs/heads/' if kind == 'branch' else 'refs/tags/'
            sha = self.refs.get(prefix + urllib.parse.unquote(ref))
        require(sha, '无法从同步快照解析发布说明中的源码链接')
        name = urllib.parse.unquote(path.strip('/'))
        require('\0' not in name, '发布说明中的源码路径无效')
        obj = self.git('cat-file', '-t', f'{sha}:{name}', phase='核实发布说明中的源码路径')
        route = {b'blob': 'blob', b'tree': 'tree'}.get(obj.stdout.strip())
        require(route, '发布说明中的源码路径并非文件或目录')
        return route

    def target(self):
        return self.parse(self.git('ls-remote', '--refs', '--heads', '--tags', 'destination',
                                   phase='读取 GitHub 引用').stdout)

    def commit(self, ref):
        result = self.git('rev-parse', '--verify', '--quiet', ref + '^{commit}', allowed=(0, 1))
        return result.stdout.decode().strip() if result.returncode == 0 else None

    def ancestor(self, older, newer):
        result = self.git('cat-file', '-t', older, allowed=(0, 128))
        if result.stdout != b'commit\n':
            return False
        return self.git('merge-base', '--is-ancestor', older, newer, allowed=(0, 1)).returncode == 0

    def in_scope(self, ref):
        # 通配符只选择分支，不能授权孤立 TAG 带出的历史。
        commit = self.commit(ref)
        return commit is not None and any(self.ancestor(commit, tip) for tip in self.heads.values())

    def changes(self, refs, target):
        changes = []
        for ref, sha in sorted(refs.items()):
            old = target.get(ref)
            if old == sha:
                continue
            require(old is None or (ref.startswith('refs/heads/') and self.ancestor(old, sha)),
                    f'GitHub 分支分叉或 TAG 冲突：{ref}')
            changes.append(f'{ref}:{ref}')
        return changes

    def lfs(self, refs):
        require(shutil.which('git-lfs'), '缺少命令：git-lfs')
        self.git('lfs', 'fetch', '--all', 'source', *refs, phase='下载 Gitea LFS 对象')
        self.git('lfs', 'push', '--all', 'destination', *refs, phase='补齐 GitHub LFS 对象')


def read_manifest(ref, authfile, *, allow_missing=False, anonymous_home=None):
    # Skopeo 1.18 在目标清单缺失时也可能返回 2，仍须按 Registry 错误分类。
    options = {'anonymous_home': anonymous_home} if anonymous_home is not None else {}
    result = run(['skopeo', 'inspect', '--raw', '--authfile', authfile, 'docker://' + ref],
                 '读取 OCI 清单', allowed=(0, 1, 2), **options)
    if result.returncode != 0:
        # 首次复制时版本清单或整个包尚不存在；认证、限流等错误不视为缺失。
        if allow_missing and any(code in result.stderr.lower() for code in (b'manifest unknown', b'name unknown')):
            return None
        raise RuntimeError('读取 OCI 清单失败；请核对镜像、权限和 Registry 状态')
    return result.stdout


def verify_image(ref, image, authfile, *, allow_missing=False, version_tags=False, anonymous_home=None):
    raw = read_manifest(ref, authfile, allow_missing=allow_missing, anonymous_home=anonymous_home)
    if raw is None:
        return False
    digest = 'sha256:' + hashlib.sha256(raw).hexdigest()
    require(digest == image['digest'], 'OCI 顶层摘要冲突')
    manifests = json.loads(raw)['manifests']
    for platform, expected in image['platforms'].items():
        system, arch = platform.split('/')
        matches = [m['digest'] for m in manifests if m.get('platform', {}).get('os') == system
                   and m.get('platform', {}).get('architecture') == arch]
        require(matches == [expected], 'OCI 架构摘要冲突：' + platform)
        repository = ref.rsplit('@', 1)[0] if '@' in ref else ref.rsplit(':', 1)[0]
        child = read_manifest(repository + '@' + expected, authfile, anonymous_home=anonymous_home)
        require('sha256:' + hashlib.sha256(child).hexdigest() == expected, 'OCI 子清单摘要冲突：' + platform)
    if version_tags:
        version = image['ref'].rsplit(':', 1)[1]
        tags = {platform: version + '-' + platform.split('/')[1] for platform in PLATFORMS}
        require(image.get('architecture_tags') == tags, 'OCI 可读架构标签不符合发布契约')
        repository = ref.rsplit(':', 1)[0]
        for platform, tag in tags.items():
            child = read_manifest(repository + ':' + tag, authfile, anonymous_home=anonymous_home)
            require('sha256:' + hashlib.sha256(child).hexdigest() == image['platforms'][platform],
                    'OCI 可读架构标签摘要冲突：' + platform)
    return True


def verify_public_image(ref, image, *, version_tags=False, phase='镜像公开分发验收'):
    try:
        with tempfile.TemporaryDirectory(prefix='gitea-sync-anonymous-') as directory:
            authfile = Path(directory) / 'registry.json'
            Runtime.write_private(authfile, '{"auths": {}}\n')
            verify_image(ref, image, str(authfile), version_tags=version_tags, anonymous_home=directory)
    except Exception as error:
        message = (f'{phase}失败（匿名）：{ref}；公开分发待验收，不能报告完成；'
                   '请核对匿名访问、清单摘要及 Registry 状态')
        if ref.startswith('ghcr.io/'):
            message += (f'；目标包 ghcr.io/{GITHUB_OWNER.lower()}/{GITHUB_REPO.lower()}，'
                        f'包入口：https://github.com/{GITHUB_OWNER}?tab=packages；'
                        '若该包仍为 private，请经授权选择该包 → Package settings → Danger Zone → '
                        'Change visibility → Public，再重跑同步以复用已上传原件、只补缺项；'
                        '不会自动更改可见性、重建或覆盖版本')
        raise RuntimeError(message) from error


def package_names(tag):
    return {f'{GITEA_REPO}_{tag}_{system}_{arch}.{extension}'
            for system, extension in (('linux', 'tar.gz'), ('darwin', 'tar.gz'), ('windows', 'zip'))
            for arch in ('amd64', 'arm64')}


def is_formal(release):
    return release['draft'] is False and release['prerelease'] is False


def read_proof(tag, assets, directory, source, snapshot):
    directory.mkdir()
    build_hash = source.gitea_asset(assets[BUILD], directory / BUILD)
    source.gitea_asset(assets[COMPLETE], directory / COMPLETE)
    build = json.loads((directory / BUILD).read_bytes())
    completion = json.loads((directory / COMPLETE).read_bytes())
    sha = build['source_sha']
    require(SHA.fullmatch(sha) and tag.endswith('-' + sha[:8]) and snapshot.commit('refs/tags/' + tag) == sha and
            build['version'] == completion['version'] == tag and completion['source_sha'] == sha and
            completion['build_sha256'] == build_hash, '验收记录、TAG、SHA 或 build.json 哈希不一致')
    require(isinstance(build['source_branch'], str) and build['source_branch'], '缺少发布来源分支')
    return build, build_hash


class Version:
    def __init__(self, tag, release, directory, source, target, snapshot, target_release, authfile):
        self.tag = tag
        self.path = directory / tag
        self.target = target_release
        self.target_path = None
        self.title = release['name']
        self.body = release['body']
        require(isinstance(self.title, str) and isinstance(self.body, str), 'Gitea Release 标题或正文无效')
        self.target_body = github_release_body(self.body, tag, snapshot)
        assets = index(release['assets'], 'name', 'Gitea 附件')
        require({BUILD, COMPLETE, SUMS} <= assets.keys(), '正式版本缺少发布元数据或验收证明')
        build, build_hash = read_proof(tag, assets, self.path, source, snapshot)
        self.sha = build['source_sha']
        self.source_branch = build['source_branch']
        require(type(build.get('schema')) is int and build['schema'] in (4, 5), '缺少或不支持的 build.json schema')
        hashes = index(build['packages'], 'name', 'build.json 包清单')
        require(hashes.keys() == package_names(tag) and hashes.keys() <= assets.keys(), '六平台附件清单不匹配')
        self.hashes = {name: package['sha256'] for name, package in hashes.items()}
        require(all(HASH.fullmatch(value) for value in self.hashes.values()), '附件 SHA256 格式无效')
        self.hashes[SUMS] = source.gitea_asset(assets[SUMS], self.path / SUMS)
        sums = {}
        for line in (self.path / SUMS).read_text().splitlines():
            match = re.fullmatch(r'([0-9a-f]{64}) [ *](.+)', line)
            require(match and match[2] not in sums, 'SHA256SUMS 格式无效或条目重复')
            sums[match[2]] = match[1]
        require(sums == {name: self.hashes[name] for name in hashes}, 'SHA256SUMS 与 build.json 不一致')
        self.hashes[BUILD] = build_hash
        self.image = build['image']
        require(self.image['ref'] == GITEA_IMAGE + ':' + tag and
                self.image['platforms'].keys() == set(PLATFORMS) and all(
                    digest.startswith('sha256:') and HASH.fullmatch(digest[7:])
                    for digest in [self.image['digest'], *self.image['platforms'].values()]),
                'OCI 仓库、架构或摘要不符合固定发布契约')
        self.authfile = authfile
        self.source_image = GITEA_IMAGE + '@' + self.image['digest']
        self.target_image = github_image() + ':' + tag
        self.version_tags = build['schema'] == 5 or 'architecture_tags' in self.image
        verify_image(self.image['ref'], self.image, self.authfile, version_tags=self.version_tags)
        verify_public_image(self.image['ref'], self.image, version_tags=self.version_tags, phase='Gitea 来源版本公开分发验收')
        self.image_exists = verify_image(self.target_image, self.image, self.authfile, allow_missing=True)
        self.asset_ids = {}
        if self.target is not None:
            self.check_release(self.target)
            self.target_path = '/releases/' + str(self.target['id'])
            self.asset_ids = self.read_assets(target, verify_bytes=True)
        for name in sorted(hashes):
            file = self.path / name if name not in self.asset_ids else None
            require(source.gitea_asset(assets[name], file) == self.hashes[name], 'Gitea 附件 SHA256 不匹配：' + name)

    def check_release(self, release):
        require(release.get('tag_name') == self.tag and release.get('name') == self.title and
                isinstance(release.get('body'), str) and
                release['body'].replace('\r\n', '\n') == self.target_body.replace('\r\n', '\n') and
                release.get('prerelease') is False and
                type(release.get('draft')) is bool, 'GitHub 同名 Release 身份、标题或正文冲突')

    def read_assets(self, target, *, verify_bytes):
        assets = index(target.pages(self.target_path + '/assets', '读取 GitHub 附件', size_key='per_page'),
                       'name', 'GitHub 附件')
        require(assets.keys() <= self.hashes.keys(), 'GitHub Release 存在非预期附件')
        for name, asset in assets.items():
            require(asset.get('state') == 'uploaded' and
                    (not verify_bytes or target.github_asset(asset, None) == self.hashes[name]),
                    'GitHub 附件内容冲突：' + name)
        return {name: asset['id'] for name, asset in assets.items()}

    def recheck(self, target, *, complete=False):
        release = target.json(self.target_path, '复查 GitHub Release')
        self.check_release(release)
        require(release['id'] == self.target['id'] and release['draft'] is self.target['draft'],
                'GitHub Release 身份或发布状态已变化：' + self.tag)
        observed = self.read_assets(target, verify_bytes=complete)
        require(observed == self.asset_ids and (not complete or observed.keys() == self.hashes.keys()),
                'GitHub 附件集合或身份已变化：' + self.tag)

    def sync(self, target):
        if self.target is None:
            current = target.pages('/releases', '复查 GitHub 同名版本', size_key='per_page')
            require(not any(item['tag_name'] == self.tag for item in current), 'GitHub 同名 Release 已出现：' + self.tag)
            self.target = target.json('/releases', '创建 GitHub 草稿', method='POST',
                                      payload={'tag_name': self.tag, 'target_commitish': self.sha, 'name': self.title,
                                               'body': self.target_body, 'draft': True, 'prerelease': False})
            self.check_release(self.target)
            require(self.target['draft'] is True, 'GitHub 未返回草稿状态')
            self.target_path = '/releases/' + str(self.target['id'])
        for name in sorted(self.hashes.keys() - self.asset_ids.keys()):
            self.recheck(target)
            asset = target.upload(self.target, name, self.path / name)
            require(target.github_asset(asset, None) == self.hashes[name], 'GitHub 上传后 SHA256 不匹配：' + name)
            self.asset_ids[name] = asset['id']
            print(f'{self.tag}：已验证附件 {name}', flush=True)
        self.recheck(target)
        if not verify_image(self.target_image, self.image, self.authfile, allow_missing=not self.image_exists):
            run(['skopeo', 'copy', '--all', '--preserve-digests', '--authfile', self.authfile,
                 'docker://' + self.source_image, 'docker://' + self.target_image], '复制 GHCR 镜像')
            verify_image(self.target_image, self.image, self.authfile)
            print(f'{self.tag}：已验证 GHCR 多架构镜像', flush=True)
        verify_public_image(self.target_image, self.image, phase='GHCR 版本公开分发验收')
        if self.target['draft']:
            self.recheck(target, complete=True)
            published = target.json(self.target_path, '发布 GitHub 草稿', method='PATCH',
                                    payload={'draft': False, 'make_latest': 'false'})
            self.check_release(published)
            require(is_formal(published) and published['id'] == self.target['id'], 'GitHub 未确认正式 Release')
            self.target = published

    def verify_delivery(self, target):
        self.recheck(target, complete=True)
        verify_image(self.target_image, self.image, self.authfile)
        verify_public_image(self.target_image, self.image, phase='GHCR 版本公开分发验收')
        print(f'{self.tag}：GitHub Release 与镜像已验收', flush=True)


def github_image():
    return f'ghcr.io/{GITHUB_OWNER.lower()}/{GITHUB_REPO.lower()}'


def select_latest(versions, snapshot):
    """按 main 祖先关系选择；不按版本名、日期或同步迭代顺序提升。"""
    records = [version for version in versions if version.source_branch == 'main']
    if not records:
        return None
    head = snapshot.heads['refs/heads/main']
    require(all(snapshot.ancestor(version.sha, head) for version in records),
            '已完成 main 版本不在当前 main 历史中')
    candidates = [version for version in records
                  if all(snapshot.ancestor(other.sha, version.sha) for other in records)]
    require(len(candidates) == 1, '已完成 main 版本没有唯一的最新祖先')
    return candidates[0]


def latest_digest(repository, authfile):
    raw = read_manifest(repository + ':latest', authfile, allow_missing=True)
    return None if raw is None else 'sha256:' + hashlib.sha256(raw).hexdigest()


def check_latest(versions, authfile):
    # 即使没有 main 候选，也必须确认两端不存在无法证明的别名。
    records = {v.image['digest']: v for v in versions if v.source_branch == 'main'}
    observed = {}
    for repository in (GITEA_IMAGE, github_image()):
        value = observed[repository] = latest_digest(repository, authfile)
        if value is not None:
            require(value in records, '现有 latest 不是已验收的 main 镜像')
            verify_image(repository + ':latest', records[value].image, authfile)
    return observed


def promote_latest(latest, authfile, observed):
    # 两端都先复查，写每一端前再比对。普通 Registry 的读写并非原子操作。
    for repository, previous in observed.items():
        require(latest_digest(repository, authfile) == previous, '预检后 latest 已变化：' + repository)
    if latest is None:
        return
    source = GITEA_IMAGE + '@' + latest.image['digest']
    for repository, previous in observed.items():
        reference = repository + ':latest'
        if previous != latest.image['digest']:
            mode = '--multi-arch=index-only' if repository == GITEA_IMAGE else '--all'
            require(latest_digest(repository, authfile) == previous, '写入前 latest 已变化：' + repository)
            run(['skopeo', 'copy', mode, '--preserve-digests', '--authfile', authfile,
                 'docker://' + source, 'docker://' + reference], '更新 OCI latest')
        verify_image(reference, latest.image, authfile)
        registry = 'Gitea' if repository == GITEA_IMAGE else 'GHCR'
        verify_public_image(reference, latest.image, phase=registry + ' latest 公开分发验收')
    for repository in observed:
        require(latest_digest(repository, authfile) == latest.image['digest'], '写后 latest 已变化：' + repository)
    print(f'两端 OCI latest 已验收：{latest.tag}', flush=True)


def sync(directory, source, target, authfile):
    settings = target.json('', '读取 GitHub 仓库')
    require(settings.get('full_name', '').lower() == f'{GITHUB_OWNER}/{GITHUB_REPO}'.lower() and
            settings.get('private') is (GITHUB_PRIVATE == 'true') and settings.get('archived') is False and
            settings.get('permissions', {}).get('push') is True, 'GitHub 目标、可见性或写权限与接入配置不符')
    require(target.json('/actions/permissions', '核对 GitHub Actions').get('enabled') is False,
            'GitHub Actions 尚未关闭，拒绝任何 GitHub 写入')
    # Gitea 只向有 Release 写权限的令牌显示草稿；同时要求保留版本形状的裸 TAG 不外推。
    require(source.json('', '读取 Gitea 仓库').get('permissions', {}).get('push') is True,
            '请使用可查看 Gitea 草稿的仓库写权限令牌')
    snapshot = Snapshot(directory / 'git')
    dest_refs = snapshot.target()
    releases = index(source.pages('/releases', '读取 Gitea Release', size_key='limit'), 'tag_name', 'Gitea Release')
    target_releases = index(target.pages('/releases', '读取 GitHub Release', size_key='per_page'),
                            'tag_name', 'GitHub Release')
    refs = dict(snapshot.heads)
    versions = []
    gaps = []
    for tag in sorted(releases):
        release = releases[tag]
        ref = 'refs/tags/' + tag
        if not is_formal(release):
            print(f'跳过草稿或预发布 TAG：{tag!r}', flush=True)
            continue
        asset_names = index(release['assets'], 'name', 'Gitea 附件')
        if ref in snapshot.refs and not snapshot.in_scope(ref):
            # 先识别被改写的 main 历史，仅核对来源证明，不复制范围外原件。
            if VERSION.fullmatch(tag) and COMPLETE in asset_names:
                require(BUILD in asset_names, '正式版本缺少发布元数据')
                build, _ = read_proof(tag, asset_names, directory / tag, source, snapshot)
                require(build['source_branch'] != 'main', '已完成 main 版本不在当前 main 历史中')
            print(f'跳过未获准公开的 Release：{tag!r}', flush=True)
            continue
        if not VERSION.fullmatch(tag) or COMPLETE not in asset_names:
            gaps.append(tag)
            print(f'未同步历史或未验收正式版本（缺少适用完成证据）：{tag!r}', flush=True)
            continue
        print(f'{tag}：预检 Gitea 原件与 GitHub 目标', flush=True)
        require(ref in snapshot.refs, 'Gitea 正式版本缺少对应 TAG；请在发布结束后重跑')
        require(tag not in target_releases or dest_refs.get(ref) == snapshot.refs[ref],
                'GitHub 已有同名 Release，但 TAG 缺失或冲突：' + tag)
        versions.append(Version(tag, release, directory, source, target, snapshot, target_releases.get(tag), authfile))
        refs[ref] = snapshot.refs[ref]
    for ref, sha in sorted(snapshot.refs.items()):
        if not ref.startswith('refs/tags/') or not snapshot.in_scope(ref):
            continue
        tag = ref.removeprefix('refs/tags/')
        if tag == 'latest':
            continue
        if tag not in releases and not VERSION.fullmatch(tag):
            refs[ref] = sha
        elif tag not in releases:
            print(f'跳过尚无验收 Release 的版本 TAG：{tag!r}', flush=True)
    latest = select_latest(versions, snapshot)
    observed_latest = check_latest(versions, authfile)
    changes = snapshot.changes(refs, dest_refs)
    if USE_LFS == 'true':
        snapshot.lfs(sorted(refs))
    if changes:
        # 不请求强推、镜像或删除。保护规则拒绝个别引用时保留已推送项，重跑会重新核对。
        snapshot.git('push', '--no-force', '--no-mirror', '--no-prune', 'destination', *changes,
                     phase='快进推送 GitHub 引用')
    pushed = snapshot.target()
    require(all(pushed.get(ref) == sha for ref, sha in refs.items()), 'GitHub 引用校验失败')
    print(f'GitHub 引用已验收（更新 {len(changes)} 项）；继续补齐正式产物', flush=True)
    for version in versions:
        print(f'{version.tag}：开始同步正式产物', flush=True)
        version.sync(target)
    for version in versions:
        version.verify_delivery(target)
    require(not gaps, f'仍有 {len(gaps)} 个正式版本未同步；需核实并补录原始发布证据')
    final_refs = snapshot.target()
    require(all(final_refs.get(ref) == sha for ref, sha in refs.items()), '同步期间 GitHub 引用已变化')
    promote_latest(latest, authfile, observed_latest)
    print(f'GitHub 手动同步完成，已验收 {len(versions)} 个正式版本', flush=True)


def main():
    global BRANCHES, run
    values = (GITEA_API, GITEA_OWNER, GITEA_REPO, GITEA_GIT, GITEA_IMAGE, GITHUB_OWNER, GITHUB_REPO, GITHUB_GIT,
              BRANCHES_JSON)
    require(not any('@@' in value for value in values) and GITHUB_PRIVATE in ('true', 'false') and
            USE_LFS in ('true', 'false'), '同步模板尚未配置')
    BRANCHES = json.loads(BRANCHES_JSON)
    require(isinstance(BRANCHES, list) and all(isinstance(branch, str) and branch for branch in BRANCHES) and
            (BRANCHES == ['*'] or ('main' in BRANCHES and '*' not in BRANCHES)), '分支同步范围无效')
    require(all(re.fullmatch(r'[A-Za-z0-9_.-]+', name) and name not in ('.', '..')
                for name in (GITEA_OWNER, GITEA_REPO, GITHUB_OWNER, GITHUB_REPO)), '仓库名称配置无效')
    source_host = authority(GITEA_API)
    require(GITEA_GIT == f'https://{source_host}/{GITEA_OWNER}/{GITEA_REPO}.git' and
            GITHUB_GIT == f'https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}.git' and
            GITEA_IMAGE == f'{source_host}/{GITEA_OWNER.lower()}/{GITEA_REPO.lower()}',
            'Git 或 Registry 必须匹配配置的确切 HTTPS 仓库')
    directory = ci_auth_directory()
    gitea_token = load_token('GITEA_TOKEN')
    github_token = load_token('GITHUB_TOKEN')
    for tool in ('git', 'skopeo', *(('git-lfs',) if USE_LFS == 'true' else ())):
        require(shutil.which(tool), '缺少命令：' + tool)
    source_identity = API(GITEA_API.rstrip('/'), 'token ' + gitea_token).json('/user', '核对 Gitea 身份')
    target_identity = API('https://api.github.com', 'Bearer ' + github_token).json('/user', '核对 GitHub 身份')
    source_login, target_login = source_identity.get('login'), target_identity.get('login')
    require(source_login == GITEA_OWNER and target_login == GITHUB_OWNER,
            'Token 身份必须与配置的 owner 一致')
    source = API(f'{GITEA_API.rstrip("/")}/repos/{GITEA_OWNER}/{GITEA_REPO}',
                 'token ' + gitea_token, GITEA_DOWNLOAD_HOSTS)
    target = API(f'https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}',
                 'Bearer ' + github_token, GITHUB_DOWNLOAD_HOSTS)
    directory.mkdir(mode=0o700)
    previous_run = run
    try:
        runtime = Runtime(directory)
        run = runtime.run
        runtime.configure_git(source_login, target_login, gitea_token, github_token)
        runtime.login_registry(source_host, source_login, gitea_token)
        runtime.login_registry('ghcr.io', target_login, github_token)
        with tempfile.TemporaryDirectory(prefix='gitea-sync-') as work:
            sync(Path(work), source, target, str(runtime.authfile))
    finally:
        run = previous_run
        shutil.rmtree(directory)


if __name__ == '__main__':
    try:
        require(len(sys.argv) == 1, 'Actions 控制器不接受命令行参数')
        main()
    except KeyboardInterrupt:
        print('同步中断；已写入的内容保留，核查后重跑以补齐缺口', file=sys.stderr)
        sys.exit(130)
    except RuntimeError as exc:
        print(f'同步失败：{exc}；已完成阶段见前文，核查后重跑', file=sys.stderr)
        sys.exit(1)
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError, IndexError):
        print('同步失败：配置、响应数据或 I/O 异常；已完成阶段见前文，核查后重跑', file=sys.stderr)
        sys.exit(1)
