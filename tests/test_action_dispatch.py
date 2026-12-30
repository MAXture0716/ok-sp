"""ActionGateway.dispatch 在驱动之前失败（#27）、驱动在按下前拒绝（#143）时的待核记录处理。

只用临时目录、模拟时钟和记录调用次数的驱动，不碰真实待核文件。
"""
import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily_flow.actions import ActionGateway, WindowLeaseManager
from src.daily_flow.contracts import ActionPlan
from src.daily_flow import extras
from src.daily_flow.contracts import ModuleStatus
from src.daily_flow.journal import ActionJournal, PendingOperationError
from src.daily_flow.modules.reward_types import ESC, Target
from src.daily_flow.modules.reward_ui import NativeRewardDriver
from src.daily_flow.window_retry import INTERRUPTIONS, UNCLEAR_INPUT, WindowTemporarilyBlocked, blocked, hard_stop
from tests import test_menu_pending as menu, test_roam_pending as roam


class Cancelled(Exception):
    """模拟 OK 框架在任务停止或禁用时抛出的异常。"""


class CountingDriver:
    def __init__(self, journal=None, fail=False):
        self.pending = None
        self.calls = []
        self.fail = fail
        self.journal = journal
        self.pending_at_send = []

    def send(self, action, boxes):
        self.calls.append((action, tuple(boxes)))
        if self.journal is not None:
            self.pending_at_send.append(self.journal.has_pending())
        if self.fail:
            raise OSError('send failed')


class CancellableTask:
    def __init__(self):
        self.cancelled = False
        self.runtime_checks = 0
        self.cancel_at_check = None

    def check_runtime(self):
        self.runtime_checks += 1
        if self.cancelled or self.runtime_checks == self.cancel_at_check:
            raise Cancelled('任务已停止')


class HookJournal(ActionJournal):
    """真实 ActionJournal；只在 begin/reserve 写完记录后插入一个钩子，并禁止确认接口。"""

    after_begin = None
    after_reserve = None

    def begin(self, plan):
        token = super().begin(plan)
        if self.after_begin is not None:
            self.after_begin(token)
        return token

    def reserve_overlay_close(self, token, module_id):
        super().reserve_overlay_close(token, module_id)
        if self.after_reserve is not None:
            self.after_reserve(token)

    def confirm(self, token, evidence=''):
        raise AssertionError('派发失败不得调用表示到账的确认接口')


class DispatchCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.journal = HookJournal(self.dir / 'daily-pending.json', self.dir / 'estate-pending.txt')
        self.task = CancellableTask()
        self.clock = [0.0]
        self.gateway = ActionGateway(self.task, self.journal)
        self.gateway.clock = lambda: self.clock[0]
        self.manager = WindowLeaseManager()
        self.lease = self.manager.acquire()
        self.addCleanup(self.lease.release)
        self.plan = ActionPlan('m', 'claim', 'HOME', 'CLAIM', '领取奖励', timeout=1.0, mutating=True)
        self.view = SimpleNamespace(page='HOME')
        self.driver = CountingDriver(self.journal)

    def dispatch(self, plan=None, lease=None, **kwargs):
        return self.gateway.dispatch(
            plan or self.plan, lease or self.lease, driver=self.driver,
            observe_fresh=lambda: (self.view, ('box',)), target_ok=lambda *_: True, **kwargs)

    def read_record(self):
        return json.loads(self.journal.path.read_text(encoding='utf8'))


class DispatchPendingTests(DispatchCase):
    # ---- 旧代码会留下记录的失败用例 ----

    def test_timeout_after_begin_withdraws_own_record(self):
        tokens = []

        def late(token):
            tokens.append(token)
            self.assertTrue(self.journal.has_pending())
            self.clock[0] = 2.0

        self.journal.after_begin = late
        with self.assertRaisesRegex(RuntimeError, '动作超时，禁止新的输入。'):
            self.dispatch()
        self.assertEqual(len(tokens), 1)
        self.assertEqual(self.driver.calls, [])
        self.assertFalse(self.journal.has_pending())

        # 下一次日常不被本次未发出的记录阻塞。
        self.journal.after_begin = None
        self.clock[0] = 10.0
        receipt = self.dispatch()
        self.assertTrue(receipt.dispatched)
        self.assertEqual(len(self.driver.calls), 1)
        self.assertTrue(self.journal.has_pending())

    def test_lease_invalidated_after_begin_withdraws_own_record(self):
        self.journal.after_begin = lambda token: self.lease.release()
        with self.assertRaisesRegex(RuntimeError, '租约已失效'):
            self.dispatch()
        self.assertEqual(self.driver.calls, [])
        self.assertFalse(self.journal.has_pending())

    def test_task_cancelled_after_begin_withdraws_own_record(self):
        def cancel(token):
            self.task.cancelled = True

        self.journal.after_begin = cancel
        with self.assertRaises(Cancelled):
            self.dispatch()
        self.assertEqual(self.driver.calls, [])
        self.assertFalse(self.journal.has_pending())

    # ---- 对照：必须保留记录或行为不变 ----

    def test_normal_send_keeps_record_written_before_driver(self):
        receipt = self.dispatch()
        self.assertTrue(receipt.dispatched)
        self.assertEqual(self.driver.calls, [('CLAIM', ('box',))])
        self.assertEqual(self.driver.pending_at_send, [True])
        self.assertEqual(self.read_record()['token'], receipt.token)
        self.assertEqual(self.read_record()['uncertain'], '')

    def test_driver_error_marks_uncertain_and_blocks_resend(self):
        self.driver.fail = True
        with self.assertRaises(OSError):
            self.dispatch()
        self.assertEqual(len(self.driver.calls), 1)
        self.assertEqual(self.driver.pending_at_send, [True])
        self.assertIn('OSError', self.read_record()['uncertain'])

        self.driver.fail = False
        with self.assertRaises(PendingOperationError):
            self.dispatch()
        self.assertEqual(len(self.driver.calls), 1)
        self.assertTrue(self.journal.has_pending())

    def test_record_replaced_by_other_token_is_left_untouched(self):
        other = {'token': 'other:x:1', 'module_id': 'other', 'action_id': 'x',
                 'target_key': 'X', 'expected_page': 'HOME', 'expected_effect': '',
                 'created_at': '', 'uncertain': ''}

        def replace(token):
            self.journal.path.write_text(json.dumps(other), encoding='utf8')
            self.clock[0] = 2.0

        self.journal.after_begin = replace
        with self.assertRaisesRegex(RuntimeError, '动作超时'):
            self.dispatch()
        self.assertEqual(self.driver.calls, [])
        self.assertEqual(self.read_record(), other)

    def test_record_marked_uncertain_after_begin_is_kept(self):
        def mark(token):
            self.journal.mark_uncertain(token, '外部标记')
            self.clock[0] = 2.0

        self.journal.after_begin = mark
        with self.assertRaises(RuntimeError):
            self.dispatch()
        self.assertEqual(self.driver.calls, [])
        self.assertEqual(self.read_record()['uncertain'], '外部标记')

    def test_corrupt_record_after_begin_is_kept(self):
        def corrupt(token):
            self.journal.path.write_text('{broken', encoding='utf8')
            self.task.cancelled = True

        self.journal.after_begin = corrupt
        with self.assertRaises(Cancelled):
            self.dispatch()
        self.assertEqual(self.driver.calls, [])
        self.assertEqual(self.journal.path.read_text(encoding='utf8'), '{broken')

    def test_legacy_record_appearing_after_begin_is_never_touched(self):
        def legacy(token):
            self.journal.legacy_path.write_text('old estate', encoding='utf8')
            self.clock[0] = 2.0

        self.journal.after_begin = legacy
        with self.assertRaises(RuntimeError):
            self.dispatch()
        self.assertEqual(self.driver.calls, [])
        self.assertEqual(self.journal.legacy_path.read_text(encoding='utf8'), 'old estate')
        self.assertTrue(self.journal.has_pending())

    def test_existing_pending_blocks_and_is_kept(self):
        self.journal.path.write_text('{"token": "old:y:1", "uncertain": ""}', encoding='utf8')
        before = self.journal.path.read_bytes()
        with self.assertRaises(PendingOperationError):
            self.dispatch()
        self.assertEqual(self.driver.calls, [])
        self.assertEqual(self.journal.path.read_bytes(), before)

    def test_driver_managed_pending_failure_writes_nothing(self):
        # check_runtime 第 4 次调用位于原 begin 之后、驱动之前。
        self.task.cancel_at_check = 4
        with self.assertRaises(Cancelled):
            self.dispatch(driver_managed_pending=True)
        self.assertEqual(self.driver.calls, [])
        self.assertFalse(self.journal.has_pending())

        self.task.cancel_at_check = None
        self.task.runtime_checks = 0
        receipt = self.dispatch(driver_managed_pending=True)
        self.assertIsNone(receipt.token)
        self.assertEqual(len(self.driver.calls), 1)
        self.assertFalse(self.journal.has_pending())

    def _claim_record(self):
        claim = ActionPlan('signin', 'claim', 'HOME', 'signin_claim', '签到', mutating=True)
        return self.journal.begin(claim)

    def _overlay_plan(self):
        return ActionPlan('signin', 'close', 'reward_overlay', 'reward_close_overlay', '关闭弹层', timeout=1.0)

    def test_overlay_continuation_failure_keeps_original_record(self):
        token = self._claim_record()
        self.view = SimpleNamespace(page='reward_overlay')

        def late(_token):
            self.clock[0] = 2.0

        self.journal.after_reserve = late
        with self.assertRaisesRegex(RuntimeError, '动作超时'):
            self.dispatch(self._overlay_plan(), continuation_token=token)
        self.assertEqual(self.driver.calls, [])
        record = self.read_record()
        self.assertEqual(record['token'], token)
        self.assertTrue(record['overlay_close_attempted'])

    def test_overlay_continuation_send_keeps_original_record(self):
        token = self._claim_record()
        self.view = SimpleNamespace(page='reward_overlay')
        receipt = self.dispatch(self._overlay_plan(), continuation_token=token)
        self.assertTrue(receipt.dispatched)
        self.assertIsNone(receipt.token)
        self.assertEqual(len(self.driver.calls), 1)
        self.assertEqual(self.read_record()['token'], token)


class WithdrawWarningTests(DispatchCase):
    """撤销失败或被拒绝时：原异常透传、记录保留、只写脱敏警告（维护者在 #30 的要求）。"""

    def late(self, token):
        self.tokens.append(token)
        self.clock[0] = 2.0

    def setUp(self):
        super().setUp()
        self.tokens = []
        self.journal.after_begin = self.late

    def assert_sanitized(self, message):
        self.assertNotIn(self.tokens[0], message)
        self.assertNotIn(str(self.dir), message)
        self.assertNotIn('CLAIM', message)
        self.assertNotIn('领取奖励', message)

    def test_storage_error_keeps_original_exception_record_and_warns(self):
        with patch.object(HookJournal, 'withdraw_unsent', side_effect=PermissionError(13, '拒绝访问', str(self.dir))), \
                self.assertLogs('src.daily_flow.actions', 'WARNING') as logs, \
                self.assertRaisesRegex(RuntimeError, '动作超时，禁止新的输入。'):
            self.dispatch()
        self.assertEqual(self.driver.calls, [])
        self.assertTrue(self.journal.has_pending())
        self.assertEqual(len(logs.output), 1)
        self.assertIn('存储异常（PermissionError）', logs.output[0])
        self.assert_sanitized(logs.output[0])

    def test_replaced_record_warns_validation_mismatch(self):
        other = {'token': 'other:x:1', 'module_id': 'other', 'action_id': 'x', 'target_key': 'X',
                 'expected_page': 'HOME', 'expected_effect': '', 'created_at': '', 'uncertain': ''}

        def replace(token):
            self.late(token)
            self.journal.path.write_text(json.dumps(other), encoding='utf8')

        self.journal.after_begin = replace
        with self.assertLogs('src.daily_flow.actions', 'WARNING') as logs, \
                self.assertRaisesRegex(RuntimeError, '动作超时'):
            self.dispatch()
        self.assertEqual(self.read_record(), other)
        self.assertIn('校验不符', logs.output[0])
        self.assert_sanitized(logs.output[0])

    def test_incomplete_record_is_kept(self):
        def strip(token):
            self.late(token)
            record = self.read_record()
            del record['expected_effect']
            self.journal.path.write_text(json.dumps(record), encoding='utf8')

        self.journal.after_begin = strip
        with self.assertLogs('src.daily_flow.actions', 'WARNING') as logs, self.assertRaises(RuntimeError):
            self.dispatch()
        self.assertTrue(self.journal.has_pending())
        self.assertNotIn('expected_effect', self.read_record())
        self.assertIn('校验不符', logs.output[0])

    def test_task_logger_is_used_and_its_failure_cannot_replace_the_exception(self):
        seen = []
        self.task.log_warning = lambda text, screenshot=True: seen.append((text, screenshot))
        with patch.object(HookJournal, 'withdraw_unsent', return_value=False), self.assertRaises(RuntimeError):
            self.dispatch()
        self.assertEqual(len(seen), 1)
        self.assertFalse(seen[0][1])
        self.assertIn('校验不符', seen[0][0])

        def broken(*args, **kwargs):
            raise OSError('日志写入失败')
        self.task.log_warning = broken
        self.clock[0] = 0.0
        self.journal.path.unlink()
        with patch.object(HookJournal, 'withdraw_unsent', side_effect=OSError('磁盘')), \
                self.assertRaisesRegex(RuntimeError, '动作超时，禁止新的输入。'):
            self.dispatch()
        self.assertTrue(self.journal.has_pending())

    def test_successful_withdraw_writes_no_warning(self):
        with self.assertNoLogs('src.daily_flow.actions', 'WARNING'), self.assertRaises(RuntimeError):
            self.dispatch()
        self.assertFalse(self.journal.has_pending())


class Native:
    """和 LiveInput 同名的点击。steps 依次执行，抛错就停在那一步。"""
    pending = None

    def __init__(self, *steps, after=lambda: None):
        self.steps, self.after, self.sends = steps, after, 0

    def press(self):
        self.pressed = True

    def click_client(self):
        for step in self.steps:
            step()

    def send(self, action, boxes):
        self.sends += 1
        self.click_client()
        self.after()


def raises(error):
    def step():
        raise error
    return step


class RefusedBeforePressTests(DispatchCase):
    """驱动按下前拒绝：撤回这一笔。只要可能按过，就和以前一样留着。"""

    def setUp(self):
        super().setUp()
        INTERRUPTIONS.clear()
        self.addCleanup(INTERRUPTIONS.clear)
        self.mail, self.legacy = self.dir / 'daily-pending-mail.json', self.journal.legacy_path

    def refuse(self, driver, kind=WindowTemporarilyBlocked, **kwargs):
        self.driver = driver
        with self.assertRaises(kind) as caught:
            self.dispatch(**kwargs)
        self.assertEqual(driver.sends, 1)
        return caught.exception

    def test_refused_press_withdraws_only_its_own_record(self):
        def others():
            self.mail.write_bytes(b'{"token": "mail:mail-1:1"}\r\n')
            self.legacy.write_bytes(b'old')
        error = blocked('所选窗口不在前台，已停止输入。')
        with self.assertNoLogs('src.daily_flow.actions', 'WARNING'):
            self.assertIs(self.refuse(Native(others, raises(error))), error)
        self.assertFalse(self.journal.path.exists())
        self.assertEqual((self.mail.read_bytes(), self.legacy.read_bytes()), (b'{"token": "mail:mail-1:1"}\r\n', b'old'))
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), [self.mail.name, self.legacy.name])

    def test_anything_that_may_have_been_pressed_keeps_the_record(self):
        lost = lambda: blocked('所选窗口不在前台，已停止输入。')

        def cleanup():
            try:
                raise OSError('松开失败')
            finally:
                raise lost()

        class Covered(WindowTemporarilyBlocked):
            pass

        class Held(Native):
            """按住期间核对窗口，如开箱、转盘。"""
            def send(self, action, boxes):
                self.sends += 1
                self.press()
                raise lost()

        def f10():
            INTERRUPTIONS.hard_stop = '按下 F10，停止本次前台操作'
            raise lost()
        for name, driver in {
                '按住时失焦': Held(), '点完再核对时失焦': Native(after=raises(lost())),
                '松开出错后又失焦': Native(cleanup), '其他玩法的子类': Native(raises(Covered('x'))),
                'F10 后失焦': Native(f10), 'F10': Native(lambda: raises(hard_stop('按下 F10'))()),
                '子会话结果不明': Native(lambda: raises(hard_stop(UNCLEAR_INPUT))()),
                '超时': Native(raises(TimeoutError())), '出错': Native(raises(OSError()))}.items():
            with self.subTest(name):
                INTERRUPTIONS.clear()
                error = self.refuse(driver, Exception)
                record = self.read_record()
                self.assertEqual(record['uncertain'], f'发送异常：{type(error).__name__}')
                self.assertEqual(set(record), {'token', 'module_id', 'action_id', 'target_key', 'expected_page',
                                               'expected_effect', 'created_at', 'uncertain', 'updated_at'})
                self.journal.path.unlink()

    def test_killed_during_the_press_keeps_the_record(self):
        self.refuse(Native(raises(KeyboardInterrupt())), KeyboardInterrupt)
        self.assertEqual(self.read_record()['uncertain'], '')

    def test_changed_record_is_kept_as_it_is_with_a_warning(self):
        def swap():
            self.journal.path.write_text(json.dumps({**self.read_record(), 'token': 'other:x:1'}), encoding='utf8')

        def edit():
            self.journal.path.write_text(json.dumps({**self.read_record(), 'created_at': ''}), encoding='utf8')
        for name, change in {'被换': swap, '被改': edit, '损坏': lambda: self.journal.path.write_bytes(b'{broken')}.items():
            with self.subTest(name):
                error, seen = blocked('目标被遮挡，停止点击。'), []
                driver = Native(change, lambda: seen.append(self.journal.path.read_bytes()), raises(error))
                with self.assertLogs('src.daily_flow.actions', 'WARNING') as logs:
                    self.assertIs(self.refuse(driver), error)
                self.assertEqual([self.journal.path.read_bytes()], seen)
                self.assertIn('校验不符', logs.output[0])
                self.journal.path.unlink()

    def test_storage_error_keeps_the_record_and_the_exception(self):
        error, before = blocked('目标被遮挡，停止点击。'), []
        driver = Native(lambda: before.append(self.journal.path.read_bytes()), raises(error))
        with patch.object(type(self.journal.path), 'unlink', side_effect=PermissionError(13, '拒绝访问')), \
                self.assertLogs('src.daily_flow.actions', 'WARNING') as logs:
            self.assertIs(self.refuse(driver), error)
        self.assertEqual([self.journal.path.read_bytes()], before)
        self.assertIn('存储异常（PermissionError）', logs.output[0])

    def test_closing_the_reward_popup_still_marks_the_claim(self):
        token = self.journal.begin(ActionPlan('signin', 'claim', 'HOME', 'signin_claim', '签到', mutating=True))
        self.view = SimpleNamespace(page='reward_overlay')
        self.refuse(Native(raises(blocked('目标被遮挡，停止点击。'))),
                    plan=ActionPlan('signin', 'close', 'reward_overlay', 'reward_close_overlay', '关闭弹层'),
                    continuation_token=token)
        record = self.read_record()
        self.assertEqual((record['token'], record['overlay_close_attempted']), (token, True))
        self.assertEqual(record['uncertain'], '发送异常：WindowTemporarilyBlocked')


class Keys:
    """记下真的 LiveInput 按了什么。"""

    def __init__(self):
        self.events, self.native, self.fail = [], SimpleNamespace(action='点击'), lambda _: None

    def press(self, key):
        self.events.append(key)


@unittest.skipIf(roam.np is None or not importlib.util.find_spec('ok'), '需要 NumPy 和 OK 输入库')
class LiveInputTests(DispatchCase):
    """真的 LiveInput、PynputInteraction、NativeRewardDriver、网关和记录文件。"""

    @classmethod
    def setUpClass(cls):
        cls.live = roam.load_live()

    def setUp(self):
        super().setUp()
        INTERRUPTIONS.clear()
        self.addCleanup(INTERRUPTIONS.clear)
        self.task.config, live = {'自动执行授权': True}, self.live
        self.lose = self.cover = None    # 第几次核对前台、落点时出事
        self.looks = {'lose': 0, 'cover': 0}
        still = SimpleNamespace(sleep=lambda _: None, monotonic=lambda: 0.)
        self.enterContext(patch.object(live, 'time', still))
        self.enterContext(patch.object(roam.sys.modules[live.PynputInteraction.__module__], 'time', still))
        self.enterContext(patch.object(live, 'host_input_ready', lambda _: True))
        self.enterContext(patch.object(live, '_reclaim_enabled', lambda: False))
        self.enterContext(patch.object(live.Window, 'identify', lambda _: 'game'))
        live.win32api.GetAsyncKeyState = lambda key: 0
        live.win32gui.GetForegroundWindow = lambda: self.seen('lose')
        live.win32gui.WindowFromPoint = lambda _: self.seen('cover')
        live.win32gui.ClientToScreen = lambda hwnd, spot: tuple(spot)
        live.win32gui.GetCursorPos = lambda: self.pad.spot

    def seen(self, what):
        self.looks[what] += 1
        return 999 if getattr(self, what) in (self.looks[what], 'always') else 7

    def send(self, key, *, background=False, post=None):
        self.looks = {'lose': 0, 'cover': 0}
        keys, native = Keys(), object.__new__(self.live.LiveInput)
        self.keys, self.pad = keys, roam.Pad(keys)
        self.pad.release = lambda: keys.fail('up')
        native.target, native.size, native.identity = 7, (1920, 1080), 'game'
        native.is_background, native.point, native._click_tol, native._post = background, None, 0, post
        native.hwnd_window = SimpleNamespace(hwnd=7, top_hwnd=7, top_offset_x=0, top_offset_y=0, hwnds=[], visible_monitors=[])
        native.capture = SimpleNamespace(capture_hwnd=7, get_abs_cords=lambda x, y: (x, y))
        target = Target(key, None if key == ESC else (1500, 980))
        self.driver = NativeRewardDriver(native, self.task, self.lease, self.gateway)
        with roam.swapped(self.pad.modules()):
            return self.gateway.dispatch(ActionPlan('m', 'claim', 'HOME', key, '', timeout=1., mutating=True), self.lease,
                                         driver=self.driver, observe_fresh=lambda: (self.view, (target,)),
                                         target_ok=lambda *_: True)

    def test_every_window_check_comes_before_the_press(self):
        """轮流在每一处核对失焦或被挡：没有按键，记录撤回。都不出事时正好按一次。"""
        for key, what, least in ((ESC, 'lose', 2), ('rep_claim', 'lose', 5), ('rep_claim', 'cover', 5)):
            refused = place = 0
            while place <= self.looks[what]:    # 上一轮没轮到出事，说明每一处都试过了
                place += 1
                setattr(self, what, place)
                with self.subTest(key=key, what=what, place=place):
                    try:
                        self.send(key)
                    except WindowTemporarilyBlocked:
                        refused += 1
                        self.assertEqual((self.keys.events, self.journal.has_pending()), ([], False))
                    else:       # 没轮到，或者光标刚落下时被挡，挪回去再试成功
                        self.assertEqual((len(self.keys.events), self.read_record()['uncertain']), (1, ''))
                        self.journal.path.unlink()
            setattr(self, what, None)
            self.assertGreaterEqual(refused, least, (key, what))

    def test_error_once_pressed_keeps_the_record(self):
        for key in (ESC, 'rep_claim'):
            for step in ('按下', '松开'):
                with self.subTest(key=key, step=step):
                    real = Keys.press

                    def press(keys, name):
                        real(keys, name)
                        self.lose = self.cover = 'always'    # 按下后窗口也没了
                        keys.fail = raises_on_up
                        if step == '按下':
                            raise OSError('按下出错')

                    def raises_on_up(_):
                        raise OSError('松开出错')
                    with patch.object(Keys, 'press', press), self.assertRaises(OSError):
                        self.send(key)
                    self.lose = self.cover = None
                    self.assertEqual(len(self.keys.events), 1)
                    self.assertEqual(self.read_record()['uncertain'], '发送异常：OSError')
                    self.journal.path.unlink()

    def test_foreground_post_message_is_refused_before_it_posts(self):
        """同样轮流在每一处出事。投递后不能再核对窗口，否则已发出的记录会被撤回。"""
        for what in ('lose', 'cover'):
            refused = place = 0
            while place <= self.looks[what]:
                place += 1
                setattr(self, what, place)
                post = Mock()
                with self.subTest(what=what, place=place):
                    try:
                        self.send('rep_claim', post=post)
                    except WindowTemporarilyBlocked:
                        refused += 1
                        post.click.assert_not_called()
                        self.assertFalse(self.journal.has_pending())
                    else:
                        post.click.assert_called_once()
                        self.assertEqual(self.read_record()['uncertain'], '')
                        self.journal.path.unlink()
            setattr(self, what, None)
            self.assertGreater(refused, 1, what)
        post = Mock()
        post.click.side_effect = OSError('投递出错')
        with self.assertRaises(OSError):
            self.send('rep_claim', post=post)
        self.assertEqual(self.read_record()['uncertain'], '发送异常：OSError')

    def test_background_never_refuses_for_focus(self):
        post = Mock()
        self.lose = self.cover = 'always'
        self.send('rep_claim', background=True, post=post)
        post.click.assert_called_once()
        self.assertEqual(self.read_record()['uncertain'], '')


class DailyCases:
    """从真的一键日常进入：开菜单、进履迹或漫游，点领取时出事。"""
    EXTRA = '咖啡工坊'

    def setUp(self):
        super().setUp()
        self.addCleanup(INTERRUPTIONS.clear)
        self.path, self.ran = self.dir / 'daily-pending-reputation.json', []

        def one(daily, key):
            self.ran.append(key)
            return extras.result(key, ModuleStatus.COMPLETED, ''), True
        self.enterContext(patch.object(extras, 'go_home', lambda *_: None))
        self.enterContext(patch.object(extras, 'run_one', one))

    def reputation(self):
        game = menu.Game()
        game.ready, game.recovers = {38}, True
        return game

    def play(self, game, *modes, **config):
        if modes:
            return menu.play(game, self.dir, *modes, **config)
        return roam.play(game, self.dir, **config)

    def run_daily(self, game):
        modes = (menu.REP,) if isinstance(game, menu.Game) else ()
        return self.play(game, *modes, **{self.EXTRA: True})

    def refuse_claim(self, game):
        game.refuse = roam.Refused(3, roam.lost_focus)

    def test_window_does_not_come_back(self):
        game = self.reputation()
        game.recovers = False
        self.refuse_claim(game)
        report = self.run_daily(game)
        self.assertEqual(game.sent, [ESC, 'rep_entry'])
        self.assertEqual((self.path.exists(), report.pending, report.round_stopped, self.ran), (False, False, True, []))
        self.assertEqual(report.verified_count, 0)
        again = self.reputation()     # 下次运行照常领一次，追加任务也做
        report = self.run_daily(again)
        self.assertEqual((again.sent.count('rep_claim'), report.pending, self.ran), (1, False, [self.EXTRA]))

    def test_window_comes_back(self):
        """沿用总调度原有的窗口恢复：重新开页面再认一遍，礼盒总共只点一次，追加任务照做。"""
        game = roam.Game()
        game.recovers = True
        self.refuse_claim(game)
        report = self.run_daily(game)
        self.assertEqual((game.claims, report.pending, self.ran), (1, False, [self.EXTRA]))
        self.assertEqual(list(self.dir.glob('*.json')), [])

    def test_error_after_the_press_is_kept_and_not_repeated(self):
        game = self.reputation()
        game.fail = roam.Refused(3, roam.released_badly)
        report = self.run_daily(game)
        self.assertEqual((game.sent.count('rep_claim'), report.pending), (1, True))
        self.assertEqual(json.loads(self.path.read_bytes())['uncertain'], '发送异常：OSError')


@unittest.skipIf(roam.np is None, '需要 NumPy')
class DailyTests(DailyCases, roam.Fixture):
    pass


@unittest.skipIf(roam.np is None or not importlib.util.find_spec('ok'), '需要 NumPy 和 OK 输入库')
class LiveDailyTests(roam.RealDriver, DailyCases, roam.Fixture):
    def refuse_claim(self, game):
        hits = []

        def lose():
            if len(game.sent) == 2 and not hits:
                hits.append(1)
                return True
        self.lose = lose


class WithdrawUnsentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.journal = ActionJournal(self.dir / 'daily-pending.json', self.dir / 'estate-pending.txt')
        self.plan = ActionPlan('m', 'claim', 'HOME', 'CLAIM', '领取奖励', mutating=True)

    def test_removes_only_fresh_record_with_same_token(self):
        token = self.journal.begin(self.plan)
        self.assertFalse(self.journal.withdraw_unsent('m:claim:0'))
        self.assertFalse(self.journal.withdraw_unsent(''))
        self.assertTrue(self.journal.has_pending())
        self.assertTrue(self.journal.withdraw_unsent(token))
        self.assertFalse(self.journal.has_pending())
        self.assertFalse(self.journal.withdraw_unsent(token))

    def test_keeps_uncertain_overlay_and_corrupt_records(self):
        token = self.journal.begin(self.plan)
        self.journal.mark_uncertain(token, '发送异常：OSError')
        self.assertFalse(self.journal.withdraw_unsent(token))
        self.assertTrue(self.journal.path.exists())

        self.journal.path.unlink()
        claim = ActionPlan('signin', 'claim', 'HOME', 'signin_claim', '签到', mutating=True)
        token = self.journal.begin(claim)
        self.journal.reserve_overlay_close(token, 'signin')
        self.assertFalse(self.journal.withdraw_unsent(token))
        self.assertTrue(self.journal.path.exists())

        self.journal.path.write_text('{broken', encoding='utf8')
        self.assertFalse(self.journal.withdraw_unsent(token))
        self.assertEqual(self.journal.path.read_text(encoding='utf8'), '{broken')

    def test_incomplete_or_extra_fields_are_kept(self):
        token = self.journal.begin(self.plan)
        record = json.loads(self.journal.path.read_text(encoding='utf8'))
        for changed in ({k: v for k, v in record.items() if k != 'created_at'},
                        {**record, 'updated_at': 'x'}):
            with self.subTest(keys=sorted(changed)):
                self.journal.path.write_text(json.dumps(changed), encoding='utf8')
                self.assertFalse(self.journal.withdraw_unsent(token))
                self.assertEqual(json.loads(self.journal.path.read_text(encoding='utf8')), changed)

    def test_storage_errors_raise_and_keep_the_record(self):
        token = self.journal.begin(self.plan)
        for method in ('read_text', 'unlink'):
            with self.subTest(method=method), \
                    patch.object(type(self.journal.path), method, side_effect=PermissionError(13, '拒绝访问')):
                with self.assertRaises(OSError):
                    self.journal.withdraw_unsent(token)
            self.assertTrue(self.journal.path.exists())
        self.assertTrue(self.journal.withdraw_unsent(token))

    def test_never_touches_legacy_estate_record(self):
        token = self.journal.begin(self.plan)
        self.journal.legacy_path.write_text('old estate', encoding='utf8')
        self.assertTrue(self.journal.withdraw_unsent(token))
        self.assertEqual(self.journal.legacy_path.read_text(encoding='utf8'), 'old estate')
        self.assertTrue(self.journal.has_pending())


if __name__ == '__main__':
    unittest.main()
