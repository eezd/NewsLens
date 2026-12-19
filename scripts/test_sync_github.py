"""离线验证 NewsLens 双分支同步及发布说明转换，不使用真实凭据。"""

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch


SCRIPT = Path(__file__).with_name('sync-github.py')
SPEC = importlib.util.spec_from_file_location('sync_github', SCRIPT)
sync = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sync)
SOURCE = 'https://git.134333.xyz/eezd/NewsLens'
TARGET = 'https://github.com/eezd/NewsLens'
TAG = '20261219-de20871f'


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.runtime = sync.Runtime(self.root)
        self.enterContext(patch.object(sync, 'run', self.runtime.run))
        self.enterContext(patch.object(sync, 'BRANCHES', json.loads(sync.BRANCHES_JSON)))

    def git(self, *args):
        return self.runtime.run(
            ['git', '-c', 'user.name=Fixture', '-c', 'user.email=test@example.invalid', *args],
            '构造临时仓库',
        ).stdout.decode().strip()

    def test_manual_workflow(self):
        workflow = (SCRIPT.parents[1] / '.gitea/workflows/sync-github.yml').read_text()
        self.assertIn('\non:\n  workflow_dispatch:\n\nconcurrency:', workflow)
        self.assertIn('group: newslens-delivery', workflow)
        self.assertIn('cancel-in-progress: false', workflow)
        self.assertIn("gitea.ref == 'refs/heads/main'", workflow)
        self.assertIn('ref: ${{ gitea.sha }}', workflow)
        self.assertIn('fetch-depth: 0', workflow)
        self.assertIn('persist-credentials: false', workflow)
        self.assertIn('GITEA_TOKEN: ${{ secrets.RELEASE_TOKEN }}', workflow)
        self.assertIn('GITHUB_TOKEN: ${{ secrets.MIRROR_TOKEN }}', workflow)
        self.assertEqual(sync.GITEA_GIT, SOURCE + '.git')
        self.assertEqual(sync.GITHUB_GIT, TARGET + '.git')
        self.assertEqual(sync.BRANCHES, ['main', 'dev'])

    def test_release_body_and_conflicts(self):
        target = 'https://github.com/example-org/renamed'
        def notes(url):
            return (f'[提交]({url}/commit/1234567)\n<{url}/compare/abc...def?diff=split#files>\n'
                    f'{url}/releases/download/{TAG}/NewsLens.zip\n{url}。\n'
                    f'{SOURCE}-tools/commit/abc {SOURCE}.docs https://example.org/?url={SOURCE}/commit/abc')

        with patch.object(sync, 'GITHUB_GIT', target + '.git'):
            body = sync.github_release_body(notes(SOURCE), TAG)
            self.assertEqual(body, notes(target))
            self.assertEqual(sync.github_release_body(body, TAG), body)
            long = sync.github_release_body(f'{SOURCE}/commit/abc\n' * 4000, TAG)
            self.assertLessEqual(len(long), 125_000)
            self.assertIn(f'{target}/commits/{TAG}', long)
            self.assertNotIn(SOURCE, long)
        version = sync.Version.__new__(sync.Version)
        version.tag, version.title, version.target_body = TAG, TAG, body
        release = dict(tag_name=TAG, name=TAG, body=body.replace('\n', '\r\n'), draft=True, prerelease=False)
        version.check_release(release)
        with self.assertRaisesRegex(RuntimeError, '正文冲突'):
            version.check_release({**release, 'body': notes(SOURCE)})

    def test_draft_post_uses_github_links_before_upload(self):
        version = sync.Version.__new__(sync.Version)
        version.tag = version.title = TAG
        version.sha = 'de20871f' + '0' * 32
        version.target = None
        version.body = f'[compare]({SOURCE}/compare/base...{version.sha})'
        version.target_body = sync.github_release_body(version.body, TAG)
        version.hashes = {}
        version.asset_ids = {}
        target = Mock()
        target.pages.return_value = []
        # 模拟创建请求在传输层中断，只检查发出的草稿，绝不自动重发。
        target.json.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            version.sync(target)
        target.json.assert_called_once()
        call = target.json.call_args
        self.assertEqual(call.args[0], '/releases')
        self.assertEqual(call.kwargs['method'], 'POST')
        self.assertTrue(call.kwargs['payload']['draft'])
        self.assertEqual(call.kwargs['payload']['body'], f'[compare]({TARGET}/compare/base...{version.sha})')
        self.assertIn(SOURCE, version.body)

    def test_two_branches_source_links_and_noop_rerun(self):
        self.git('init', '-q', '-b', 'main', 'source')
        self.git('init', '-q', '--bare', '-b', 'main', 'destination')
        self.git('init', '-q', '--bare', 'origin.git')
        folder = self.root / 'source' / 'docs'
        folder.mkdir()
        (folder / 'index.md').write_text('NewsLens')
        self.git('-C', 'source', 'add', 'docs/index.md')
        self.git('-C', 'source', 'commit', '-qm', 'base')
        main = self.git('-C', 'source', 'rev-parse', 'HEAD')
        self.git('-C', 'source', 'branch', 'other')
        self.git('-C', 'source', 'switch', '-qc', 'dev')
        self.git('-C', 'source', 'commit', '--allow-empty', '-qm', 'development')
        dev = self.git('-C', 'source', 'rev-parse', 'HEAD')
        self.git('-C', 'source', 'push', '-q', '../origin.git', '--all')
        with patch.object(sync, 'GITEA_GIT', str(self.root / 'origin.git')), \
                patch.object(sync, 'GITHUB_GIT', str(self.root / 'destination')):
            snapshot = sync.Snapshot(self.root / 'snapshot')
        notes = (f'{SOURCE}/src/branch/main/docs/index.md#L1\n'
                 f'{SOURCE}/src/branch/dev/docs\n{SOURCE}/src/commit/{main}/docs/index.md')
        self.assertEqual(sync.github_release_body(notes, TAG, snapshot),
                         f'{TARGET}/blob/main/docs/index.md#L1\n{TARGET}/tree/dev/docs\n'
                         f'{TARGET}/blob/{main}/docs/index.md')
        expected = {'refs/heads/main': main, 'refs/heads/dev': dev}
        self.assertEqual(snapshot.heads, expected)
        source, target = Mock(), Mock()
        source.pages.return_value = target.pages.return_value = []
        source.json.return_value = dict(permissions={'push': True})
        target.json.side_effect = lambda path, phase: ({'enabled': False} if path else
            dict(full_name='eezd/NewsLens', private=False, archived=False, permissions={'push': True}))
        with patch.object(sync, 'Snapshot', return_value=snapshot), \
                patch.object(sync, 'latest_digest', return_value=None), \
                patch.object(snapshot, 'git', wraps=snapshot.git) as git:
            sync.sync(self.root, source, target, 'unused')
            self.assertEqual(snapshot.target(), expected)
            git.reset_mock()
            sync.sync(self.root, source, target, 'unused')
            self.assertFalse(any(c.args[0] == 'push' for c in git.call_args_list))
            with self.assertRaisesRegex(RuntimeError, '分叉'):
                snapshot.changes(expected, {'refs/heads/main': dev})


if __name__ == '__main__':
    unittest.main()
