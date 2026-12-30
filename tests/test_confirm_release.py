"""只用临时 Git 历史和模拟 GitHub 响应。不会调用线上发布接口。"""
from contextlib import chdir
from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import confirm_release as cloud
from tools import prepare_release as release


VERSION = 'v1.0.2'
BRANCH = 'release/' + VERSION


def event(base, head):
    return {
        'action': 'submitted', 'repository': {'full_name': cloud.REPO}, 'sender': {'login': cloud.OWNER},
        'review': {'id': 7, 'state': 'approved', 'user': {'login': cloud.OWNER, 'type': 'User'}, 'commit_id': head},
        'pull_request': {
            'user': {'login': cloud.BOT}, 'state': 'open', 'draft': False, 'number': 42, 'mergeable': True,
            'body': f'<!-- ok-sp-cloud-release {VERSION} -->\n更新说明',
            'head': {'ref': BRANCH, 'sha': head, 'repo': {'full_name': cloud.REPO}},
            'base': {'ref': 'main', 'sha': base, 'repo': {'full_name': cloud.REPO}},
        },
    }


class ApprovalTests(unittest.TestCase):
    def test_only_owner_reviewing_the_generated_version_on_this_commit(self):
        for path, value in [
            ('action', 'edited'), ('review.state', 'commented'), ('review.user.login', 'visitor'),
            ('sender.login', 'github-actions[bot]'), ('review.commit_id', 'c' * 40),
            ('pull_request.user.login', 'visitor'), ('pull_request.head.repo.full_name', 'visitor/ok-sp'),
            ('pull_request.base.ref', 'dev'), ('pull_request.head.ref', 'release/v1.0.2-beta.1'),
            ('pull_request.body', ''), ('pull_request.draft', True), ('pull_request.state', 'closed'),
        ]:
            with self.subTest(path=path), patch.object(cloud, 'api') as api:
                current = obj = event('a' * 40, 'b' * 40)
                *parents, key = path.split('.')
                for parent in parents:
                    obj = obj[parent]
                obj[key] = value
                with self.assertRaises(ValueError):
                    cloud.confirm(current)
                api.assert_not_called()

    def test_api_writes_json_without_shell_interpolation(self):
        with patch.object(subprocess, 'check_output', return_value='{"merged":true}') as call:
            self.assertTrue(cloud.api('pulls/42/merge', 'PUT', commit_title='发布', sha='a' * 40)['merged'])
            self.assertEqual(json.loads(call.call_args.kwargs['input'])['commit_title'], '发布')
            self.assertEqual(call.call_args.args[0][:4], ['gh', 'api', '--method', 'PUT'])


@unittest.skipUnless(shutil.which('git'), '需要 Git')
class ConfirmTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(['git', *args], encoding='utf-8').strip()

    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.enterContext(chdir(tmp))
        self.git('init', '-q', '-b', 'main')
        for key, value in [('user.name', 'Example'), ('user.email', 'test@example.invalid'),
                           ('core.autocrlf', 'false'), ('commit.gpgsign', 'false')]:
            self.git('config', key, value)
        self.root = Path.cwd()
        Path('src').mkdir()
        Path('tools').mkdir()
        Path(release.CONFIG).write_bytes(b"\nVERSION = 'v1.0.1'\n")
        Path(release.STABLE_TAGS).write_bytes(b'# stable\nv1.0.1\n')
        prefix = 'https://github.com/Xicheng-Z/ok-sp/releases'
        Path('README.md').write_text(
            '  <img alt="v1.0.1 正式版" src="https://img.shields.io/badge/stable-v1.0.1-238636">\n'
            '### OK-SP v1.0.1 正式版\n'
            f'[下载 Windows x64 便携包]({prefix}/download/v1.0.1/ok-sp-win32-Windows-full-v1.0.1.zip)\n'
            f'[安装包与更新说明]({prefix}/tag/v1.0.1)\n', encoding='utf-8', newline='\n')
        Path('CHANGELOG.md').write_text('# 发布记录\n\n## v1.0.1\n\n- 上次说明\n', encoding='utf-8', newline='\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'initial')
        self.git('tag', 'v1.0.1')
        self.git('commit', '--allow-empty', '-qm', 'fix: hotel (#3)')
        self.base = self.git('rev-parse', 'HEAD')
        self.git('update-ref', release.MAIN, self.base)
        release.prepare(VERSION, self.root, write=True)
        notes = Path('CHANGELOG.md')
        notes.write_bytes(notes.read_bytes().replace(b'hotel', b'edited notes'))
        self.record_candidate()
        self.writes = []
        self.fault = None
        self.enterContext(patch.object(cloud, 'api', side_effect=self.github))

    def record_candidate(self):
        self.git('add', '.')
        self.git('commit', '-qm', 'version')
        self.head = self.git('rev-parse', 'HEAD')
        self.tree = self.git('rev-parse', 'HEAD^{tree}')
        self.git('update-ref', 'refs/remotes/origin/' + BRANCH, self.head)
        self.git('checkout', '-q', '--detach', self.base)
        self.event = event(self.base, self.head)

    def github(self, route, method='GET', **payload):
        if method != 'GET':
            self.writes.append((route, method, payload))
        if route.startswith('actions/workflows/pr-tests.yml/runs?'):
            self.assertIn('head_sha=' + self.head, route)
            return {'workflow_runs': [{
                'id': 123, 'head_repository': {'full_name': cloud.REPO}, 'head_branch': BRANCH,
                'head_sha': self.head, 'event': 'workflow_dispatch',
                'display_title': 'Release PR 42 @ ' + ('old' if self.fault == 'old_ci' else self.base),
                'conclusion': 'failure' if self.fault == 'failed_ci' else 'success',
            }]}
        if route == 'actions/runs/123/jobs':
            names = [f'Windows 离线测试（第 {i} 组）' for i in range(1, 6)] + ['Windows x64 / Python 3.12']
            if self.fault == 'missing_group':
                names.pop(0)
            return {'jobs': [{'name': n, 'conclusion': 'success'} for n in names]}
        if route == 'pulls/42/reviews/7':
            return dict(self.event['review'], state='DISMISSED' if self.fault == 'dismissed' else 'APPROVED')
        if route == 'pulls/42':
            pr = deepcopy(self.event['pull_request'])
            if self.fault == 'changed':
                pr['head']['sha'] = 'f' * 40
            return pr
        if route == 'git/ref/heads/main':
            return {'object': {'sha': 'moved' if self.fault == 'moved' else self.base}}
        if route == 'pulls/42/merge':
            self.assertEqual(payload['sha'], self.head)
            self.assertEqual(payload['merge_method'], 'squash')
            return {'merged': self.fault != 'blocked', 'sha': 'd' * 40}
        if route == 'git/commits/' + 'd' * 40:
            return {'parents': [{'sha': 'moved' if self.fault == 'race' else self.base}],
                    'tree': {'sha': 'different' if self.fault == 'tree' else self.tree}}
        if route == 'git/refs':
            return {'object': {'sha': payload['sha']}}
        self.fail(route)

    def test_manual_notes_and_approved_commit_only(self):
        self.assertEqual(cloud.confirm(self.event), (VERSION, 'd' * 40))
        self.assertEqual(len(self.writes), 2)
        self.assertEqual(self.writes[-1], ('git/refs', 'POST', {'ref': 'refs/tags/' + VERSION, 'sha': 'd' * 40}))

    def test_stale_approval_wrong_ci_or_race(self):
        for fault in ('changed', 'dismissed', 'old_ci', 'failed_ci', 'missing_group', 'moved',
                      'blocked', 'tree', 'race'):
            self.fault = fault
            self.writes.clear()
            self.git('restore', '--worktree', '.')
            with self.subTest(fault=fault), self.assertRaises(ValueError):
                cloud.confirm(self.event)
            self.assertEqual([r for r, _, _ in self.writes],
                             ['pulls/42/merge'] if fault in ('blocked', 'tree', 'race') else [])

    def test_no_extra_source_or_workflow_edits(self):
        self.git('checkout', '-q', '--detach', self.head)
        Path(release.CONFIG).write_bytes(Path(release.CONFIG).read_bytes() + b'EXTRA = True\n')
        self.record_candidate()
        with self.assertRaisesRegex(ValueError, '版本文件不符'):
            cloud.confirm(self.event)
        self.assertFalse(self.writes)

    def test_old_changelog_is_immutable(self):
        self.git('checkout', '-q', '--detach', self.head)
        Path('CHANGELOG.md').write_bytes(Path('CHANGELOG.md').read_bytes() + b'other\n')
        self.record_candidate()
        with self.assertRaises(ValueError):
            cloud.confirm(self.event)
        self.assertFalse(self.writes)
