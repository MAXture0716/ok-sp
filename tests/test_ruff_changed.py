"""PR 增量检查。使用临时 Git 仓库，助手环境无需安装 Ruff。"""

import io
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from tools import pr_recheck, ruff_changed as check


class OutputTests(unittest.TestCase):
    def test_annotation_escapes_path_and_message(self):
        log = io.StringIO()
        with patch.dict(os.environ, {'GITHUB_ACTIONS': 'true'}), redirect_stdout(log):
            check.report(
                'src/a,:%\nb.py',
                {
                    'location': {'row': 7, 'column': 4},
                    'code': 'F821',
                    'message': 'example\r\n::notice::1%',
                },
            )
        self.assertEqual(
            log.getvalue(), '::error file=src/a%2C%3A%25%0Ab.py,line=7,col=4::F821 example%0D%0A::notice::1%25\n'
        )

    def test_ruff_execution_failure_is_not_a_clean_result(self):
        with (
            patch.object(check, 'git', return_value=b''),
            patch.object(check.subprocess, 'run', return_value=subprocess.CompletedProcess([], 2, b'[]')),
            self.assertRaises(subprocess.CalledProcessError),
        ):
            check.lint('a.py', 'hash')


@unittest.skipUnless(shutil.which('git'), '需要 Git')
class ChangedLinesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        shutil.copyfile(check.ROOT / 'ruff.toml', self.root / 'ruff.toml')
        self.enterContext(patch.object(check, 'ROOT', self.root))
        self.enterContext(patch.dict(os.environ, {'GITHUB_ACTIONS': 'false', 'GIT_CONFIG_GLOBAL': os.devnull}))
        for key in pr_recheck.REDIRECT_ENV:
            os.environ.pop(key, None)
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.email', 'lint@example.invalid')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'core.autocrlf', 'false')
        self.save('旧 文件.py', 'import os\nprint(missing)\nold = 1\nstay = 0\nlast = 3\n')
        self.save('delete.py', 'import os\nprint(os)\n')
        self.save('other.txt', 'print(undefined)\n')
        self.git('commit', '-qm', 'base')

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root, stderr=subprocess.PIPE)

    def save(self, path, content):
        (self.root / path).write_text(content, encoding='utf-8', newline='\n')
        self.git('add', '--', path)

    def test_disjoint_hunks_and_new_python_files(self):
        self.save('旧 文件.py', 'import os\nprint(missing)\nnew = 1\nstay = 0\nlast = 4\nvalue = 5\n')
        self.save('new file.pyi', 'x: int\n')
        self.save('new.pyw', 'print(5)\n')
        self.save('notes.md', 'hello\n')
        result = {path: spans for path, _, spans in check.changes(None)}
        self.assertEqual(
            result,
            {
                '旧 文件.py': [range(3, 4), range(5, 7)],
                'new file.pyi': None,
                'new.pyw': None,
            },
        )

    def test_rename_delete_and_mode_only_do_not_invoke_ruff(self):
        self.git('mv', '旧 文件.py', 'moved.py')
        self.save('delete.py', 'import os\n')
        self.save('README.md', 'hello\n')
        with patch.object(check, 'lint') as lint, redirect_stdout(io.StringIO()):
            self.assertEqual(check.check(None), 0)
            lint.assert_not_called()
        self.git('commit', '-qm', 'rename')
        self.git('rm', '-q', 'delete.py')
        self.git('update-index', '--chmod=+x', 'moved.py')
        self.assertEqual(list(check.changes(None)), [])

    def test_rename_with_edits_and_change_to_python(self):
        self.git('mv', '旧 文件.py', 'moved.py')
        self.save('moved.py', 'import os\nprint(missing)\nold = 1\nstay = 0\nlast = 6\n')
        self.git('mv', 'other.txt', 'new.py')
        result = {path: spans for path, _, spans in check.changes(None)}
        self.assertEqual(result, {'moved.py': [range(5, 6)], 'new.py': None})

    def test_docs_only_or_missing_base(self):
        self.save('docs.md', 'text\n')
        with patch.object(check, 'lint') as lint, redirect_stdout(io.StringIO()):
            self.assertEqual(check.check(None), 0)
            with patch.object(check, 'git', side_effect=subprocess.CalledProcessError(128, 'git')):
                with self.assertRaises(subprocess.CalledProcessError):
                    check.check('missing')
            lint.assert_not_called()

    def test_all_pr_commits_and_no_changes_from_base(self):
        self.git('switch', '-qc', 'feature')
        self.save('one.py', 'a = 1\n')
        self.git('commit', '-qm', 'first')
        self.save('two.py', 'b = 2\n')
        self.git('commit', '-qm', 'second')
        self.git('switch', '-q', 'main')
        self.save('base.py', 'print(unrelated)\n')
        self.git('commit', '-qm', 'base advanced')
        self.git('merge', '--no-ff', '-qm', 'test merge', 'feature')
        self.assertEqual([p for p, _, _ in check.changes('HEAD^1')], ['one.py', 'two.py'])

    @unittest.skipUnless(find_spec('ruff'), '在独立 Ruff 作业中跑真实检查')
    def test_lint_only_changed_lines_of_staged_blobs(self):
        self.save('旧 文件.py', 'import os\nprint(missing)\nprint(os.name)\nstay = 0\nlast = bad\n')
        self.save('new.py', 'import sys\n')
        (self.root / 'new.py').write_text('print(1)\n', encoding='utf-8')
        log = io.StringIO()
        with redirect_stdout(log):
            self.assertEqual(check.check(None), 1)
        self.assertIn('旧 文件.py:5:8: F821', log.getvalue())
        self.assertNotIn('missing', log.getvalue())
        self.assertIn('new.py:1:8: F401', log.getvalue())
        self.assertEqual(log.getvalue().count('F821'), 1)
        self.git('add', 'new.py')
        self.save('旧 文件.py', 'import os\nprint(missing)\nprint(os.name)\nstay = 0\nlast = 3\n')
        with redirect_stdout(io.StringIO()):
            self.assertEqual(check.check(None), 0)


if __name__ == '__main__':
    unittest.main()
