"""使用临时 Git 和独立响应副本，禁止连接真实 API、Registry 或 Docker。"""

import copy
import datetime as dt
import hashlib
import importlib
import io
import json
import os
import subprocess
import tarfile
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

release = importlib.import_module('manual-release')
sync, candidate = release.sync, release.candidate
SHA = 'a' * 40
TAG = '20261219-' + SHA[:8]
ROOT = Path(__file__).resolve().parents[1]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def context(run=1, branch='main'):
    return {
        'schema': 1,
        'source_sha': SHA,
        'source_branch_head': SHA,
        'source_branch': branch,
        'control_sha': SHA,
        'release_run_id': run,
        'release_request_id': str(uuid.uuid4()),
        'version': TAG,
        'release_inputs': {'source_branch': branch, 'source_sha': SHA if run > 1 else ''},
    }


class Registry:
    def __init__(self):
        self.children = {p: json.dumps({'platform': p, 'layers': []}).encode() for p in sync.PLATFORMS}
        platforms = {p: 'sha256:' + digest(data) for p, data in self.children.items()}
        self.raw = json.dumps(
            {
                'manifests': [
                    {'platform': {'os': 'linux', 'architecture': p.split('/')[1]}, 'digest': d}
                    for p, d in platforms.items()
                ]
            }
        ).encode()
        self.image = {
            'ref': release.IMAGE + ':' + TAG,
            'platforms': platforms,
            'digest': 'sha256:' + digest(self.raw),
            'architecture_tags': {p: TAG + '-' + p.split('/')[1] for p in platforms},
        }
        self.data = {}
        self.writes = []
        self.failure = None
        self.events = []

    def run(self, args, phase, **kwargs):
        ref = args[-1].removeprefix('docker://')
        if 'inspect' in args:
            anonymous = 'anonymous_home' in kwargs
            if anonymous:
                assert json.loads(Path(args[args.index('--authfile') + 1]).read_bytes()) == {'auths': {}}
            if ref not in self.data:
                return SimpleNamespace(returncode=2, stderr=b'manifest unknown')
            data = self.data[ref]
            if anonymous:
                self.events.append('anonymous')
                if self.failure == 'anonymous':
                    return SimpleNamespace(returncode=1, stderr=b'denied')
            if self.failure == 'arm' and ref.endswith('@' + self.image['platforms']['linux/arm64']):
                data = b'damaged'
            if self.failure == 'index' and ref == self.image['ref']:
                data = b'damaged'
            return SimpleNamespace(returncode=0, stdout=data)
        assert 'copy' in args and '--preserve-digests' in args and '--all' not in args
        if '--override-arch' in args:
            platform = 'linux/' + args[args.index('--override-arch') + 1]
            if platform == 'linux/arm64' and self.failure == 'partial':
                raise RuntimeError('partial upload')
            self.data[ref] = self.children[platform]
            self.data[release.IMAGE + '@' + self.image['platforms'][platform]] = self.data[ref]
        else:
            assert '--multi-arch=index-only' in args
            self.data[ref] = self.raw
        self.writes.append(ref)


class Response(io.BytesIO):
    status = 204


class Server:
    auth = 'synthetic'
    root = release.REPO

    def __init__(self, registry, old):
        self.registry = registry
        self.events = registry.events
        self.item = None
        self.assets = {}
        self.original = old
        self.run = {
            'id': 1,
            'run_attempt': 1,
            'repository': {'full_name': 'eezd/NewsLens'},
            'event': 'workflow_dispatch',
            'path': 'release.yml@refs/heads/main',
            'head_branch': 'main',
            'head_sha': SHA,
            'status': 'completed',
            'conclusion': 'failure',
        }
        self.evidence = {'attempt': 1, 'context': copy.deepcopy(old)}
        self.time = '2026-12-19T00:00:02.0452982Z'
        self.group = 'python3 scripts/resolve-release.py'
        self.deleted = []
        self.builds = 0
        self.after_build = None

    def pages(self, *args, **kwargs):
        return [copy.deepcopy(self.item)] if self.item else []

    def json(self, path, phase, method='GET', payload=None):
        if path.startswith('/packages/'):
            return {
                'id': 8,
                'type': 'container',
                'owner': {'login': 'eezd'},
                'name': 'newslens',
                'version': path.split('/')[-1],
                'created_at': 'time',
                'creator': {'id': 7},
            }
        if path == '/actions/runs/1':
            return copy.deepcopy(self.run)
        if path == '/actions/runs/1/attempts/1/jobs':
            step = {
                'name': 'Resolve source once',
                'number': 3,
                'status': 'completed',
                'conclusion': 'success',
                'started_at': '2026-12-19T00:00:00Z',
                'completed_at': '2026-12-19T00:00:02Z',
            }
            job = {
                'run_id': 1,
                'run_attempt': 1,
                'head_sha': SHA,
                'status': 'completed',
                'conclusion': 'failure',
                'id': 11,
                'steps': [step],
            }
            return {'total_count': 1, 'jobs': [job]}
        if method == 'POST':
            assert path == '/releases' and not self.item
            self.item = dict(payload, id=1, assets=[], published_at='2026-12-19T00:00:03Z')
            self.events.append('draft')
        else:
            assert path == '/releases/1'
            if method == 'PATCH':
                self.events.append('formal')
                self.item.update(payload)
        self.item['assets'].reverse()
        return copy.deepcopy(self.item)

    def open(self, url, phase, method='GET', data=None, headers=None):
        if method == 'GET':
            assert url.endswith('/actions/jobs/11/logs')
            log = (
                f'2026-12-19T00:00:00Z ::group::Run {self.group}\n'
                f'{self.time} NEWSLENS_RESOLVED {json.dumps(self.evidence)}\n'
                '2026-12-19T00:00:02.0724248Z ::group::Run checkout\n'
            )
            return Response(log.encode())
        if method == 'DELETE':
            self.deleted.append(url)
            if '/releases/' in url:
                self.item = None
                self.assets.clear()
            else:
                del self.registry.data[release.IMAGE + ':' + url.split('/')[-1]]
            return Response()
        assert method == 'POST' and b'name="attachment"' in data
        name = url.split('?name=')[1]
        content = data.split(b'\r\n\r\n', 1)[1].rsplit(b'\r\n--', 1)[0]
        self.assets[name] = content
        self.events.append('write ' + name)
        entry = {
            'id': len(self.assets),
            'name': name,
            'size': len(content),
            'uuid': str(uuid.uuid4()),
            'browser_download_url': f'{release.WEB}/releases/download/{TAG}/{name}',
            'download_count': 0,
        }
        self.item['assets'].append(entry)
        single = dict(entry, browser_download_url=f'https://git.134333.xyz/attachments/{entry["uuid"]}')
        return Response(json.dumps(single).encode())

    def gitea_asset(self, asset, path):
        name = asset['name']
        self.events.append('read ' + name)
        for a in self.item['assets']:
            if a['name'] == name:
                a['download_count'] += 1
        if path:
            path.write_bytes(self.assets[name])
        return digest(self.assets[name])

    def build(self, context, folder, *args):
        self.builds += 1
        blobs = folder / 'oci/blobs/sha256'
        blobs.mkdir(parents=True)
        for child in self.registry.children.values():
            (blobs / digest(child)).write_bytes(child)
        packages = []
        for name in sorted(sync.package_names(TAG)):
            (folder / name).write_bytes(name.encode())
            packages.append({'name': name, 'sha256': digest(name.encode())})
        (folder / sync.SUMS).write_text(''.join(f'{p["sha256"]}  {p["name"]}\n' for p in packages))
        if self.after_build:
            self.after_build()
        return {'packages': packages, 'image': self.registry.image}


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.ctx = context()
        self.registry = Registry()
        self.api = Server(self.registry, self.ctx)
        self.history = SimpleNamespace(
            heads={'refs/heads/main': SHA},
            ancestor=lambda a, b: a == b,
            commit=lambda ref: SHA,
            refresh=lambda c: None,
            ensure_tag=lambda api, tag, sha: None,
            notes=lambda c, r: (None, 'init'),
        )

    def execute(self, ctx=None):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(sync, 'run', self.registry.run),
            patch.object(sync, 'API', return_value=self.api),
            patch.object(release.release_build, 'build', self.api.build),
        ):
            release.Release(self.api, self.history, ctx or self.ctx, 'test-auth', Path(tmp)).execute()

    def interrupt(self, mode='partial'):
        self.registry.failure = mode
        with self.assertRaises(RuntimeError):
            self.execute()
        self.assertTrue(self.api.item['draft'])
        self.assertNotIn(sync.COMPLETE, self.api.assets)
        self.assertNotIn(release.IMAGE + ':latest', self.registry.data)
        self.registry.failure = None

    def test_success_order_and_idempotence(self):
        self.execute()
        events = self.api.events
        self.assertLess(events.index('anonymous'), events.index('formal'))
        self.assertLess(events.index('formal'), events.index('write ' + sync.COMPLETE))
        self.assertEqual([e for e in events if e.startswith('write ')][-1], 'write ' + sync.COMPLETE)
        self.assertIn('read ' + sync.COMPLETE, events)
        self.assertEqual(
            self.registry.writes,
            [release.IMAGE + ':' + t for t in (TAG + '-amd64', TAG + '-arm64', TAG, 'latest')],
        )
        self.execute(context(2))
        self.assertEqual((self.api.builds, len(self.registry.writes), self.api.deleted), (1, 4, []))

    def test_failed_image_checks_leave_draft(self):
        for mode in ('index', 'arm', 'anonymous'):
            with self.subTest(mode=mode):
                self.setUp()
                self.interrupt(mode)
                self.execute(context(2))
                self.assertIn(sync.COMPLETE, self.api.assets)
                self.assertFalse(self.api.item['draft'])

    def test_interrupted_child_and_counters_recover_after_build(self):
        self.interrupt()
        self.api.after_build = lambda: self.assertEqual(self.api.deleted, [])
        self.execute(context(2))
        self.assertEqual(self.api.builds, 2)
        self.assertEqual([p.split('/')[-1] for p in self.api.deleted], [TAG + '-amd64', '1'])
        self.assertIn(sync.COMPLETE, self.api.assets)

    def test_no_delete_if_ownership_changes(self):
        for field in ('body', 'id', 'uuid', 'digest', 'build', 'run'):
            with self.subTest(field=field):
                self.setUp()
                self.interrupt()

                def change(field=field):
                    if field in ('body', 'id'):
                        self.api.item[field] = 'changed'
                    elif field == 'uuid':
                        self.api.item['assets'][0]['uuid'] = str(uuid.uuid4())
                    elif field == 'digest':
                        self.registry.data[release.IMAGE + ':' + TAG + '-amd64'] = b'unknown'
                    elif field == 'run':
                        self.api.run['status'] = 'running'
                    else:
                        raise RuntimeError('failed replacement')

                self.api.after_build = change
                with self.assertRaises((RuntimeError, AssertionError)):
                    self.execute(context(2))
                self.assertFalse(self.api.deleted)

    def test_untrusted_run_or_original_inputs(self):
        self.interrupt()
        for key, value in [
            ('path', 'other/release.yml@refs/heads/main'),
            ('head_branch', 'dev'),
            ('event', 'push'),
            ('head_sha', 'f' * 40),
            ('status', 'running'),
            ('run_attempt', 0),
        ]:
            with (
                self.subTest(key=key),
                patch.dict(self.api.run, {key: value}),
                self.assertRaises(RuntimeError),
            ):
                self.execute(context(2))
        with (
            patch.dict(
                self.api.evidence['context'], {'release_inputs': {'source_branch': 'main', 'source_sha': SHA}}
            ),
            self.assertRaises(RuntimeError),
        ):
            self.execute(context(2))
        with patch.object(self.api, 'group', 'unrelated'), self.assertRaises(RuntimeError):
            self.execute(context(2))
        self.api.time = '2026-12-19T00:01:00Z'
        with self.assertRaises(RuntimeError):
            self.execute(context(2))
        self.assertFalse(self.api.deleted)
        self.assertEqual(self.api.builds, 1)

    def test_attachment_route_must_match_version_or_uuid(self):
        self.interrupt()
        asset = self.api.item['assets'][0]
        for bad in (
            f'{release.WEB}/releases/download/other/{asset["name"]}',
            'https://git.134333.xyz/attachments/' + str(uuid.uuid4()),
        ):
            with patch.dict(asset, {'browser_download_url': bad}), self.assertRaises(RuntimeError):
                self.execute(context(2))
        self.assertFalse(self.api.deleted)

    def test_invalid_proof_never_rebuilds(self):
        self.execute()
        self.api.assets[sync.COMPLETE] = b'{}'
        with self.assertRaises((RuntimeError, KeyError)):
            self.execute(context(2))
        self.assertEqual((self.api.builds, self.api.deleted), (1, []))

    def test_dev_reuse_does_not_promote(self):
        self.execute(context(branch='dev'))
        self.execute(context(2))
        self.assertEqual(len(self.registry.writes), 3)
        self.assertEqual(self.api.builds, 1)

    def test_unknown_latest_or_version_stops_before_writes(self):
        for tag in ('latest', TAG, TAG + '-arm64'):
            with (
                patch.dict(self.registry.data, {release.IMAGE + ':' + tag: b'foreign'}),
                self.assertRaises(RuntimeError),
            ):
                self.execute()
        self.assertEqual(self.api.builds, 0)
        self.assertFalse(self.api.deleted)

    def test_schema_four_completed_and_unknown_schema(self):
        self.execute()
        build = json.loads(self.api.assets[sync.BUILD])
        del build['image']['architecture_tags']
        with self.assertRaises((KeyError, RuntimeError)):
            release.validate_build(build, TAG)
        build['schema'] = 4
        self.api.assets[sync.BUILD] = json.dumps(build).encode()
        proof = json.loads(self.api.assets[sync.COMPLETE])
        proof['build_sha256'] = digest(self.api.assets[sync.BUILD])
        self.api.assets[sync.COMPLETE] = json.dumps(proof).encode()
        self.execute(context(2))
        self.assertEqual(self.api.builds, 1)
        build['schema'] = 6
        with self.assertRaises(RuntimeError):
            release.validate_build(build, TAG)


class ControlTests(unittest.TestCase):
    def test_inputs_and_ancestry(self):
        resolver = release.resolver
        for branch, sha in [('../bad', ''), ('main', 'abc'), ('-opt', ''), ('main', 'A' * 40)]:
            with self.assertRaises(ValueError):
                resolver.normalize_inputs({'source_branch': branch, 'source_sha': sha})
        env = {
            'CONTROL_REF': 'refs/heads/main',
            'CONTROL_SHA': SHA,
            'CI_RUN_ID': '1',
            'GITEA_RELEASE_TOKEN': 'synthetic',
            'SOURCE_BRANCH': 'feature/fix',
            'SOURCE_SHA': '',
        }
        responses = [
            {'commit': {'id': SHA}},
            {'commit': {'committer': {'date': '2026-12-20T06:00:00+08:00'}}},
        ]
        with patch.dict(os.environ, env), patch.object(resolver, 'request', side_effect=responses) as api:
            value = resolver.resolve()
            self.assertEqual(value['version'], TAG)
            self.assertTrue(api.call_args_list[0].args[0].endswith('feature%2Ffix'))
        with self.assertRaises(ValueError):
            resolver.verify_ancestry('f' * 40, SHA)

    def test_real_git_freeze_baseline_and_rewrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / 'source'
            runtime = sync.Runtime(root)

            def git(*args):
                return subprocess.check_output(
                    [
                        'git',
                        '-c',
                        'user.name=Test',
                        '-c',
                        'user.email=test@example.invalid',
                        '-C',
                        repo,
                        *args,
                    ],
                    text=True,
                    stderr=subprocess.PIPE,
                ).strip()

            repo.mkdir()
            git('init', '-b', 'main')
            git('commit', '--allow-empty', '-m', 'init')
            base = git('rev-parse', 'HEAD')
            git('switch', '-c', 'feature/sub')
            git('commit', '--allow-empty', '-m', 'feat: Hello')
            sha = git('rev-parse', 'HEAD')
            date = dt.datetime.fromtimestamp(int(git('show', '-s', '--format=%ct')), dt.UTC)
            tag = date.strftime('%Y%m%d') + '-' + sha[:8]
            ctx = {
                'source_branch': 'feature/sub',
                'source_sha': sha,
                'source_branch_head': sha,
                'control_sha': base,
                'version': tag,
            }
            git('commit', '--allow-empty', '-m', 'fix: later')
            with patch.object(sync, 'GITEA_GIT', str(repo)), patch.object(sync, 'run', runtime.run):
                history = release.History(root / 'snapshot', ctx)
                record = SimpleNamespace(sha=base, source_branch='feature/sub', published=1, tag='previous')
                self.assertEqual(history.notes(ctx, []), (None, 'init'))
                previous, body = history.notes(ctx, [record])
                self.assertEqual(previous, 'previous')
                self.assertIn('feat: Hello', body)
                self.assertNotIn('later', body)
                with patch.object(sync, 'GITEA_GIT', release.WEB + '.git'):
                    converted = sync.github_release_body(body, tag)
                self.assertIn('https://github.com/eezd/NewsLens/compare/previous...', converted)
                self.assertIn('https://github.com/eezd/NewsLens/commit/' + sha, converted)
                self.assertNotIn('git.134333.xyz', converted)
                git('switch', 'main')
                git('branch', '-f', 'feature/sub', base)
                with self.assertRaises(RuntimeError):
                    history.refresh(ctx)
                git('branch', '-D', 'feature/sub')
                with self.assertRaises(RuntimeError):
                    history.refresh(ctx)

    def test_tag_api_finishes_before_draft_and_existing_tag_is_reused(self):
        history = object.__new__(release.History)
        api = SimpleNamespace(json=lambda *a, **kw: None)
        with (
            patch.object(history, 'commit', side_effect=[None, SHA, SHA, SHA, 'f' * 40]),
            patch.object(history, 'git') as git,
            patch.object(api, 'json', return_value={'name': TAG, 'commit': {'sha': SHA}}) as request,
        ):
            history.ensure_tag(api, TAG, SHA)
            history.ensure_tag(api, TAG, SHA)
            with self.assertRaises(RuntimeError):
                history.ensure_tag(api, TAG, SHA)
            request.assert_called_once_with(
                '/tags', '创建版本 TAG', method='POST', payload={'tag_name': TAG, 'target': SHA}
            )
            self.assertEqual([call.args[0] for call in git.call_args_list], ['fetch', 'fetch'])

    def test_candidate_artifacts(self):
        names = [candidate.archive_name(TAG, p) for p in candidate.PLATFORMS] + [sync.BUILD, sync.SUMS]
        for mode in ('ok', 'oversize', 'link', 'extra', 'path', 'empty'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder:
                buf = io.BytesIO()
                with tarfile.open(fileobj=buf, mode='w') as tar:
                    for name in names:
                        member = tarfile.TarInfo('downloads/' + name)
                        member.size = 8
                        if name == sync.BUILD:
                            if mode == 'oversize':
                                member.size = 9
                            if mode == 'empty':
                                member.size = 0
                            if mode == 'link':
                                member.type = tarfile.SYMTYPE
                            if mode == 'extra':
                                member.name = 'downloads/other'
                            if mode == 'path':
                                member.name = '../build.json'
                        tar.addfile(member, io.BytesIO(b'123456789'))
                buf.seek(0)
                process = SimpleNamespace(stdout=buf, wait=lambda: 0, poll=lambda: 0)
                with (
                    patch.object(candidate.subprocess, 'Popen', return_value=process),
                    patch.object(candidate, 'ARTIFACT_MAX_BYTES', '8'),
                ):
                    if mode == 'ok':
                        candidate.receive_artifacts('test', TAG, folder)
                        self.assertEqual(len(list(Path(folder).iterdir())), 8)
                    else:
                        with self.assertRaises(ValueError):
                            candidate.receive_artifacts('test', TAG, folder)

    def test_container_transfer_and_cleanup_on_failure(self):
        def archive(repo, sha, path, **kwargs):
            with tarfile.open(path, 'w') as tar:
                for name in (
                    'deploy/Dockerfile.release-candidate',
                    'backend/pyproject.toml',
                    'backend/uv.lock',
                    'web/package.json',
                    'web/pnpm-lock.yaml',
                    'web/pnpm-workspace.yaml',
                ):
                    tar.addfile(tarfile.TarInfo(name))

        for fails in (True, False):
            with (
                patch.dict(
                    os.environ, {'CI_RUN_ID': '55', 'CI_RUN_ATTEMPT': '2', 'GITEA_RELEASE_TOKEN': 'synthetic'}
                ),
                patch.object(candidate, 'export_tree', archive),
                patch.object(candidate, 'ensure_builder', return_value='builder'),
                patch.object(candidate, 'run', return_value='0') as run,
                patch.object(candidate, 'copy_tree') as cp,
                patch.object(candidate, 'receive_artifacts') as receive,
            ):
                if fails:
                    cp.side_effect = RuntimeError('copy')
                    with self.assertRaises(RuntimeError):
                        candidate.build_packages('a', 'b', SHA, SHA, TAG, 'out')
                    receive.assert_not_called()
                else:
                    candidate.build_packages('a', 'b', SHA, SHA, TAG, 'out')
                    self.assertEqual([call.args[2] for call in cp.call_args_list], ['/work', '/control'])
                    receive.assert_called_once()
                create = run.call_args_list[1].args
                self.assertIn('--network=none', create)
                self.assertIn('10001:10001', create)
                self.assertNotIn('synthetic', ' '.join(create))
                self.assertFalse(set(create) & {'-v', '--privileged', '--mount', '--pid'})
                self.assertEqual(
                    run.call_args.args, ('docker', 'rm', '-fv', 'newslens-release-55-2-candidate')
                )

    def test_authentication_is_explicit_and_cleanup_is_scoped(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runtime = sync.Runtime(root)
            runtime.configure_git('fixture', None, 'synthetic', None)
            self.assertNotIn('github.com', runtime.config.read_text())
            self.assertIn(sync.GITEA_GIT, runtime.config.read_text())
            self.assertNotIn('synthetic', runtime.config.read_text())
            self.assertEqual((root / 'source.credentials').stat().st_mode & 0o777, 0o600)
            self.assertFalse((root / 'destination.credentials').exists())
        with (
            patch.dict(os.environ, {'CI_RUN_ID': '55', 'CI_RUN_ATTEMPT': '2'}),
            patch.object(candidate, 'run', return_value='') as run,
        ):
            candidate.cleanup()
            candidate.cleanup()
            for call in run.call_args_list:
                self.assertNotIn('prune', call.args)
                if '--filter' in call.args:
                    self.assertIn('release-55-2', call.args[-1])

    def test_latest_uses_ancestors_not_date(self):
        history = SimpleNamespace(
            heads={'refs/heads/main': 'new'}, ancestor=lambda a, b: a == b or (a, b) == ('old', 'new')
        )
        old = SimpleNamespace(sha='old', source_branch='main', tag='20991231-eeeeeeee')
        new = SimpleNamespace(sha='new', source_branch='main', tag='20260101-aaaaaaaa')
        dev = SimpleNamespace(sha='dev', source_branch='dev')
        self.assertIs(sync.select_latest([new, dev, old], history), new)
        old.sha = 'diverged'
        with self.assertRaises(RuntimeError):
            sync.select_latest([new, old], history)

    def test_chunked_registry_upload(self):
        data = b'0123456789'
        expected = 'sha256:' + digest(data)
        root = 'https://git.134333.xyz/v2'
        uploads = root + '/eezd/newslens/blobs/uploads/'
        with tempfile.TemporaryDirectory() as tmp, patch.object(release, 'CHUNK_BYTES', 4):
            blob = Path(tmp) / 'layer'
            blob.write_bytes(data)
            auth = Path(tmp) / 'auth.json'
            auth.write_text(json.dumps({'auths': {'git.134333.xyz': {'auth': 'fixture'}}}))
            for fault in ('none', 'range', 'digest', 'session'):
                calls = []

                def handle(request, timeout, calls=calls, fault=fault):
                    target = request.full_url
                    method = request.get_method()
                    calls.append(method)
                    response = Response()
                    response.headers = {}
                    if method == 'GET':
                        self.assertEqual(
                            target,
                            root
                            + '/token?service=container_registry&scope=repository%3Aeezd%2Fnewslens%3Apull%2Cpush',
                        )
                        self.assertEqual(request.get_header('Authorization'), 'Basic fixture')
                        return Response(b'{"token":"temp"}')
                    self.assertEqual(request.get_header('Authorization'), 'Bearer temp')
                    if method == 'POST':
                        self.assertEqual(target, uploads)
                        response.status = 202
                        response.headers['Docker-Upload-UUID'] = (
                            '../bad' if fault == 'session' else 'upload-1'
                        )
                    elif method == 'PATCH':
                        self.assertEqual(target, uploads + 'upload-1')
                        start = (calls.count('PATCH') - 1) * 4
                        end = min(start + 4, len(data)) - 1
                        self.assertEqual(request.get_header('Content-range'), f'{start}-{end}')
                        self.assertEqual(request.data, data[start : end + 1])
                        response.status = 202
                        response.headers['Range'] = '0-0' if fault == 'range' else f'0-{end}'
                    else:
                        self.assertEqual(method, 'PUT')
                        self.assertEqual(target, uploads + 'upload-1?digest=' + expected)
                        response.status = 201
                        response.headers['Docker-Content-Digest'] = 'wrong' if fault == 'digest' else expected
                    return response

                with (
                    self.subTest(fault=fault),
                    patch('urllib.request.OpenerDirector.open', side_effect=handle),
                ):
                    if fault == 'none':
                        release.upload_layer(blob, expected, auth)
                        self.assertEqual(calls, ['GET', 'POST', 'PATCH', 'PATCH', 'PATCH', 'PUT'])
                    else:
                        with self.assertRaises(RuntimeError):
                            release.upload_layer(blob, expected, auth)
                        self.assertEqual(len(calls), {'range': 3, 'digest': 6, 'session': 2}[fault])

    def test_layer_preload_before_skopeo(self):
        registry = Registry()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(release, 'CHUNK_BYTES', 4),
            patch.object(sync, 'run', registry.run),
            patch.object(release, 'upload_layer') as preload,
        ):
            folder = Path(tmp)
            blobs = folder / 'oci/blobs/sha256'
            blobs.mkdir(parents=True)
            data = b'12345'
            large = blobs / digest(data)
            large.write_bytes(data)
            layers = [
                {'size': 4, 'digest': 'sha256:' + digest(b'1234')},
                {'size': 5, 'digest': 'sha256:' + digest(data)},
            ]
            for value in registry.image['platforms'].values():
                (blobs / value[7:]).write_text(json.dumps({'layers': layers}))
            preload.side_effect = lambda *args: self.assertFalse(registry.writes)
            release.publish_image(registry.image, folder, 'test-auth')
            preload.assert_called_once_with(large, 'sha256:' + digest(data), 'test-auth')

    def test_image_error_exposes_stage_only(self):
        log = (
            '#18 [linux/amd64 stage-1  5/11] RUN test\n'
            '#18 error while loading shared libraries: libatomic.so.1\n'
            '#18 ERROR: secret-fixture\n'
        )
        failure = subprocess.CalledProcessError(1, ['docker'], stderr=log)
        with patch.object(candidate, 'run', side_effect=failure), self.assertRaises(RuntimeError) as caught:
            release.release_build.build_image(candidate, 'fixture')
        self.assertIn('linux/amd64 stage-1  5/11', str(caught.exception))
        self.assertIn('缺少动态链接库', str(caught.exception))
        self.assertNotIn('secret-fixture', str(caught.exception))

    def test_workflow(self):
        import yaml

        workflows = []
        for filename in ('sync-github.yml', 'release.yml'):
            text = (ROOT / '.gitea/workflows' / filename).read_text()
            data = yaml.load(text, Loader=yaml.BaseLoader)
            self.assertEqual(list(data['on']), ['workflow_dispatch'])
            self.assertEqual(
                data['concurrency'], {'group': 'newslens-delivery', 'cancel-in-progress': 'false'}
            )
            self.assertIn("gitea.ref == 'refs/heads/main'", text)
            self.assertIn('fetch-depth: 0', text)
            workflows.append(text)
        self.assertNotIn('MIRROR_TOKEN', workflows[-1])
        self.assertIn('secrets.RELEASE_TOKEN', workflows[-1])


if __name__ == '__main__':
    unittest.main()
