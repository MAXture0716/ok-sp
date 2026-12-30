"""历练星芒平滑对中：宿主机 LiveInput 和子会话 ChildInputBase 的星芒输入契约。"""
import importlib.util
import unittest
from types import SimpleNamespace
import src.estate_live as live
from src import child_session_runtime as rt


class LiveActivityTests(unittest.TestCase):
    def setUp(self):
        self.scan = object.__new__(live.LiveInput)
        self.scan.size = (1920, 1080)
        self.scan.is_background = False
        self.scan._post = None

    def test_live_sweep_refuses_background_post_mode_before_any_input(self):
        scan = object.__new__(live.LiveInput)
        scan.size = (1920, 1080)
        scan.is_background = True
        scan._post = object()
        scan.target = 77
        scan.hwnd_window = SimpleNamespace(hwnd=77)
        scan.capture = SimpleNamespace(hwnd_window=scan.hwnd_window)
        scan.point = None
        with self.assertRaisesRegex(RuntimeError, "后台输入模式不支持历练连续对中"):
            scan.training_aim_sweep("right", lambda: None, lambda: None, max_seconds=.2)

    def test_live_sweep_availability_is_false_for_background_or_post_input(self):
        self.assertTrue(self.scan.training_aim_sweep_available())
        self.scan._post = object()
        self.assertFalse(self.scan.training_aim_sweep_available())
        self.scan._post = None
        self.scan.is_background = True
        self.assertFalse(self.scan.training_aim_sweep_available())

    def test_live_training_turn_refuses_background_or_post_mode_before_any_input(self):
        calls = []
        self.scan.center_cursor = lambda *args: calls.append("center_cursor")
        self.scan.view_turn = lambda *args: calls.append("view_turn")
        for background, post in ((True, None), (False, object())):
            with self.subTest(background=background, post=post is not None):
                self.scan.is_background = background
                self.scan._post = post
                with self.assertRaisesRegex(RuntimeError, "后台输入模式不支持历练逐步转向"):
                    self.scan.training_turn("right_far", lambda: None)
        self.assertEqual(calls, [])


@unittest.skipUnless(importlib.util.find_spec("ok"), "需要 ok-script")
class ChildTrainingInputTests(unittest.TestCase):
    def setUp(self):
        from tests.test_child_session_runtime import make_adapter
        self.adapter, self.client, self.window = make_adapter()
        self.addCleanup(self.adapter.on_destroy)
        self.addCleanup(rt.INTERRUPTIONS.clear)
        self.driver = self.adapter.foreground_input()

    def _inputs(self):
        return [cmd for cmd, _ in self.client.calls
                if cmd in ("key_down", "key_up", "mouse_down", "mouse_up", "click", "swipe")]

    def test_child_sweep_moves_relative_without_buttons_and_stops_from_parallel_observer(self):
        seen = []

        def observe():
            x = self.client.state["cursor_client"][0]
            seen.append(x)
            return ("centered", x) if x >= 50 else None

        result = self.driver.training_aim_sweep("right", lambda: None, observe,
                                                 max_seconds=1.0, speed=2000.0)
        self.assertIsNotNone(result)
        self.assertEqual(result[0], "centered")
        self.assertGreaterEqual(result[1], 50)
        self.assertTrue(seen)
        self.assertEqual(self.driver.point, None)
        absolute = [kw for cmd, kw in self.client.calls if cmd == "move"]
        window = dict(hwnd=101, game_pid=88, width=1920, height=1080)
        self.assertEqual(absolute[0], {"x": 40, "y": 540, "expected_window": window})
        relative = [kw for cmd, kw in self.client.calls if cmd == "move_relative"]
        self.assertTrue(relative)
        self.assertTrue(all(kw["expected_window"] == window for kw in relative))
        self.assertTrue(all(0 < kw["dx"] <= 20 and kw["dy"] == 0 for kw in relative))
        self.assertEqual(self._inputs(), [])

    def test_child_reports_sweep_available_when_foreground_input_driver_is_ready(self):
        self.assertTrue(self.driver.training_aim_sweep_available())

    def test_child_sweep_left_moves_only_negative_steps_from_far_right_start(self):
        def observe():
            x = self.client.state["cursor_client"][0]
            return ("centered", x) if x <= 1870 else None

        result = self.driver.training_aim_sweep("left", lambda: None, observe,
                                                 max_seconds=1.0, speed=2000.0)
        self.assertIsNotNone(result)
        self.assertLessEqual(result[1], 1870)
        absolute = [kw for cmd, kw in self.client.calls if cmd == "move"]
        window = dict(hwnd=101, game_pid=88, width=1920, height=1080)
        self.assertEqual(absolute[0], {"x": 1880, "y": 540, "expected_window": window})
        relative = [kw for cmd, kw in self.client.calls if cmd == "move_relative"]
        self.assertTrue(relative)
        self.assertTrue(all(kw["expected_window"] == window for kw in relative))
        self.assertTrue(all(-20 <= kw["dx"] < 0 and kw["dy"] == 0 for kw in relative))
        self.assertEqual(self._inputs(), [])

    def test_child_sweep_occluded_start_stops_before_relative_movement(self):
        self.client.state["point_clear"] = False
        before = list(self.client.state["cursor_client"])
        with self.assertRaises((RuntimeError, rt.InputNotSent)):
            self.driver.training_aim_sweep("right", lambda: None, lambda: None, max_seconds=.2)
        commands = [cmd for cmd, _ in self.client.calls]
        self.assertNotIn("move_relative", commands)
        self.assertEqual(self.client.state["cursor_client"], before)
        self.assertEqual(self._inputs(), [])

    def test_child_sweep_guard_error_in_worker_is_raised_and_stops_input(self):
        calls = [0]

        def guard():
            calls[0] += 1
            if calls[0] >= 3:
                raise RuntimeError("窗口打断")

        with self.assertRaisesRegex(RuntimeError, "窗口打断"):
            self.driver.training_aim_sweep("right", guard, lambda: None, max_seconds=.3, speed=500.0)
        self.assertLess(sum(abs(kw["dx"]) for cmd, kw in self.client.calls if cmd == "move_relative"), 100)
        self.assertEqual(self._inputs(), [])

    def test_child_sweep_parameter_errors_send_nothing(self):
        for kwargs in (dict(speed=0), dict(speed=4001), dict(max_seconds=16.0), dict(max_seconds=True)):
            with self.subTest(kwargs=kwargs):
                with self.assertRaisesRegex(RuntimeError, "速度无效|参数或画面尺寸不明"):
                    self.driver.training_aim_sweep("right", lambda: None, lambda: None, **kwargs)
        self.assertEqual(self._inputs(), [])
        self.assertNotIn("move", [cmd for cmd, _ in self.client.calls])
        self.assertNotIn("move_relative", [cmd for cmd, _ in self.client.calls])

if __name__ == "__main__":
    unittest.main()
