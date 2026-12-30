"""历练星芒：平滑无右键对中—独立鼠标线程持续小步移动，识别并行观察。"""
import threading
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import win32con

import src.estate_live as live
from src.daily_flow.modules import training_run


class _Pointer:
    """只接受 MOUSEEVENTF_MOVE 的假指针；记录每次相对移动与回中。"""

    def __init__(self, test, *, start=(100, 540), stop_after=None):
        self.test = test
        self.pos = list(start)
        self.events = []
        self.moved = 0
        self.stop_event = None
        self.stop_after = stop_after
        self.recenters = []

    def emit(self, flag, dx, dy, data, extra):
        self.test.assertEqual(flag, win32con.MOUSEEVENTF_MOVE, '历练星芒转向绝不能按鼠标键')
        self.test.assertEqual((dy, data, extra), (0, 0, 0))
        self.test.assertNotEqual(dx, 0)
        self.test.assertLessEqual(abs(dx), 20, '每次事件必须是小步，不能成段点转')
        self.pos[0] += dx
        self.moved += abs(dx)
        self.events.append(dx)
        if self.stop_after is not None and self.moved >= self.stop_after:
            self.stop_event.set()

    def cursor(self):
        return tuple(self.pos)

    def move(self, pos):
        self.recenters.append(tuple(pos))
        self.pos[:] = list(pos)


class TrainingAimRotateTests(TestCase):
    def _run(self, pointer, *, sign=1, guard=None, max_units=50, recenter_x=120,
             speed=2000.0):
        ticks = [0.0]

        def clock():
            ticks[0] += .002
            return ticks[0]

        def no_sleep(seconds):
            self.assertEqual(seconds, 0)

        live._training_aim_rotate(
            guard=guard or (lambda: None), sign=sign, speed=speed,
            max_units=max_units, start_pos=(100, 540), recenter_x=recenter_x,
            stop_event=pointer.stop_event, state={'moved': pointer.moved},
            emit=pointer.emit, cursor_pos=pointer.cursor, move_cursor=pointer.move,
            clock=clock, yield_thread=no_sleep)

    def test_small_same_direction_steps_only_move_events_and_boundary_recenter(self):
        pointer = _Pointer(self)
        pointer.stop_event = threading.Event()
        self._run(pointer, max_units=50, recenter_x=120)
        self.assertEqual(pointer.moved, 50)
        self.assertEqual(sum(pointer.events), 50)
        self.assertTrue(all(0 < step <= 20 for step in pointer.events))
        self.assertTrue(all(step > 0 for step in pointer.events))
        # 从 x100 到 x120 边界即瞬移回 x100 继续，回中不产生任何相对位移事件。
        self.assertGreaterEqual(len(pointer.recenters), 1)
        self.assertTrue(all(pos == (100, 540) for pos in pointer.recenters))
        self.assertTrue(all(event != 0 for event in pointer.events))

    def test_negative_direction_steps_are_all_negative(self):
        pointer = _Pointer(self, start=(200, 540))
        pointer.stop_event = threading.Event()
        self._run(pointer, sign=-1, max_units=50, recenter_x=180)
        self.assertEqual(pointer.moved, 50)
        self.assertTrue(all(-20 <= step < 0 for step in pointer.events))
        self.assertGreaterEqual(len(pointer.recenters), 1)

    def test_detection_stop_event_ends_immediately_without_button_events(self):
        pointer = _Pointer(self, stop_after=12)
        pointer.stop_event = threading.Event()
        self._run(pointer, max_units=18000, recenter_x=1880)
        self.assertGreaterEqual(pointer.moved, 12)
        self.assertLess(pointer.moved, 100)
        self.assertEqual(pointer.recenters, [])

    def test_guard_error_propagates_before_more_movement(self):
        pointer = _Pointer(self)
        pointer.stop_event = threading.Event()
        calls = [0]

        def guard():
            calls[0] += 1
            if calls[0] == 3:
                raise RuntimeError('前台丢失')

        with self.assertRaisesRegex(RuntimeError, '前台丢失'):
            self._run(pointer, guard=guard, max_units=100)
        self.assertLess(pointer.moved, 100)


class TrainingAimSweepTests(TestCase):
    CLIENT_ORIGIN = (200, 100)

    def _client_to_screen(self, hwnd, point):
        self.assertEqual(hwnd, 77)
        return point[0] + self.CLIENT_ORIGIN[0], point[1] + self.CLIENT_ORIGIN[1]

    def _scan(self, pointer):
        target = 77
        hwnd_window = SimpleNamespace(hwnd=target)
        scan = object.__new__(live.LiveInput)
        scan.size = (1920, 1080)
        scan.target = target
        scan.hwnd_window = hwnd_window
        scan.capture = SimpleNamespace(hwnd_window=hwnd_window)
        scan.point = None
        scan.move = lambda x, y: pointer.pos.__setitem__(
            slice(None), list(self._client_to_screen(target, (x, y))))
        scan._wait_keys_clear = lambda guard=None: None
        scan._any_input_held = lambda: False
        return scan

    def test_observer_runs_in_parallel_while_cursor_moves_smoothly(self):
        # 实际 2000 单位/秒：短时间即可超过 8 单位；观察线程在运动过程中返回即停。
        pointer = _Pointer(self, start=(240, 640))
        scan = self._scan(pointer)
        seen = []
        with patch.object(live.win32gui, 'ClientToScreen', side_effect=self._client_to_screen), \
                patch.object(live.win32gui, 'WindowFromPoint', return_value=77), \
                patch.object(live.win32gui, 'GetCursorPos', side_effect=pointer.cursor), \
                patch.object(live.win32api, 'mouse_event', side_effect=pointer.emit), \
                patch.object(live.win32api, 'SetCursorPos', side_effect=pointer.move):
            def observe():
                seen.append(pointer.moved)
                return ('centered', pointer.moved) if pointer.moved >= 12 else None

            from contextvars import ContextVar
            context = ContextVar('aim_task')
            context.set('caller')

            def guard():
                self.assertEqual(context.get(None), 'caller')

            result = scan.training_aim_sweep('right', guard, observe, max_seconds=1.0)
        self.assertIsNotNone(result)
        self.assertEqual(result[0], 'centered')
        self.assertGreaterEqual(result[1], 12)
        self.assertTrue(seen)
        # 起点是右侧旋转的出发点 x=40，而非一个旧点转档位。
        self.assertEqual(pointer.recenters, [])
        self.assertTrue(all(step > 0 for step in pointer.events))

    def test_worker_error_is_raised_after_exception_in_guard(self):
        pointer = _Pointer(self, start=(240, 640))
        scan = self._scan(pointer)
        calls = [0]

        def guard():
            calls[0] += 1
            if calls[0] >= 2:
                raise RuntimeError('窗口打断')
        with patch.object(live.win32gui, 'ClientToScreen', side_effect=self._client_to_screen), \
                patch.object(live.win32gui, 'WindowFromPoint', return_value=77), \
                patch.object(live.win32gui, 'GetCursorPos', side_effect=pointer.cursor), \
                patch.object(live.win32api, 'mouse_event', side_effect=pointer.emit), \
                patch.object(live.win32api, 'SetCursorPos', side_effect=pointer.move):
            with self.assertRaisesRegex(RuntimeError, '窗口打断'):
                scan.training_aim_sweep('right', guard, lambda: None, max_seconds=1.0)
        self.assertLess(pointer.moved, 100)

    def test_invalid_fine_speed_is_rejected_before_any_input(self):
        pointer = _Pointer(self)
        scan = self._scan(pointer)
        for bad in (0, -1, 4001, True, 'slow'):
            with self.assertRaisesRegex(RuntimeError, '速度无效'):
                scan.training_aim_sweep('right', lambda: None, lambda: None, speed=bad)
        self.assertEqual(pointer.moved, 0)
        self.assertEqual(pointer.events, [])

    def test_fifteen_second_guide_sweep_is_accepted_but_longer_is_rejected(self):
        pointer = _Pointer(self, start=(240, 640))
        scan = self._scan(pointer)
        with self.assertRaisesRegex(RuntimeError, '参数或画面尺寸不明'):
            scan.training_aim_sweep('right', lambda: None, lambda: None, max_seconds=16.0)
        self.assertEqual(pointer.moved, 0)
        # 只验证 15 秒不会再被前置参数检查拒绝；观察者立刻返回，不真等 15 秒。
        with patch.object(time, 'sleep', lambda _: None), \
                patch.object(live.win32gui, 'ClientToScreen', side_effect=self._client_to_screen), \
                patch.object(live.win32gui, 'WindowFromPoint', return_value=77), \
                patch.object(live.win32gui, 'GetCursorPos', side_effect=pointer.cursor), \
                patch.object(live.win32api, 'mouse_event', side_effect=pointer.emit), \
                patch.object(live.win32api, 'SetCursorPos', side_effect=pointer.move):
            result = scan.training_aim_sweep('right', lambda: None, lambda: 'seen', max_seconds=15.0)
        self.assertEqual(result, 'seen')

    def test_right_sweep_recenters_with_screen_coordinates_and_never_leaves_client(self):
        # 非零客户区原点：客户区 (40,540) 的屏幕坐标是 (240,640)，回中边界是屏幕 x=2080。
        pointer = _Pointer(self, start=(240, 640))
        scan = self._scan(pointer)
        with patch.object(live.win32gui, 'ClientToScreen', side_effect=self._client_to_screen), \
                patch.object(live.win32gui, 'WindowFromPoint', return_value=77), \
                patch.object(live.win32gui, 'GetCursorPos', side_effect=pointer.cursor), \
                patch.object(live.win32api, 'mouse_event', side_effect=pointer.emit), \
                patch.object(live.win32api, 'SetCursorPos', side_effect=pointer.move) as set_pos:
            scan.training_aim_sweep('right', lambda: None, lambda: None, max_seconds=.5, speed=4000.0)
        self.assertEqual(pointer.moved, 2000)
        self.assertEqual(pointer.recenters, [(240, 640)])
        set_pos.assert_called_once_with((240, 640))
        self.assertTrue(all(0 < step <= 20 for step in pointer.events))

    def test_left_sweep_recenters_with_screen_coordinates_and_never_leaves_client(self):
        # 左侧出发点是客户区 (1880,540)，屏幕 (2080,640)；回中边界是屏幕 x=240。
        pointer = _Pointer(self, start=(2080, 640))
        scan = self._scan(pointer)
        with patch.object(live.win32gui, 'ClientToScreen', side_effect=self._client_to_screen), \
                patch.object(live.win32gui, 'WindowFromPoint', return_value=77), \
                patch.object(live.win32gui, 'GetCursorPos', side_effect=pointer.cursor), \
                patch.object(live.win32api, 'mouse_event', side_effect=pointer.emit), \
                patch.object(live.win32api, 'SetCursorPos', side_effect=pointer.move) as set_pos:
            scan.training_aim_sweep('left', lambda: None, lambda: None, max_seconds=.5, speed=4000.0)
        self.assertEqual(pointer.moved, 2000)
        self.assertEqual(pointer.recenters, [(2080, 640)])
        set_pos.assert_called_once_with((2080, 640))
        self.assertTrue(all(-20 <= step < 0 for step in pointer.events))


class AimStopLeadTests(TestCase):
    """提前松开按 速度×滑行时间 预测落点，避免 180/s 时冲过头来回微调。"""

    def test_fine_180_releases_before_centre_by_measured_coast(self):
        # 180/s 实测松键后仍滑约 27px；星芒仍在右侧 40px 时不能停，35px 时应停。
        self.assertFalse(training_run._aim_stop_reached(40, 1, 180.0, 10.0))
        self.assertTrue(training_run._aim_stop_reached(35, 1, 180.0, 10.0))
        self.assertFalse(training_run._aim_stop_reached(-40, -1, 180.0, 10.0))
        self.assertTrue(training_run._aim_stop_reached(-35, -1, 180.0, 10.0))

    def test_coarse_500_releases_earlier_using_same_coast_fraction(self):
        # 500/s 实测滑行约 72px，100px 还早，80px 时松开可落在中线附近。
        self.assertFalse(training_run._aim_stop_reached(100, 1, 500.0, 24.0))
        self.assertTrue(training_run._aim_stop_reached(80, 1, 500.0, 24.0))
        self.assertTrue(training_run._aim_stop_reached(-80, -1, 500.0, 24.0))

    def test_already_past_centre_stops_instead_of_chasing_oscillation(self):
        self.assertTrue(training_run._aim_stop_reached(-5, 1, 180.0, 10.0))
        self.assertTrue(training_run._aim_stop_reached(5, -1, 180.0, 10.0))

    def test_zero_speed_keeps_plain_tolerance_behaviour(self):
        self.assertTrue(training_run._aim_stop_reached(9, 1, 0.0, 10.0))
        self.assertFalse(training_run._aim_stop_reached(11, 1, 0.0, 10.0))
