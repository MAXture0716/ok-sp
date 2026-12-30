"""在临时仓库检查发布标签与测试图片的隔离，不请求网络。"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import pr_recheck, test_images, verify_release

FIXTURE = 'tests/fixtures/vine/counts_1.png'
CLASSIC = 'tests/classic/ring.jpg'
ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which('git'), '需要 Git')
class ReleaseImageTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root).decode().strip()

    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'GIT_CONFIG_GLOBAL': os.devnull}))
        for key in pr_recheck.REDIRECT_ENV:
            os.environ.pop(key, None)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.git('init', '-q')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('config', 'core.autocrlf', 'false')
        for path, data in [
            (test_images.INDEX, b'{}\n'),
            (FIXTURE, b'vine'),
            (CLASSIC, b'classic'),
            ('tests/fixtures/run.py', b'# test\n'),
            ('assets/ok-sp.png', b'icon'),
        ]:
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        self.git('add', '.')
        self.git('commit', '-qm', 'base')
        self.base = self.git('rev-parse', 'HEAD')

    def test_tag_omits_only_test_images_and_approval_reproduces_it(self):
        test_images.stage(self.root)
        self.assertEqual(
            self.git('ls-files').splitlines(), ['assets/ok-sp.png', 'tests/fixtures/run.py', test_images.INDEX]
        )
        self.assertEqual((self.root / FIXTURE).read_bytes(), b'vine')
        self.git('commit', '-qm', 'release')
        tag = self.git('rev-parse', 'HEAD')
        with tempfile.TemporaryDirectory() as temp:
            checkout = Path(temp) / 'checkout'
            self.git('clone', '-q', '--no-local', str(self.root), str(checkout))
            self.assertFalse((checkout / FIXTURE).exists())
            test_images.restore(checkout.resolve())
            self.assertEqual((checkout / FIXTURE).read_bytes(), b'vine')
            self.assertEqual((checkout / CLASSIC).read_bytes(), b'classic')
        # 批准作业从原主线的干净检出重算，不能使用准备作业留下的未跟踪图片。
        approval = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / 'approval'
        self.git('clone', '-q', '--no-local', str(self.root), str(approval))
        self.root = approval
        self.git('switch', '-q', '--detach', self.base)
        test_images.stage(self.root)
        self.git('diff', '--quiet', tag, '--', '.')
        (self.root / test_images.INDEX).write_text('{}', encoding='utf-8')
        with self.assertRaises(subprocess.CalledProcessError):
            self.git('diff', '--quiet', tag, '--', '.')

    def test_mismatch_or_missing_fixture_fails_closed(self):
        test_images.stage(self.root)
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp).resolve()
            (folder / 'tools').mkdir()
            shutil.copyfile(self.root / test_images.INDEX, folder / test_images.INDEX)
            with self.assertRaisesRegex(ValueError, '本地测试图'):
                test_images.restore(folder)
            with patch.object(test_images, '_fetch', return_value=b'wrong'):
                with self.assertRaisesRegex(ValueError, '校验失败'):
                    test_images.restore(folder, fetch=True)
            self.assertFalse((folder / CLASSIC).exists())
            with patch.object(test_images, '_fetch', side_effect=lambda commit, name: (self.root / name).read_bytes()):
                test_images.restore(folder, fetch=True)
            (folder / FIXTURE).write_bytes(b'personal')
            with self.assertRaisesRegex(ValueError, '校验失败'):
                test_images.restore(folder, fetch=True)
            self.assertEqual((folder / FIXTURE).read_bytes(), b'personal')

    def test_rejects_untrusted_destinations_and_local_edits(self):
        (self.root / FIXTURE).write_bytes(b'modified')
        with self.assertRaisesRegex(ValueError, '不一致'):
            test_images.stage(self.root)
        self.assertIn(FIXTURE, self.git('ls-files').splitlines())
        for path in ('../x.png', 'tests/fixtures/../x.png', 'src/x.png', 'tests/fixtures/x.py'):
            entry = {'commit': self.base, 'sha256': 'f' * 64}
            (self.root / test_images.INDEX).write_text(json.dumps({path: entry}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '无效路径'):
                test_images.restore(self.root)

    def test_no_privacy_exception_and_images_only_restored_for_testing(self):
        for path in (FIXTURE, CLASSIC):
            self.assertTrue(verify_release.private_reason(verify_release.WORKING + path))
        jobs = ROOT / '.github/workflows'
        workflow = (jobs / 'release.yml').read_text(encoding='utf-8')
        build, rest = workflow.split('\n  parts:\n')
        tests, publish = rest.split('\n  publish:\n')
        self.assertNotIn('test_images.py restore', build + publish)
        self.assertLess(tests.index('python -m zipfile'), tests.index('test_images.py restore --fetch'))
        self.assertLess(tests.index('test_images.py restore --fetch'), tests.index('unittest.defaultTestLoader'))
        self.assertIn('test_images.py restore --fetch', (jobs / 'pr-tests.yml').read_text(encoding='utf-8'))
        self.assertIn('test_images.py stage', (jobs / 'prepare-release.yml').read_text(encoding='utf-8'))
