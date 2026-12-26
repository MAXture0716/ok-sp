"""在全新进程中核对结果页任务替身，避免测试发现顺序影响模块缓存。"""
from importlib import import_module
from importlib.machinery import SourceFileLoader
from pathlib import Path
import subprocess
import sys
from types import ModuleType
import unittest
from unittest.mock import patch


def _check_fixture():
    from src import tasks
    from tests.test_daily_result_view import load_task

    keys = ('ok', 'ok.ui.qt.kit', 'ok.task.exceptions', 'src.tasks.BaseSPTask')
    missing = object()
    check = unittest.TestCase()
    real_exec = SourceFileLoader.exec_module

    def fail_after_import(loader, module):
        real_exec(loader, module)
        if module.__name__ == 'test_daily_result_view_entry':
            raise RuntimeError('模拟入口加载失败')

    for present, attribute in ((False, False), (True, True), (False, True), (True, False)):
        if present:
            for key in keys:
                sys.modules[key] = ModuleType(key)
        else:
            for key in keys:
                sys.modules.pop(key, None)
        if attribute:
            tasks.BaseSPTask = sys.modules.get('src.tasks.BaseSPTask', ModuleType('previous_base'))
        else:
            vars(tasks).pop('BaseSPTask', None)
        before = {key: sys.modules.get(key, missing) for key in keys}
        parent = getattr(tasks, 'BaseSPTask', missing)
        for fail in (False, True):
            if fail:
                with patch.object(SourceFileLoader, 'exec_module', fail_after_import):
                    with check.assertRaisesRegex(RuntimeError, '模拟入口加载失败'):
                        load_task()
            else:
                load_task()
            for key, value in before.items():
                check.assertIs(sys.modules.get(key, missing), value, key)
            check.assertIs(getattr(tasks, 'BaseSPTask', missing), parent)
            # 任务入口正常导入的模块必须留在缓存中，按全路径重取仍是同一个对象。
            from src.daily_flow import extras
            check.assertIs(extras, import_module('src.daily_flow.extras'))


class DailyResultIsolationTests(unittest.TestCase):
    def test_task_loader_restores_only_fixture_modules(self):
        code = 'from tests.test_daily_result_isolation import _check_fixture; _check_fixture()'
        result = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', code],
                                cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
