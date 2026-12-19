"""只供可信 main 的 Gitea 手动发布步骤使用。"""

import datetime as dt
import importlib
import json
import os
import re
import tempfile
import uuid
from collections import deque
from pathlib import Path
from types import SimpleNamespace

import release_build

sync = importlib.import_module('sync-github')
candidate = importlib.import_module('release-candidate')
resolver = importlib.import_module('resolve-release')
require = sync.require
WEB = sync.GITEA_GIT.removesuffix('.git')
REPO = sync.GITEA_API + '/repos/' + sync.GITEA_OWNER + '/' + sync.GITEA_REPO
IMAGE = sync.GITEA_IMAGE
BUILD, SUMS, COMPLETE = sync.BUILD, sync.SUMS, sync.COMPLETE


def validate_context(context):
    inputs = context['release_inputs']
    require(
        context['schema'] == 1
        and type(context['release_run_id']) is int
        and context['release_run_id'] > 0
        and str(uuid.UUID(context['release_request_id'], version=4)) == context['release_request_id']
        and resolver.normalize_inputs(inputs) == inputs
        and inputs['source_branch'] == context['source_branch']
        and (inputs['source_sha'] or context['source_branch_head']) == context['source_sha']
        and all(sync.SHA.fullmatch(context[k]) for k in ('control_sha', 'source_sha', 'source_branch_head'))
        and sync.VERSION.fullmatch(context['version'])
        and context['version'].endswith(context['source_sha'][:8]),
        '发布来源或请求身份无效',
    )


class History(sync.Snapshot):
    def __init__(self, directory, context):
        self.directory = directory
        self.git('init', '--bare', str(directory))
        self.git('remote', 'add', 'source', sync.GITEA_GIT)
        self.heads = {}
        self.refresh(context)

    def refresh(self, context):
        branch = 'refs/heads/' + context['source_branch']
        refs = sorted({branch, 'refs/heads/main'})
        self.git(
            'fetch',
            '--no-tags',
            '--prune',
            'source',
            *['+' + ref + ':' + ref for ref in refs],
            '+refs/tags/*:refs/tags/*',
            phase='重新拉取来源分支和版本 TAG',
        )
        self.heads = {ref: self.commit(ref) for ref in refs}
        sha = context['source_sha']
        require(
            self.ancestor(context['control_sha'], self.heads['refs/heads/main'])
            and self.ancestor(sha, context['source_branch_head'])
            and self.ancestor(sha, self.heads[branch]),
            '控制提交或冻结来源已不在对应历史内',
        )
        timestamp = int(self.git('show', '-s', '--format=%ct', sha).stdout)
        day = dt.datetime.fromtimestamp(timestamp, dt.UTC).strftime('%Y%m%d')
        require(context['version'] == day + '-' + sha[:8], '版本与提交 UTC 日期不一致')
        tag = self.commit('refs/tags/' + context['version'])
        require(tag in (None, sha), '同名 TAG 指向其他提交')

    def ensure_tag(self, api, version, sha):
        ref = 'refs/tags/' + version
        existing = self.commit(ref)
        require(existing in (None, sha), '不能重用指向其他提交的 TAG')
        if existing is None:
            # Gitea 的异步 Git push 事件会将同名草稿提前公开。TAG API 先同步落库，再创建草稿。
            tag = api.json(
                '/tags', '创建版本 TAG', method='POST', payload={'tag_name': version, 'target': sha}
            )
            require(tag['name'] == version and tag['commit']['sha'] == sha, 'TAG 创建响应与来源冲突')
        self.git('fetch', '--no-tags', 'source', ref + ':' + ref)
        require(self.commit(ref) == sha, '远端 TAG 与来源冲突')

    def notes(self, context, records):
        sha = context['source_sha']
        history = [r for r in records if r.source_branch == context['source_branch']]
        if not history:
            return None, 'init'
        graph = {}
        for line in self.git('rev-list', '--parents', sha).stdout.decode().splitlines():
            commit, *parents = line.split()
            graph[commit] = parents
        distances = {sha: 0}
        queue = deque([sha])
        while queue:
            commit = queue.popleft()
            for parent in graph[commit]:
                if parent not in distances:
                    distances[parent] = distances[commit] + 1
                    queue.append(parent)
        bases = [r for r in history if r.sha in distances]
        require(bases, '同分支已有版本却没有可比祖先，需确认历史基线')
        base = min(bases, key=lambda r: (distances[r.sha], -r.published, r.tag))
        groups = {'Features': [], 'Bug Fixes': [], 'Other': []}
        log = self.git('log', '--reverse', '--topo-order', '--format=%H%x09%s', base.sha + '..' + sha)
        for line in log.stdout.decode().splitlines():
            commit, title = line.split('\t', 1)
            match = re.match(r'(feat|fix)(?:\([^)]*\))?!?:', title, re.IGNORECASE)
            kind = {'feat': 'Features', 'fix': 'Bug Fixes'}[match[1].lower()] if match else 'Other'
            groups[kind].append(f'- {title} ([{commit[:8]}]({WEB}/commit/{commit}))')
        sections = ['## ' + title + '\n\n' + '\n'.join(items) for title, items in groups.items() if items]
        sections.append(f'[Compare]({WEB}/compare/{base.tag}...{context["version"]})')
        return base.tag, '\n\n'.join(sections)


def stable_release(item):
    assets = sync.index(item['assets'], 'name', '发布附件')
    # Gitea 的单附件与版本接口为同一原件生成两种下载地址。分别核对，再比较稳定身份。
    entries = []
    for name, asset in sorted(assets.items()):
        identifier = str(uuid.UUID(asset['uuid']))
        require(
            asset['browser_download_url']
            in (
                f'{sync.GITEA_API.removesuffix("/api/v1")}/attachments/{identifier}',
                f'{WEB}/releases/download/{sync.encode(item["tag_name"])}/{sync.encode(name)}',
            ),
            '附件下载地址与版本或 UUID 不匹配',
        )
        entries.append((name, asset['id'], identifier, asset['size'], asset.get('content_type')))
    return tuple(
        item[k] for k in ('id', 'tag_name', 'target_commitish', 'name', 'body', 'draft', 'prerelease')
    ) + (tuple(entries),)


def validate_build(data, version):
    require(
        type(data['schema']) is int
        and data['schema'] in (4, 5)
        and data['version'] == version
        and sync.SHA.fullmatch(data['source_sha'])
        and version.endswith('-' + data['source_sha'][:8]),
        '版本元数据冲突',
    )
    packages = sync.index(data['packages'], 'name', BUILD)
    require(
        packages.keys() == sync.package_names(version)
        and all(sync.HASH.fullmatch(v['sha256']) for v in packages.values()),
        '版本的六个安装包或摘要不完整',
    )
    image = data['image']
    require(
        image['ref'] == IMAGE + ':' + version
        and image['platforms'].keys() == set(sync.PLATFORMS)
        and all(
            re.fullmatch('sha256:[0-9a-f]{64}', digest)
            for digest in [image['digest'], *image['platforms'].values()]
        ),
        '镜像来源或平台摘要不一致',
    )
    if data['schema'] == 5 or 'architecture_tags' in image:
        require(
            image['architecture_tags'] == {p: version + '-' + p.split('/')[1] for p in sync.PLATFORMS},
            '架构标签与版本不一致',
        )


def verify_image(image, authfile):
    tags = 'architecture_tags' in image
    sync.verify_image(image['ref'], image, authfile, version_tags=tags)
    sync.verify_public_image(image['ref'], image, version_tags=tags)


def manifest_digest(ref, auth):
    raw = sync.read_manifest(ref, auth, allow_missing=True)
    return None if raw is None else 'sha256:' + release_build.sha256(raw)


def observed_tags(version, auth):
    return {
        tag: digest
        for tag in (version, version + '-amd64', version + '-arm64')
        if (digest := manifest_digest(IMAGE + ':' + tag, auth)) is not None
    }


# Gitea 前置代理单次请求上限 100 MiB。Skopeo 默认将整个层放在一个 PATCH 中。
CHUNK_BYTES = 64 * 1024**2


def upload_layer(path, digest, auth):
    host, repository = IMAGE.split('/', 1)
    root = 'https://' + host + '/v2'
    basic = json.loads(Path(auth).read_bytes())['auths'][host]['auth']
    scope = sync.encode('repository:' + repository + ':pull,push')
    grant = sync.API(root, 'Basic ' + basic).json(
        '/token?service=container_registry&scope=' + scope, '申请 Gitea 镜像上传权限'
    )
    api = sync.API(root, 'Bearer ' + grant['token'])
    uploads = f'/{repository}/blobs/uploads/'
    with api.open(root + uploads, '开始分块上传', method='POST', data=b'') as response:
        upload_id = response.headers.get('Docker-Upload-UUID', '')
        require(response.status == 202 and re.fullmatch(r'[a-zA-Z0-9_-]+', upload_id), '上传会话无效')
    # 只使用本仓库的固定地址，不向响应中提供的其他地址转发认证信息。
    url = root + uploads + upload_id
    with path.open('rb') as stream:
        offset = 0
        while block := stream.read(CHUNK_BYTES):
            end = offset + len(block) - 1
            headers = {'Content-Type': 'application/octet-stream', 'Content-Range': f'{offset}-{end}'}
            with api.open(url, '上传镜像分块', method='PATCH', data=block, headers=headers) as response:
                require(
                    response.status == 202 and response.headers.get('Range') == f'0-{end}', '镜像分块偏移不符'
                )
            offset = end + 1
    with api.open(url + '?digest=' + digest, '确认镜像层', method='PUT', data=b'') as response:
        require(
            response.status == 201 and response.headers.get('Docker-Content-Digest') == digest,
            '镜像层摘要不符',
        )


def publish_image(image, folder, auth):
    layout = folder / 'oci'
    ref = 'oci:' + str(layout)
    blobs = layout / 'blobs/sha256'
    uploaded = set()
    for platform in sync.PLATFORMS:
        tag = image['architecture_tags'][platform]
        target = IMAGE + ':' + tag
        manifest = json.loads((blobs / image['platforms'][platform][7:]).read_bytes())
        for layer in manifest['layers']:
            digest = layer['digest']
            if layer['size'] > CHUNK_BYTES and digest not in uploaded:
                require(re.fullmatch('sha256:[a-f0-9]{64}', digest), '镜像层摘要无效')
                path = blobs / digest[7:]
                require(path.stat().st_size == layer['size'], '镜像层大小不符')
                upload_layer(path, digest, auth)
                uploaded.add(digest)
        require(manifest_digest(target, auth) is None, '架构标签已被占用')
        sync.run(
            [
                'skopeo',
                '--override-os',
                'linux',
                '--override-arch',
                platform.split('/')[1],
                'copy',
                '--preserve-digests',
                '--authfile',
                auth,
                ref,
                'docker://' + target,
            ],
            '上传架构镜像',
        )
        require(manifest_digest(target, auth) == image['platforms'][platform], '子镜像上传后摘要不符')
    require(manifest_digest(image['ref'], auth) is None, '版本索引已被占用')
    copy_index(ref, image['ref'], auth)
    verify_image(image, auth)


def copy_index(source, target, auth):
    sync.run(
        [
            'skopeo',
            'copy',
            '--multi-arch=index-only',
            '--preserve-digests',
            '--authfile',
            auth,
            source,
            'docker://' + target,
        ],
        '复制 OCI 索引',
    )


def check_latest(records, history, auth):
    latest = sync.select_latest(records, history)
    observed = sync.latest_digest(IMAGE, auth)
    if observed is not None:
        existing = [r for r in records if r.source_branch == 'main' and r.image['digest'] == observed]
        require(len(existing) == 1, '当前 latest 缺少唯一的 main 完成证明')
        sync.verify_image(IMAGE + ':latest', existing[0].image, auth)
    return latest, observed


def promote(records, history, auth, previous):
    latest, current = check_latest(records, history, auth)
    require(previous == current, '预检后 latest 已变化')
    if latest is None:
        return
    image = latest.image
    verify_image(image, auth)
    if current != image['digest']:
        require(sync.latest_digest(IMAGE, auth) == previous, '写入前 latest 已变化')
        copy_index('docker://' + IMAGE + '@' + image['digest'], IMAGE + ':latest', auth)
    sync.verify_image(IMAGE + ':latest', image, auth)
    sync.verify_public_image(IMAGE + ':latest', image)


def upload(api, release_id, path):
    name = path.name
    boundary = uuid.uuid4().hex
    content = path.read_bytes()
    require(0 < len(content) <= int(candidate.ARTIFACT_MAX_BYTES), '附件大小异常')
    data = (
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="attachment"; filename="{name}"\r\n'
            'Content-Type: application/octet-stream\r\n\r\n'
        ).encode()
        + content
        + f'\r\n--{boundary}--\r\n'.encode()
    )
    url = f'{api.root}/releases/{release_id}/assets?name=' + sync.encode(name)
    with api.open(
        url,
        '上传 Gitea 附件',
        method='POST',
        data=data,
        headers={'Content-Type': 'multipart/form-data; boundary=' + boundary},
    ) as response:
        asset = json.load(response)
    require(
        asset['name'] == name and asset['size'] == len(content) and asset['id'] > 0 and asset['uuid'],
        '附件响应异常',
    )
    return asset


def verify_assets(api, release, build, build_hash, *, complete):
    assets = sync.index(release['assets'], 'name', '发布附件')
    packages = {p['name']: p['sha256'] for p in build['packages']}
    require(
        assets.keys() == set(packages) | {BUILD, SUMS} | ({COMPLETE} if complete else set()), '附件集合不一致'
    )
    require(api.gitea_asset(assets[BUILD], None) == build_hash, '构建记录已变化')
    for name, digest in packages.items():
        require(api.gitea_asset(assets[name], None) == digest, '安装包摘要冲突 ' + name)
    with tempfile.TemporaryDirectory() as folder:
        sums = Path(folder) / SUMS
        api.gitea_asset(assets[SUMS], sums)
        require(
            sorted(sums.read_text().splitlines()) == sorted(d + '  ' + n for n, d in packages.items()),
            '附件校验和不符',
        )
        if complete:
            path = Path(folder) / COMPLETE
            api.gitea_asset(assets[COMPLETE], path)
            require(
                json.loads(path.read_bytes())
                == {
                    'version': build['version'],
                    'source_sha': build['source_sha'],
                    'build_sha256': build_hash,
                },
                '正式完成记录损坏',
            )


class Release:
    def __init__(self, api, history, context, auth, folder):
        self.api, self.history, self.context = api, history, context
        self.auth, self.folder = auth, folder
        self.version, self.sha = context['version'], context['source_sha']

    def inventory(self):
        releases = sync.index(
            self.api.pages('/releases', '读取 Gitea 历史', size_key='limit'), 'tag_name', '版本列表'
        )
        records = []
        with tempfile.TemporaryDirectory() as temporary:
            for tag, item in releases.items():
                if not sync.VERSION.fullmatch(tag):
                    continue
                assets = sync.index(item['assets'], 'name', '原始附件')
                if COMPLETE not in assets:
                    continue
                require(sync.is_formal(item), '带有完成记录的版本状态异常')
                build, digest = sync.read_proof(tag, assets, Path(temporary) / tag, self.api, self.history)
                validate_build(build, tag)
                published = dt.datetime.fromisoformat(item['published_at'])
                require(published.tzinfo is not None, '正式发布时间缺少时区')
                records.append(
                    SimpleNamespace(
                        tag=tag,
                        source_branch=build['source_branch'],
                        sha=build['source_sha'],
                        published=published.timestamp(),
                        image=build['image'],
                        build=build,
                        digest=digest,
                    )
                )
        return sorted(records, key=lambda r: r.tag), releases.get(self.version)

    def check_release(self, expected):
        actual = self.api.json('/releases/' + str(expected['id']), '复查 Gitea 版本')
        require(stable_release(actual) == stable_release(expected), '发布身份、附件或状态发生变化')
        return actual

    def publish(self, build, body):
        folder, api = self.folder, self.api
        self.history.ensure_tag(api, self.version, self.sha)
        payload = {
            'tag_name': self.version,
            'target_commitish': self.sha,
            'name': self.version,
            'body': body,
            'draft': True,
            'prerelease': False,
        }
        item = api.json('/releases', '创建 Gitea 草稿', method='POST', payload=payload)
        require(
            all(item[k] == v for k, v in payload.items()) and item['id'] > 0 and not item['assets'],
            '草稿身份不一致',
        )
        expected = {**item, 'assets': []}
        path = '/releases/' + str(item['id'])
        build_hash = release_build.sha256((folder / BUILD).read_bytes())
        for name in [BUILD, SUMS, *sorted(sync.package_names(self.version))]:
            self.check_release(expected)
            expected['assets'].append(upload(api, item['id'], folder / name))
        verify_assets(api, self.check_release(expected), build, build_hash, complete=False)
        publish_image(build['image'], folder, self.auth)
        self.history.refresh(self.context)
        require(self.history.commit('refs/tags/' + self.version) == self.sha, '发布前 TAG 已变化')
        self.check_release(expected)
        api.json(path, '转为正式版本', method='PATCH', payload={'draft': False})
        expected['draft'] = False
        verify_assets(api, self.check_release(expected), build, build_hash, complete=False)
        verify_image(build['image'], self.auth)
        proof = {'version': self.version, 'source_sha': self.sha, 'build_sha256': build_hash}
        (folder / COMPLETE).write_text(json.dumps(proof) + '\n')
        self.check_release(expected)
        expected['assets'].append(upload(api, item['id'], folder / COMPLETE))
        verify_assets(api, self.check_release(expected), build, build_hash, complete=True)

    def execute(self):
        records, item = self.inventory()
        _, previous = check_latest(records, self.history, self.auth)
        done = next((r for r in records if r.tag == self.version), None)
        if done:
            require(done.sha == self.sha, '完成版来源冲突')
            verify_assets(self.api, self.check_release(item), done.build, done.digest, complete=True)
            verify_image(done.image, self.auth)
        else:
            if self.context['source_branch'] == 'main':
                planned = SimpleNamespace(sha=self.sha, source_branch='main')
                sync.select_latest([*records, planned], self.history)
            old = self.recovery(item)
            base, body = self.history.notes(self.context, records)
            if old:
                require(item['body'] == body, '未完成版本正文与原始提交历史不一致')
            output = release_build.build(self.context, self.folder, candidate, sync)
            build = {
                **self.context,
                **output,
                'schema': 5,
                'previous_tag': base,
                'built_at': dt.datetime.now(dt.UTC).isoformat(),
            }
            validate_build(build, self.version)
            (self.folder / BUILD).write_text(json.dumps(build, indent=2) + '\n')
            self.history.refresh(self.context)
            current, item = self.inventory()
            require(
                records == current
                and self.recovery(item) == old
                and check_latest(current, self.history, self.auth)[1] == previous,
                '构建期间发布记录或镜像发生变化',
            )
            if old:
                self.clear_incomplete(item, old)
            self.publish(build, body)
            self.history.refresh(self.context)
            records, item = self.inventory()
            require(
                any(r.tag == self.version and r.sha == self.sha and r.build == build for r in records),
                '未读回本次发布证明',
            )
        if self.context['source_branch'] == 'main':
            promote(records, self.history, self.auth, previous)
        else:
            require(check_latest(records, self.history, self.auth)[1] == previous, '发布期间 latest 已变化')
        print(f'已验收 {WEB}/releases/tag/{self.version}', flush=True)

    def recovery(self, item):
        import release_recovery

        state = release_recovery.inspect(self, item, sync, observed_tags, validate_context, validate_build)
        if state is not None:
            state['item'] = stable_release(item)
        return state

    def clear_incomplete(self, item, old):
        import release_recovery

        release_recovery.remove(self, item, old, sync, observed_tags)


def main():
    require(
        os.environ.get('CONTROL_REF') == 'refs/heads/main'
        and os.environ.get('GITEA_API_URL') == sync.GITEA_API,
        '发布必须来自指定 Gitea 的可信 main',
    )
    identity = candidate.identity()
    token = os.environ.pop('GITEA_RELEASE_TOKEN', '').strip()
    require(token and not os.environ.get('MIRROR_TOKEN'), '发布凭据配置异常')
    os.environ.pop('GITHUB_TOKEN', None)
    os.environ.pop('GITEA_TOKEN', None)
    context = json.loads(Path(os.environ['RELEASE_CONTEXT']).read_bytes())
    validate_context(context)
    require(
        context['release_run_id'] == int(os.environ['CI_RUN_ID'])
        and context['control_sha'] == os.environ['CONTROL_SHA']
        and candidate.run('git', 'rev-parse', 'HEAD') == context['control_sha']
        and candidate.run('git', '-C', 'source', 'rev-parse', 'HEAD') == context['source_sha'],
        '检出与发布请求不匹配',
    )
    config = Path(os.environ['DOCKER_CONFIG'])
    require(
        config.is_absolute()
        and config.name == 'newslens-release-auth-' + identity.removeprefix('release-')
        and config.is_dir()
        and not config.is_symlink()
        and not any(config.iterdir()),
        '需要独立空 Docker 配置目录',
    )
    print(
        f'{identity} main={context["control_sha"]} source={context["source_sha"]} version={context["version"]}',
        flush=True,
    )
    # 异常取消时，工作流的 always 步骤也能清除 Git 和 Registry 私有文件。
    with (
        tempfile.TemporaryDirectory(prefix='newslens-release-') as temporary,
        tempfile.TemporaryDirectory(prefix='credentials-', dir=config) as private,
    ):
        folder = Path(temporary)
        runtime = sync.Runtime(Path(private))
        sync.run = runtime.run
        api = sync.API(REPO, 'token ' + token)
        login = sync.API(sync.GITEA_API, 'token ' + token).json('/user', '核对发布账户')['login']
        require(isinstance(login, str) and login, '缺少发布用户名')
        runtime.configure_git(login, None, token, None)
        runtime.login_registry(IMAGE.split('/')[0], login, token)
        history = History(folder / 'history', context)
        release = Release(api, history, context, str(runtime.authfile), folder)
        try:
            release.execute()
        finally:
            candidate.cleanup()


if __name__ == '__main__':
    try:
        main()
    except RuntimeError as error:
        raise SystemExit(str(error)) from None
    except Exception as error:  # noqa: BLE001  远端响应和命令参数不能原样进入日志
        raise SystemExit(f'发布未完成，保留远端现场，错误类型 {type(error).__name__}') from None
