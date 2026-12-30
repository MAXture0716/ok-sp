"""核对 Windows 检查的分组和汇总。"""
from fnmatch import fnmatch
from pathlib import Path
import re
from string import ascii_letters, digits
import unittest


TESTS = Path(__file__).resolve().parent
WORKFLOW = (TESTS.parent / '.github/workflows/pr-tests.yml').read_text(encoding='utf-8')
ARCHITECTURE = 'python -S -m unittest tests.test_architecture tests.test_import_cycles tests.test_architecture_entries -v'


class PrPartsTests(unittest.TestCase):
    def test_first_group_checks_architecture_before_install(self):
        parts = WORKFLOW.split('\n  offline:\n')[0]
        steps = re.split(r'^      - ', parts, flags=re.M)[1:]
        checks = [i for i, step in enumerate(steps) if f'        run: {ARCHITECTURE}' in step.splitlines()]
        self.assertEqual(len(checks), 1, '需要一个独立的无依赖架构检查步骤')
        check = checks[0]
        self.assertIn('        if: matrix.part == 1', steps[check].splitlines())
        self.assertNotIn('continue-on-error:', steps[check])
        self.assertTrue(any(step.startswith('uses: actions/setup-python@') for step in steps[:check]))
        installs = [i for i, step in enumerate(steps) if 'python -m pip install' in step]
        self.assertTrue(installs)
        self.assertLess(check, installs[0])

    def test_each_file_runs_in_exactly_one_group(self):
        self.assertEqual(re.findall(r'^ +- part: (\d+)$', WORKFLOW, re.M), ['1', '2', '3', '4', '5'])
        patterns = re.findall(r"^ +pattern: '([^']+)'$", WORKFLOW, re.M)
        self.assertEqual(len(patterns), 5)
        self.assertIn("python -X faulthandler -m unittest discover -s tests -p '${{ matrix.pattern }}' -v", WORKFLOW)
        names = {path.name for path in TESTS.glob('test*.py')}
        # 包括短文件名、尚未出现的首字母和后缀。
        chars = ascii_letters + digits + '_中'
        names.update(f'test_{a}{b}.py' for a in chars for b in chars)
        names.update(f'test_{a}.py' for a in chars)
        names.update(('test_.py', 'test_monthly_card.py'))
        for name in names:
            self.assertEqual(sum(fnmatch(name, p) for p in patterns), 1, name)

    def test_original_check_needs_every_group(self):
        parts, check = WORKFLOW.split('\n  offline:\n')
        self.assertIn('fail-fast: false\n', parts)
        self.assertIn('    name: Windows x64 / Python 3.12\n    needs: [parts, ruff]\n    if: always() && (', check)
        self.assertIn('test "${{ needs.parts.result }}" = success', check)
        self.assertIn('test "${{ needs.ruff.result }}" = success', check)

    def test_ruff_compares_the_same_merge_as_windows(self):
        parts, rest = WORKFLOW.split('\n  ruff:\n')
        lint = rest.split('\n  offline:\n')[0]
        ref = "ref: ${{ inputs.pr && format('refs/pull/{0}/merge', inputs.pr) || github.sha }}"
        self.assertIn(ref, parts)
        self.assertIn(ref, lint)
        self.assertIn('fetch-depth: 2', lint)
        self.assertIn('persist-credentials: false', lint)
        self.assertIn('git rev-parse --verify HEAD^2', lint)
        self.assertIn("git diff --quiet --diff-filter=AMRT HEAD^1 HEAD", lint)
        self.assertEqual(lint.count("if: steps.diff.outputs.python == 'true'"), 2)
        self.assertIn('--require-hashes -r tools/requirements-ruff.txt', lint)
        self.assertIn('python -I tools/ruff_changed.py --base HEAD^1', lint)
        self.assertNotIn('continue-on-error', lint)
        self.assertNotIn('--fix', lint)


if __name__ == '__main__':
    unittest.main()
