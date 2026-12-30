"""PageSession / PageRun 在地产协助、每日送礼与抽卡导入中的语义等价回归测试。"""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from src.daily_flow import page_run
from src.daily_flow.failure import Kind, RECONNECT, known_cause
from src.daily_flow.page_run import PageRun, PageSession
from src.daily_flow.window_retry import RetryExhausted, WindowTemporarilyBlocked

try:
    from src.daily_flow.modules import estate_assist, gift
    from src.daily_flow.modules.reward_types import UnstableEvidence
    from src.gacha import importer
except ModuleNotFoundError as error:
    if error.name not in ('numpy', 'cv2'):
        raise
    estate_assist = gift = importer = None


@unittest.skipIf(importer is None, '需要 NumPy 与 OpenCV')
class PageRunAdoptionTests(unittest.TestCase):
    def make_env(self, *, has_info_set=True, expired=False, config=None, size=(1920, 1080),
                 target=7, same_window=True):
        window = NS(hwnd=7)
        other = window if same_window else NS(hwnd=7)
        native = NS(size=size, hwnd_window=window, target=target, check=Mock(),
                    _check_binding=Mock(), click_client=Mock())
        task_fields = dict(
            config=dict(config or {}),
            sleep=Mock(),
            check_exit_policy=Mock(),
            executor=NS(method=NS(hwnd_window=other)),
        )
        if has_info_set:
            task_fields['info_set'] = Mock()
        task = NS(**task_fields)
        lease = NS(assert_valid=Mock())
        gateway = NS(expired=Mock(return_value=expired))
        return task, native, lease, gateway

    def test_daily_runs_construct_without_info_set_or_gateway(self):
        # PendingGiftTests / test_frame_recovery / test_input_compat 构造时不要求 task.info_set 或 gateway。
        task, native, lease, _ = self.make_env(has_info_set=False)
        for run in (gift.GiftRun(task, native, lease, None, None),
                    estate_assist.EstateAssistRun(task, native, lease, None)):
            self.assertIsInstance(run, PageSession)
            self.assertNotIsInstance(run, PageRun)

    def test_daily_guard_preserves_exact_check_order_and_messages(self):
        cases = (
            (estate_assist.EstateAssistRun, estate_assist.ENABLED,
             '超过总超时，未发送输入', '地产协助已关闭，停止派人', '地产协助时窗口或客户区变化',
             lambda t, n, l, g: estate_assist.EstateAssistRun(t, n, l, g)),
            (gift.GiftRun, gift.ENABLED,
             '超过总超时，停止送礼', '每日送礼已关闭，停止送礼', '送礼时窗口或客户区变化',
             lambda t, n, l, g: gift.GiftRun(t, n, l, g, None)),
        )
        for cls, key, timeout_msg, disabled_msg, window_msg, build in cases:
            with self.subTest(cls=cls.__name__):
                events = []
                task, native, lease, gateway = self.make_env(config={key: True})
                lease.assert_valid = lambda: events.append('lease')
                task.check_exit_policy = lambda: events.append('exit')
                native.check = lambda: events.append('native')
                gateway.expired = lambda: (events.append('expired'), False)[1]
                run = build(task, native, lease, gateway)
                with patch.object(page_run, 'check_key_runtime', lambda _: events.append('key')):
                    run.guard()
                self.assertEqual(events, ['lease', 'key', 'exit', 'native', 'expired'])

                # 超时与关闭开关优先于窗口/客户区尺寸检查，且严格要求配置为 True（拒绝 'true'）。
                task, native, lease, gateway = self.make_env(expired=True, config={key: True}, size=(800, 600))
                with patch.object(page_run, 'check_key_runtime', lambda _: None):
                    with self.assertRaisesRegex(RuntimeError, timeout_msg):
                        build(task, native, lease, gateway).guard()

                for bad_value in (False, 'true', 1, None):
                    task, native, lease, gateway = self.make_env(config={key: bad_value}, size=(800, 600))
                    with patch.object(page_run, 'check_key_runtime', lambda _: None):
                        with self.assertRaisesRegex(RuntimeError, disabled_msg):
                            build(task, native, lease, gateway).guard()

                for bad_window in (dict(size=(800, 600)), dict(same_window=False), dict(target=99)):
                    task, native, lease, gateway = self.make_env(config={key: True}, **bad_window)
                    with patch.object(page_run, 'check_key_runtime', lambda _: None):
                        with self.assertRaisesRegex(RuntimeError, window_msg):
                            build(task, native, lease, gateway).guard()
                cause = known_cause(window_msg)
                self.assertEqual((cause.kind, cause.action), (Kind.STOPPED, RECONNECT))

    def test_daily_wait_propagates_focus_loss_without_window_retry(self):
        for name, build in (
            ('estate_assist', lambda t, n, l, g: estate_assist.EstateAssistRun(t, n, l, g)),
            ('gift', lambda t, n, l, g: gift.GiftRun(t, n, l, g, None)),
        ):
            with self.subTest(name=name):
                task, native, lease, gateway = self.make_env(
                    config={estate_assist.ENABLED: True, gift.ENABLED: True},
                )
                native.check.side_effect = WindowTemporarilyBlocked('所选窗口不在前台，已停止输入。')
                run = build(task, native, lease, gateway)
                with patch.object(page_run, 'check_key_runtime', lambda _: None):
                    with self.assertRaises(WindowTemporarilyBlocked):
                        run.wait(lambda _: True, 3)
                task.sleep.assert_not_called()
                native._check_binding.assert_not_called()

    def test_estate_assist_wait_keeps_unstable_evidence_and_coordinate_jitter(self):
        task, native, lease, gateway = self.make_env(config={estate_assist.ENABLED: True})
        now = [0.]
        task.sleep = lambda s: now.__setitem__(0, now[0] + s)
        run = estate_assist.EstateAssistRun(task, native, lease, gateway)
        points = iter([(100, 200), (103, 197)])
        run.frame = lambda: next(points)
        with patch.object(estate_assist, 'monotonic', lambda: now[0]):
            self.assertEqual(run.wait(lambda f: f, 1), (103, 197))
            run.frame = lambda: None
            with self.assertRaises(UnstableEvidence):
                run.wait(lambda f: f, .3, '未稳定')

    def test_gift_wait_keeps_non_positive_budget_and_mock_frame_compat(self):
        task, native, lease, gateway = self.make_env(config={gift.ENABLED: True})
        run = gift.GiftRun(task, native, lease, gateway, None)
        calls = []
        run.frame = lambda: (calls.append(1), Mock())[1]
        with patch.object(gift, 'monotonic', lambda: 10.):
            self.assertIsNone(run.wait(lambda _: True, 0))
            self.assertIsNone(run.wait(lambda _: True, -1))
        self.assertEqual(calls, [])

        # 正常等待传入 Mock 帧也不会触发 loading_percent 下标崩溃。
        clock = iter(range(100))
        with patch.object(gift, 'monotonic', lambda: next(clock) / 10):
            self.assertEqual(run.wait(lambda _: 'ok', 2), 'ok')

    def test_gacha_inherits_page_run_guard_pause_and_click(self):
        task, native, lease, _ = self.make_env()
        run = importer.GachaRun(task, native, lease, None)
        with patch.object(page_run, 'check_key_runtime', lambda _: None):
            run.click('records', (120, 240))
        native.click_client.assert_called_once_with('gacha_records', (120, 240), run.guard)

        run.pause(2.)
        self.assertEqual(native._check_binding.call_count, 10)
        self.assertEqual(task.sleep.call_count, 10)

        # pause() 绝不静默跳过 _check_binding（缺方法直接报错，F10 中断立刻停止后续等待）。
        no_bind = NS(size=(1920, 1080), hwnd_window=native.hwnd_window, target=7, check=Mock())
        with self.assertRaises(AttributeError):
            importer.GachaRun(task, no_bind, lease, None).pause(.4)
        native._check_binding.side_effect = [None, RuntimeError('按下 F10')]
        task.sleep.reset_mock()
        with self.assertRaisesRegex(RuntimeError, '按下 F10'):
            run.pause(2.)
        self.assertEqual(task.sleep.call_count, 1)

        task, native, lease, _ = self.make_env(size=(800, 600))
        with patch.object(page_run, 'check_key_runtime', lambda _: None):
            with self.assertRaisesRegex(RuntimeError, '导入抽卡记录时窗口或客户区变化'):
                importer.GachaRun(task, native, lease, None).guard()
        cause = known_cause('导入抽卡记录时窗口或客户区变化')
        self.assertEqual((cause.kind, cause.action), (Kind.STOPPED, RECONNECT))

    def test_gacha_wait_preserves_per_call_unfocus_retry_and_sleep_cadence(self):
        task, native, lease, _ = self.make_env()
        now, sleeps = [0.], []

        def sleep(seconds):
            sleeps.append(seconds)
            now[0] += seconds

        task.sleep = sleep
        run = importer.GachaRun(task, native, lease, None)
        # 第 1 次读帧失焦 2 次后成功，第 2 次读帧再失焦 2 次后成功（累计 4 次 > 3）：
        # 沿用逐次 fresh() 重置 reading，不会因累计达到 3 次提前抛出 RetryExhausted。
        outcomes = iter([
            WindowTemporarilyBlocked('失焦1'), WindowTemporarilyBlocked('失焦2'), 'ok',
            WindowTemporarilyBlocked('失焦3'), WindowTemporarilyBlocked('失焦4'), 'ok',
        ])

        def frame():
            item = next(outcomes)
            if isinstance(item, Exception):
                raise item
            return item

        run.frame = frame
        with patch.object(importer, 'monotonic', lambda: now[0]), \
                patch.object(page_run, 'loading_percent', side_effect=AssertionError('不应调用 loading_percent')):
            self.assertEqual(run.wait(lambda f: f, 10), 'ok')
        self.assertEqual(sleeps.count(.05), 1)
        self.assertEqual(native._check_binding.call_count, 40)

        # 单次读帧连续失焦 4 次仍触发 RetryExhausted。
        run.frame = Mock(side_effect=WindowTemporarilyBlocked('持续失焦'))
        with patch.object(importer, 'monotonic', lambda: now[0]):
            with self.assertRaises(RetryExhausted):
                run.wait(lambda f: f, 10)

    def test_gacha_act_preserves_open_timeout_and_post_reconnect_reclick(self):
        # stable: 断线后连续两张新画面确认仍在原页 -> 补点并成功；
        # gone: 断线后已离开原页 -> 不补点，并完整等待预期的 15 秒超时；
        # split: 断线前一张原页 + 恢复首帧原页 + 下一帧离开 -> 跨断线不配对，不补点。
        cases = (
            ('stable', 2, ((True, 'still'), (False, 'still')), (False, 'still')),
            ('gone', 1, ((True, 'other'),), (False, 'other')),
            ('split', 1, ((False, 'still'), (True, 'still')), (False, 'other')),
        )
        for mode, expected_clicks, after_wait, tail in cases:
            with self.subTest(mode=mode):
                task, native, lease, _ = self.make_env()
                now, clicks, script = [0.], [], iter(after_wait)
                task.sleep = lambda s: now.__setitem__(0, now[0] + s)
                run = importer.GachaRun(task, native, lease, None)

                def next_frame():
                    if len(clicks) >= 2:
                        resumed, screen = False, 'done'
                    elif now[0] < 1.5:
                        resumed, screen = False, tail[1]
                    else:
                        resumed, screen = next(script, tail)
                    run.gate.resumed = resumed
                    return screen

                run.frame = next_frame
                with patch.object(importer, 'monotonic', lambda: now[0]):
                    if expected_clicks == 2:
                        self.assertTrue(
                            run.act(lambda: clicks.append(now[0]),
                                    lambda f: f == 'still', lambda f: f == 'done', '失败'),
                        )
                    else:
                        with self.assertRaisesRegex(RuntimeError, '失败'):
                            run.act(lambda: clicks.append(now[0]),
                                    lambda f: f == 'still', lambda f: f == 'done', '失败')
                        self.assertGreaterEqual(now[0], 15.)
                self.assertEqual(len(clicks), expected_clicks)


if __name__ == '__main__':
    unittest.main()
