"""本机与子会话共用标题识别。冷启动验证不创建真实窗口或输入驱动。"""
from pathlib import Path
import subprocess
import sys
import unittest


class TitleReaderTests(unittest.TestCase):
    def isolated(self, code):
        result = subprocess.run(
            [sys.executable, '-I', '-S', '-B', '-X', 'utf8', '-c',
             'import sys; sys.path.insert(0, sys.argv[1])\n' + code, str(Path(__file__).resolve().parents[1])],
            capture_output=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_enter_game_does_not_load_child_session(self):
        # 只 import launcher 查不到登录函数内的反向导入。让已运行的游戏走非标题页返回路径。
        self.isolated("""
from types import SimpleNamespace as NS
from unittest.mock import patch
from src import launcher

sys.modules['src.monthly_card'] = NS(MonthlyCard=lambda task: NS(target=lambda frame: None))
for path in ('client.exe', 'D:/SilverPalaceLauncherGlobal/Silver Palace/client.exe'):
    driver = NS(identity=NS(path=path), hwnd_window=NS(visible_monitors=[]),
                size=(1920, 1080), check=lambda: None)
    driver.hwnd_window.visible_monitors.append(driver)
    task = NS(executor=None, next_frame=lambda: None)
    with patch('src.daily_flow.frame_gate.FrameGate.accept', return_value=None) as gate:
        launcher.enter_game(NS(foreground_input=lambda: driver), task, already_running=True)
        gate.assert_called_once()
    assert not driver.hwnd_window.visible_monitors
assert launcher._global_title_point(()) is None
blocked = {'src.child_session_agent', 'src.child_session_runtime', 'src.child_title'}
assert not blocked.intersection(sys.modules), sorted(blocked.intersection(sys.modules))
""")

    def test_reader_is_portable_without_input_or_ocr_runtime(self):
        self.isolated("""
from src import title_readonly as reader
assert reader.title_screen(None, None) == ('unreadable', ())
assert not reader.title_entry_snapshot(None, None)
assert reader.task_start_page(None, None) is None
blocked = {'src.launcher', 'src.game_start', 'src.child_session_runtime', 'src.child_session_agent',
           'src.child_title', 'src.estate_live', 'ok', 'numpy', 'cv2', 'win32gui', 'PySide6'}
assert not blocked.intersection(sys.modules), sorted(blocked.intersection(sys.modules))
""")

    def test_child_entry_keeps_the_original_reader_names(self):
        from src import child_session_runtime as rt, title_readonly as reader

        for name in ('title_screen', 'task_start_page', 'title_entry_snapshot'):
            self.assertIs(getattr(rt, '_' + name), getattr(reader, name))
        for name in ('TITLE_BUTTON_TEXT', 'TITLE_ENTRY_CENTER', 'TITLE_LOAD_TIMEOUT', 'TITLE_OCR_THRESHOLD'):
            self.assertEqual(getattr(rt, name), getattr(reader, name))
