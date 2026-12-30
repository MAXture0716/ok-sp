"""抓取前后画面、后台边界及单次输入故障回归。"""
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.daily_flow import key_runtime
from src.daily_flow.actions import ActionGateway, WindowLeaseManager
from src.daily_flow.journal import ActionJournal, PendingOperationError
from src.daily_flow.modules.exploration import liquid_grip as grip
from src.daily_flow.modules.exploration.liquid_grip import Grip, read


class Vision(unittest.TestCase):
    def test_exact_and_exclusive(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        base = ['校准故障灯具', '移动菲涅尔光釜，串联光线，完成校', '准', '按下重置']
        states = [(Grip.READY, ['抓取', '观察', '跳跃', '冲刺', '行走', '菜单']),
                  (Grip.HELD, ['', '', '', '拉近/推远', '投掷', '放下'])]
        ocr = Mock()
        for state, text in states:
            rows = [(x, .99) for x in base + text]
            ocr.ocr.return_value = [rows]
            self.assertIs(read(frame, ocr), state)
            for i in (*range(4), *(range(4, 7) if state is Grip.READY else range(7, 10))):
                old = rows[i]
                for bad in [('其他', .99), (old[0], .899), (old[0], True), ('', float('nan')), ()]:
                    rows[i] = bad
                    self.assertIsNone(read(frame, ocr))
                rows[i] = old
            rows[7 if state is Grip.READY else 4] = ('放下' if state is Grip.READY else '抓取', .6)
            self.assertIsNone(read(frame, ocr))
        for result in (None, [], [None], [rows[:-1]]):
            ocr.ocr.return_value = result
            self.assertIsNone(read(frame, ocr))
        self.assertIsNone(read(frame[:900], None))
        self.assertIsNone(read(frame[:, :, 0], None))


class Background(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = ActionJournal(Path(folder.name)/'test.json', Path(folder.name)/'legacy.txt')
        self.log = self.root.for_module('exploration')
        self.lease = WindowLeaseManager().acquire()
        self.addCleanup(self.lease.release)
        self.events = []
        self.states = [Grip.READY]*4 + [Grip.HELD]*2
        self.count = 0
        self.stale = self.wrong = self.pause = self.failed = False
        self.front = 9
        self.executor = NS(_last_frame_time=100., ocr_lib=lambda _: None, check_enabled=self.check)
        self.task = NS(executor=self.executor, manual_daily=True, check_runtime=self.check, next_frame=self.capture, sleep=Mock())
        self.gateway = ActionGateway(self.task, self.root)
        self.mouse = NS(press=self.down, release=lambda k: self.events.append(('up', k)))
        self.native = NS(size=(1920, 1080), is_background=True, _post=object(), check=Mock(),
                         target=10, _wait_keys_clear=Mock(), _key_controller=lambda k: (self.mouse, k))
        self.frame = NS(shape=(1080, 1920, 3))

    def check(self, check_pause=True):
        if check_pause:
            self.assertNotEqual(len(self.events), 1, '持键时进入阻塞式检查')

    def capture(self):
        self.executor._last_frame_time += 1
        self.count += 1
        if not self.stale or self.count != 6:
            self.frame = NS(shape=self.frame.shape)
        return self.frame

    def down(self, key):
        self.assertTrue(self.log.path.is_file())
        self.assertEqual(self.count, 4)
        self.events.append(('down', key))
        if self.pause:
            self.executor.paused = True
        if self.failed:
            raise RuntimeError('发送失败')

    def identify(self, frame, target, state):
        self.assertEqual(target, 'well')
        self.assertEqual(len(self.events), 0 if self.count <= 4 else 2)
        return self.wrong != self.count

    def play(self, target='well'):
        win = NS(GetForegroundWindow=lambda: self.front)
        with patch.dict('sys.modules', win32gui=win), \
                patch.object(grip, 'read', side_effect=lambda *_: self.states.pop(0)), \
                patch.object(key_runtime, 'monotonic', side_effect=[0., .01, .82, .83]), \
                patch.object(key_runtime, 'sleep'):
            return grip.grab(self.task, self.gateway, self.lease, self.native, target_id=target,
                             check=self.check, identify=self.identify)

    def test_receipt(self):
        self.assertIs(self.play(), Grip.HELD)
        self.assertEqual(self.events, [('down', 'left'), ('up', 'left')])
        self.assertEqual(self.count, 6)
        self.assertFalse(self.log.path.exists())
        self.assertIs(self.gateway.journal, self.root)
        self.assertFalse(self.native.acting)

    def test_disabled_or_busy(self):
        self.task.manual_daily = False
        with self.assertRaisesRegex(RuntimeError, '授权'):
            self.play()
        self.task.manual_daily = True
        self.native.busy = True
        with self.assertRaisesRegex(RuntimeError, '其他输入'):
            self.play()
        self.assertFalse(self.events)

    def test_stop_after_release(self):
        self.mouse.release = lambda key: (self.events.append(('up', key)), setattr(self, 'front', 10))
        self.interrupted()
        self.assertEqual(self.count, 4)

    def test_no_fallback(self):
        for target in ('', '123456', 'a/b', None):
            with self.assertRaises(ValueError):
                self.play(target)
        self.native.is_background = False
        with self.assertRaises(RuntimeError):
            self.play()
        self.native.is_background = True
        self.front = 10
        with self.assertRaises(RuntimeError):
            self.play()
        self.front = 9
        self.native._post = None
        with self.assertRaises(RuntimeError):
            self.play()
        self.assertFalse(self.events)
        self.assertFalse(self.log.path.exists())

    def test_target_changed_before_dispatch(self):
        self.wrong = 3
        with self.assertRaises(RuntimeError):
            self.play()
        self.assertFalse(self.events)
        self.assertFalse(self.log.path.exists())

    def test_caller_revoked_after_journal(self):
        from src.daily_flow.journal import _check_text, list_pending_records
        self.check = lambda: not self.log.path.exists()
        with self.assertRaisesRegex(RuntimeError, '许可已撤销'):
            self.play()
        self.assertFalse(self.events)
        pending, = list_pending_records(self.root)
        self.assertIn('光釜', pending.check_hint())
        self.assertNotIn('宝箱', pending.check_hint())
        self.assertIn('宝箱', _check_text('exploration', 'exploration:open-well'))
        with self.assertRaises(PendingOperationError):
            self.play()

    def test_check_then_fresh_scene_after_journal(self):
        def changed():
            if self.log.path.exists():
                self.states[0] = Grip.HELD

        self.check = changed
        with self.assertRaisesRegex(RuntimeError, '光釜状态变化'):
            self.play()
        self.assertEqual(self.count, 4)
        self.assertFalse(self.events)
        self.assertFalse(self.native.acting)

    def test_identification_lost_after_journal(self):
        self.wrong = 4
        with self.assertRaisesRegex(RuntimeError, '唯一光釜'):
            self.play()
        self.assertFalse(self.events)
        self.assertTrue(self.log.has_pending())

    def test_blocked_check_misses_press_deadline(self):
        now = [100.]
        self.gateway.clock = lambda: now[0]

        def slow():
            if self.log.path.exists():
                now[0] += 1.1

        self.check = slow
        with self.assertRaisesRegex(RuntimeError, '动作超时'):
            self.play()
        self.assertFalse(self.events)
        self.assertTrue(self.log.has_pending())

    def test_already_holding(self):
        self.states[0] = Grip.HELD
        with self.assertRaises(RuntimeError):
            self.play()
        self.assertFalse(self.events)

    def interrupted(self):
        with self.assertRaises(RuntimeError):
            self.play()
        self.assertIs(self.gateway.journal, self.root)
        self.assertTrue(self.log.path.is_file())
        with self.assertRaises(PendingOperationError):
            self.play()
        self.assertEqual(self.events, [('down', 'left'), ('up', 'left')])
        self.assertFalse(self.native.acting)

    def test_paused_during_grip(self):
        self.pause = True
        self.interrupted()
        self.assertEqual(self.count, 4)

    def test_failed_press(self):
        self.failed = True
        self.interrupted()

    def test_stale_after_release(self):
        self.stale = True
        self.interrupted()

    def test_other_target_after_release(self):
        self.wrong = 6
        self.interrupted()

    def test_only_one_held_frame(self):
        self.states[-1] = Grip.READY
        self.interrupted()
