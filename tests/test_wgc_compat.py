"""复现 Win10 19045 在初始化时被清空 WGC 配置，不执行截图或输入。"""
import sys
from types import ModuleType
from unittest.mock import Mock, patch
import unittest

from src import wgc_compat


class WgcCompatibilityTests(unittest.TestCase):
    def modules(self, build):
        names = ('ok', 'ok.util', 'ok.util.window', 'ok.util.win32_window',
                 'ok.device.DeviceManager', 'ok.device.capture_methods.update',
                 'ok.device.capture_methods.browser')
        modules = {name: ModuleType(name) for name in names}
        backend = modules['ok.util.win32_window']
        backend.WINDOWS_BUILD_NUMBER = build
        backend.WGC_NO_BORDER_MIN_BUILD = 20348
        backend.logger = Mock()
        original = Mock(return_value=False)
        backend.windows_graphics_available = original
        modules['ok.util'].win32_window = backend
        for name in names:
            if name not in ('ok.util', 'ok.util.window'):
                modules[name].windows_graphics_available = original
        # 上游懒加载模块不缓存函数，未来导入应读取已替换的定义方。
        modules['ok.util.window'].__getattr__ = lambda name: getattr(backend, name)
        modules['ok.util.window'].WGC_NO_BORDER_MIN_BUILD = 20348
        self.enterContext(patch.dict(sys.modules, modules))
        return modules, original

    def test_19045_filter_and_second_probe_keep_wgc_without_changing_border_policy(self):
        modules, original = self.modules(19045)
        with patch.object(wgc_compat, '_probe', return_value=True) as probe:
            wgc_compat.install()
            probe.assert_not_called()
            for name in ('ok', 'ok.device.DeviceManager', 'ok.device.capture_methods.update',
                         'ok.device.capture_methods.browser', 'ok.util.window'):
                available = modules[name].windows_graphics_available
                methods = ['WGC'] if available() else []
                self.assertEqual(methods, ['WGC'])
            self.assertEqual(modules['ok.util.window'].WGC_NO_BORDER_MIN_BUILD, 20348)
            self.assertEqual(modules['ok.util.win32_window'].WINDOWS_BUILD_NUMBER, 19045)
            self.assertEqual(modules['ok.util.win32_window'].WGC_NO_BORDER_MIN_BUILD, 20348)
            original.assert_not_called()

    def test_version_boundaries_and_repeat_install(self):
        for build in (19040, 19041, 19045, 20347, 20348, 26100):
            with self.subTest(build=build):
                modules, original = self.modules(build)
                with patch.object(wgc_compat, '_probe', return_value=True):
                    wgc_compat.install()
                    active = modules['ok.util.win32_window'].windows_graphics_available
                    if 19041 <= build < 20348:
                        self.assertIsNot(active, original)
                        self.assertTrue(active())
                    else:
                        self.assertIs(active, original)
                    wgc_compat.install()
                    self.assertIs(modules['ok.util.win32_window'].windows_graphics_available, active)

    def test_api_probe_failure_remains_unavailable(self):
        modules, _ = self.modules(19045)
        with patch.object(wgc_compat, '_probe', side_effect=OSError('API unavailable')):
            wgc_compat.install()
            self.assertFalse(modules['ok'].windows_graphics_available())
            self.assertFalse(modules['ok.device.capture_methods.update'].windows_graphics_available())
        modules['ok.util.win32_window'].logger.error.assert_called()

    def test_does_not_replace_an_unrelated_existing_policy(self):
        modules, _ = self.modules(19045)
        custom = Mock(return_value=False)
        modules['ok.device.capture_methods.browser'].windows_graphics_available = custom
        wgc_compat.install()
        self.assertIs(modules['ok.device.capture_methods.browser'].windows_graphics_available, custom)

    def test_too_old_build_logs_once_and_formats_reason(self):
        modules, original = self.modules(18363)
        wgc_compat.install()
        wgc_compat.install()
        self.assertIs(modules['ok.util.win32_window'].windows_graphics_available, original)
        warn = modules['ok.util.win32_window'].logger.warning
        warn.assert_called_once()
        logged = warn.call_args.args[0]
        self.assertIn('18363', logged)
        self.assertIn('需要 Windows 10 2004（19041）或更新的版本，现在是 18363', logged)
        self.assertEqual(wgc_compat.too_old_reason(), '需要 Windows 10 2004（19041）或更新的版本，现在是 18363')

        for build in (19041, 22631):
            with self.subTest(build=build):
                modules, _ = self.modules(build)
                with patch.object(wgc_compat, '_probe', return_value=True):
                    wgc_compat.install()
                modules['ok.util.win32_window'].logger.warning.assert_not_called()
                self.assertEqual(wgc_compat.too_old_reason(), '')

        for missing in (0, None, False):
            with self.subTest(missing=missing):
                self.modules(missing)
                self.assertEqual(wgc_compat.too_old_reason(), '')
