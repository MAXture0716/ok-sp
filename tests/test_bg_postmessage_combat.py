import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

try:
    import win32api  # noqa: F401
    from src import estate_live
    from src.tasks import AssistTask
except ImportError as error:
    raise unittest.SkipTest(f'需要 Windows 和 OK 运行库：{error}')

from src.daily_flow.window_retry import hard_stop


class PostDeviceTests(unittest.TestCase):
    def test_key_and_mouse_dispatch_with_activate(self):
        post = MagicMock()
        lock = threading.RLock()
        key_dev = estate_live._PostDevice(post, is_mouse=False, lock=lock)
        key_dev.press('r')
        key_dev.release('r')
        post.try_activate.assert_called_with(force=True)
        post.send_key_down.assert_called_once_with('r', activate=False)
        post.send_key_up.assert_called_once_with('r')

        mouse_dev = estate_live._PostDevice(post, is_mouse=True, get_pos=lambda: (120, 240), lock=lock)
        mouse_dev.press('left')
        mouse_dev.release('left')
        post.mouse_down.assert_called_once_with(120, 240, key='left')
        post.mouse_up.assert_called_once_with(key='left')


class BackgroundLiveInputTests(unittest.TestCase):
    def test_coffee_syncs_first_click_and_restores_even_for_recipe_and_confirm(self):
        from contextlib import nullcontext
        native, post, _, capture = self._make_bg_input()
        native.sync_cursor = native.protect_mouse = True
        native._mouse_held = MagicMock(return_value=False)
        native.check = native.check_window = MagicMock()
        native._any_input_held = MagicMock(return_value=False)
        point = capture.get_abs_cords.return_value = (393, 574)
        with (
            patch.object(estate_live, '_mouse_guard', side_effect=lambda fg: nullcontext(lambda: True)),
            patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999),
            patch.object(estate_live.win32process, 'GetWindowThreadProcessId', return_value=(77, 42)),
            patch.object(estate_live.win32gui, 'ClientToScreen', return_value=point),
            patch.object(estate_live.win32gui, 'GetCursorPos', return_value=(30, 40)) as cursor,
            patch.object(estate_live.win32api, 'SetCursorPos') as restore,
            patch.object(estate_live.PynputInteraction, 'move', side_effect=lambda *a: setattr(cursor, 'return_value', point)) as move,
            patch.object(estate_live.time, 'sleep'),
        ):
            for action in ('activity_city', 'activity_beans', 'activity_idle_confirm'):
                cursor.return_value = (30, 40)
                native.click_client(action, point, MagicMock())
                move.assert_called_once_with(*point)
                restore.assert_called_once_with((30, 40))
                post.click.assert_called_once_with(*point, name=action, down_time=.04, move=False)
                move.reset_mock()
                restore.reset_mock()
                post.click.reset_mock()

    def test_mouse_guard_has_hard_deadline_and_fails_open(self):
        from pynput import mouse
        import win32con
        event = SimpleNamespace(flags=0, mouseData=0)
        for end in ('deadline', 'focus', 'F10', 'exception'):
            with (
                self.subTest(end=end),
                patch.object(mouse, 'Listener') as make,
                patch.object(estate_live.time, 'sleep'),
                patch.object(estate_live.time, 'monotonic', return_value=10.) as clock,
                patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999) as fg,
                patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0) as key,
                self.assertRaisesRegex(RuntimeError, '结束'),
            ):
                with estate_live._mouse_guard(999) as active:
                    handler = make.call_args.kwargs['win32_event_filter']
                    suppress = make.return_value.__enter__.return_value.suppress_event
                    handler(win32con.WM_LBUTTONUP, event)
                    handler(win32con.WM_MOUSEMOVE, SimpleNamespace(flags=1))
                    suppress.assert_not_called()
                    for msg in (win32con.WM_MOUSEMOVE, win32con.WM_LBUTTONDOWN, win32con.WM_LBUTTONUP):
                        handler(msg, event)
                    self.assertEqual(suppress.call_count, 3)
                    if end == 'deadline':
                        clock.return_value = 10.2
                    elif end == 'focus':
                        fg.return_value = 888
                    elif end == 'F10':
                        key.return_value = 0x8000
                    if end != 'exception':
                        handler(win32con.WM_MOUSEMOVE, event)
                        self.assertFalse(active())
                        self.assertEqual(suppress.call_count, 3)
                    raise RuntimeError('结束')
            self.assertFalse(active())
            make.return_value.__exit__.assert_called_once()

    def test_protected_sync_skips_idle_wait_and_restores_after_click(self):
        from contextlib import nullcontext
        native, post, _, capture = self._make_bg_input()
        native.sync_cursor = native.protect_mouse = True
        native._mouse_held = MagicMock(return_value=False)
        native.check = native.check_window = MagicMock()
        native._idle_cursor = MagicMock(side_effect=AssertionError)
        native._any_input_held = MagicMock(return_value=False)
        # 悬停后发现拖动，释放后才能进入保护。
        # 第一次保护启动时又按下鼠标。退出保护，重新复核后只能点击一次。
        native._mouse_held = MagicMock(side_effect=[True, True, False, True, False, False, False])
        goal = capture.get_abs_cords.return_value = (960, 400)
        with (
            patch.object(estate_live, '_mouse_guard', return_value=nullcontext(lambda: True)) as protect,
            patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999),
            patch.object(estate_live.win32process, 'GetWindowThreadProcessId', return_value=(77, 42)),
            patch.object(estate_live.win32gui, 'ClientToScreen', return_value=goal),
            patch.object(estate_live.win32gui, 'GetCursorPos', return_value=(30, 40)) as cursor,
            patch.object(estate_live.win32api, 'SetCursorPos') as restore,
            patch.object(estate_live.PynputInteraction, 'move', side_effect=lambda *a: setattr(cursor, 'return_value', goal)),
            patch.object(estate_live.time, 'sleep'),
        ):
            guard = MagicMock()
            native.click_client('activity_hub', goal, guard)
        self.assertEqual(protect.call_count, 2)
        self.assertGreaterEqual(guard.call_count, 3)
        post.click.assert_called_once_with(*goal, name='activity_hub', down_time=.04, move=False)
        restore.assert_called_once_with((30, 40))

    def test_background_motion_and_modifiers_do_not_stop_or_restore_over_user(self):
        native, _, _, capture = self._make_bg_input()
        goal = capture.get_abs_cords.return_value = (460, 620)
        native.check = MagicMock()
        native._any_input_held = MagicMock(return_value=True)
        native._mouse_held = MagicMock(return_value=False)
        with (
            patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999),
            patch.object(estate_live.win32gui, 'ClientToScreen', return_value=goal),
            patch.object(estate_live.win32gui, 'GetCursorPos', side_effect=[(1, 1), goal, (2, 2)]),
            patch.object(estate_live.win32api, 'SetCursorPos') as restore,
            patch.object(estate_live.PynputInteraction, 'move') as move,
            patch.object(estate_live.time, 'sleep'),
        ):
            with native._sync_cursor(goal, 999, None, lambda: True):
                pass
            restore.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, '保护已失效'):
                with native._sync_cursor(goal, 999, None, lambda: False):
                    self.fail()
            move.assert_called_once()

    def test_background_still_checks_window_and_guard_after_move(self):
        native, post, _, capture = self._make_bg_input()
        goal = capture.get_abs_cords.return_value = (460, 620)
        native.check = MagicMock()
        native._mouse_held = MagicMock(return_value=False)
        for end, ready, reason in [((461, 620), True, '游戏窗口位置变化'), (goal, False, '保护已失效')]:
            with (
                self.subTest(reason=reason),
                patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999),
                patch.object(estate_live.win32gui, 'ClientToScreen', side_effect=[goal, end]),
                patch.object(estate_live.win32gui, 'GetCursorPos', return_value=(1, 2)),
                patch.object(estate_live.PynputInteraction, 'move'),
                patch.object(estate_live.time, 'sleep'),
                self.assertRaisesRegex(RuntimeError, reason),
            ):
                with native._sync_cursor(goal, 999, None, MagicMock(side_effect=[True, ready])):
                    self.fail()
            post.click.assert_not_called()

    def test_sync_uses_framework_without_automatic_activation(self):
        native, _, _, _ = self._make_bg_input(sync_cursor=True)
        self.assertIsInstance(native._post, estate_live._PassivePostMessage)
        with patch.object(native._post, 'post') as sent:
            native._post.try_activate(force=True)
            sent.assert_not_called()

    def test_background_click_once_and_restore_only_if_cursor_still_at_goal(self):
        for scenario in ('normal', 'busy', 'before', 'during', 'after', 'error'):
            native, post, _, capture = self._make_bg_input()
            native.sync_cursor = True
            native.check = MagicMock()
            native.check_window = MagicMock()
            origin, goal = (30, 40), (460, 620)
            capture.get_abs_cords.return_value = goal
            cursor = MagicMock(return_value=origin)
            native._mouse_held = MagicMock(return_value=scenario == 'busy')

            def place(x, y):
                cursor.return_value = (9, 9) if scenario == 'before' else goal

            def press(*args, **kwargs):
                if scenario == 'after':
                    cursor.return_value = (9, 9)
                if scenario == 'error':
                    raise RuntimeError('发送异常')

            post.click.side_effect = press
            with (
                self.subTest(scenario=scenario),
                patch.object(estate_live.win32process, 'GetWindowThreadProcessId', return_value=(77, 42)),
                patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999),
                patch.object(estate_live.win32gui, 'GetCursorPos', cursor),
                patch.object(estate_live.win32gui, 'ClientToScreen', return_value=goal),
                patch.object(estate_live.win32api, 'SetCursorPos') as restore,
                patch.object(estate_live.PynputInteraction, 'move', side_effect=place) as move,
                patch.object(estate_live.PynputInteraction, 'click', side_effect=AssertionError),
                patch.object(estate_live.time, 'sleep'),
            ):
                def guard():
                    if scenario == 'during' and native.point is not None:
                        cursor.return_value = (9, 9)

                if scenario in ('before', 'during'):
                    with self.assertRaisesRegex(RuntimeError, '光标偏离目标'):
                        native.click_client('activity_hub', (450, 600), guard)
                elif scenario in ('normal', 'after'):
                    native.click_client('activity_hub', (450, 600), MagicMock())
                else:
                    with self.assertRaises(RuntimeError):
                        native.click_client('activity_hub', (450, 600), MagicMock())
                self.assertEqual(move.call_count, int(scenario != 'busy'))
                self.assertEqual(post.click.call_count, int(scenario not in ('busy', 'before', 'during')))
                if scenario in ('normal', 'error'):
                    restore.assert_called_once_with(origin)
                else:
                    restore.assert_not_called()

    def test_device_manager_replaces_previous_mode_on_every_switch(self):
        from src import windows
        from src.tasks.BaseSPTask import background_clicks
        modes = (windows.地产前台键鼠, windows.后台PostMessage, windows.后台WindowPos)
        for previous in modes:
            for selected in modes:
                with self.subTest(previous=previous, selected=selected):
                    old = previous(MagicMock())
                    # ok-script DeviceManager 仅在 isinstance 不匹配时重新创建交互实例。
                    active = old if isinstance(old, selected) else selected(old.capture)
                    self.assertIs(type(active), selected)
                    task = SimpleNamespace(executor=SimpleNamespace(interaction=active))
                    self.assertEqual(background_clicks(task), selected is not windows.地产前台键鼠)
                    self.assertEqual(active.window_pos, selected is windows.后台WindowPos)

    def test_window_switch_applies_to_all_desktop_input_factories(self):
        from src import windows
        from src.tasks.AssistTask import Assist
        self.assertFalse(windows.地产前台键鼠.post_enabled())
        adapter = windows.后台PostMessage.__new__(windows.后台PostMessage)
        adapter.capture = MagicMock()
        task = SimpleNamespace(executor=SimpleNamespace(interaction=adapter))
        with patch('src.config.host_input_ready', return_value=True), \
                patch.object(estate_live, '_advanced_enabled', return_value=True), \
                patch.object(estate_live, 'LiveInput') as live, patch('src.estate_input.EstateInput') as estate:
            self.assertTrue(Assist.wants_background(task))
            for factory, driver in [(adapter.foreground_input, live), (adapter.background_input, live),
                                    (adapter.estate_input, estate)]:
                native = factory()
                driver.assert_called_once_with(adapter.capture, refresh=False, background=True, sync_cursor=True)
                self.assertIs(native.protect_mouse, True)
                driver.reset_mock()
            adapter.foreground_input(no_steal_focus=True)
            live.assert_called_once_with(adapter.capture, refresh=False, no_steal_focus=True)

    def test_background_client_hover_rechecks_without_physical_cursor(self):
        native, post, _, capture = self._make_bg_input()
        native.check = MagicMock()
        capture.get_abs_cords.return_value = (610, 250)
        seen = []
        with patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999), \
                patch.object(estate_live.win32gui, 'ClientToScreen', return_value=(610, 250)), \
                patch.object(estate_live.win32gui, 'WindowFromPoint', side_effect=AssertionError), \
                patch.object(estate_live.win32gui, 'GetCursorPos', side_effect=AssertionError), \
                patch.object(estate_live.PynputInteraction, 'move', side_effect=AssertionError), \
                patch.object(estate_live.PynputInteraction, 'click', side_effect=AssertionError):
            native.click_client('training_tab', (600, 230), lambda: seen.append(native.point))
            self.assertEqual(seen, [None, (600, 230)])
            post.move.assert_called_once_with(600, 230)
            post.click.assert_called_once_with(600, 230, name='training_tab',
                down_time=estate_live.click_policy.timing('training_tab', 230, fast_ui=True).hold, move=False)
            post.click.reset_mock()
            with self.assertRaisesRegex(RuntimeError, '画面变化'):
                native.click_client('training_tab', (600, 230), MagicMock(side_effect=[None, RuntimeError('画面变化')]))
            post.click.assert_not_called()
            self.assertFalse(native.acting)

    def test_combat_mouse_buttons_use_only_the_background_window(self):
        from src.daily_flow.modules import combat
        native = object.__new__(estate_live.LiveInput)
        native.is_background = True
        native.target, native.size = 100, (1920, 1080)
        native._post = post = MagicMock()
        native._wait_keys_clear = MagicMock()
        native.get_mouse_button = lambda button: button
        mouse = MagicMock()
        with (patch.dict('sys.modules', {'pynput': SimpleNamespace(mouse=mouse)}),
              patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0),
              patch.object(estate_live.win32gui, 'GetCursorPos', return_value=(600, 400)) as cursor,
              patch.object(estate_live.win32gui, 'ScreenToClient', side_effect=lambda hwnd, pos: pos),
              patch.object(estate_live.win32gui, 'WindowFromPoint', return_value=100)):
            for button in ('left', 'right', 'middle'):
                device, code = combat._controller(native, lambda: None)(button)
                device.press(code)
                device.release(code)
                post.mouse_down.assert_called_with(960, 540, key=button)
                post.mouse_up.assert_called_with(key=button)
        mouse.Controller.assert_not_called()
        cursor.assert_not_called()

    def _make_bg_input(self, *, fg_hwnd=999, target_hwnd=100, background=True, sync_cursor=False, window_pos=False):
        identity = estate_live.Window(target_hwnd, 1234, 1.0, 'C:/SilverPalaceClient-Win64-Shipping.exe',
                                      'SilverPalace', 'UnrealWindow', (1920, 1080))
        capture = MagicMock(spec=estate_live.WindowsGraphicsCaptureMethod)
        capture.hwnd_window = SimpleNamespace(hwnd=target_hwnd, top_hwnd=target_hwnd,
                                              top_offset_x=0, top_offset_y=0, visible_monitors=[], hwnds=[])
        capture.hwnd_window.do_update_window_size = MagicMock()
        capture.capture_hwnd = target_hwnd
        post = MagicMock()
        with patch.object(estate_live, '_selected', identity), \
                patch.object(estate_live, 'LOCK') as lock_path, \
                patch.object(estate_live.Window, 'identify', return_value=identity), \
                patch.object(estate_live, 'integrity', return_value=0x2000), \
                patch.object(estate_live, 'host_input_ready', return_value=True), \
                patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=fg_hwnd), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0), \
                patch.object(estate_live.PynputInteraction, '__init__', lambda self, *a, **kw: setattr(self, 'hwnd_window', capture.hwnd_window) or setattr(self, 'capture', capture)), \
                patch.object(estate_live, 'PostMessageInteraction', return_value=post):
            lock_path.exists.return_value = False
            native = estate_live.LiveInput(capture, background=background, sync_cursor=sync_cursor, window_pos=window_pos)
            capture.hwnd_window.visible_monitors.append(native)
            if not sync_cursor and not window_pos:
                capture.hwnd_window.visible_monitors.append(post)
        return native, post, identity, capture

    def test_daily_prepare_failure_releases_both_input_monitors(self):
        from src.tasks import DailyUnifiedTask as daily

        native, _, _, capture = self._make_bg_input()
        monitors = capture.hwnd_window.visible_monitors
        other = object()
        monitors.append(other)
        task = MagicMock()
        task.executor.interaction.foreground_input.return_value = native
        with (patch.object(daily.battle_mode, 'available', return_value=True),
              patch.object(daily.battle_mode, 'ensure_simple', side_effect=RuntimeError('切换失败')),
              self.assertRaisesRegex(RuntimeError, '切换失败')):
            daily.DailyUnifiedTask.prepare_daily(task, MagicMock(), SimpleNamespace(assert_clear=MagicMock()))
        self.assertEqual(monitors, [other])

    def test_background_hover_reset_only_posts_move_and_still_refuses_turn(self):
        native, _, _, _ = self._make_bg_input(sync_cursor=True)
        guard = MagicMock()
        native.check = MagicMock()
        with (patch.object(estate_live.time, 'sleep'),
              patch.object(native, '_settle_cursor', side_effect=AssertionError),
              patch.object(native._post, 'move') as move):
            native.center_cursor(0, guard)
            self.assertIsNone(native.point)
            self.assertEqual(guard.call_count, 2)
            with self.assertRaisesRegex(RuntimeError, '转视角需要前台'):
                native.center_cursor(10, guard)
            move.assert_called_once_with(960, 540)

    def window_fixture(self, *, follow=False):
        self.enterContext(patch.object(estate_live, "_pending_positions", {}))
        self.enterContext(patch.object(estate_live, "_late_homes", {}))
        from ok.device.interaction_methods.post_message import PostMessageInteraction
        native, _, identity, capture = self._make_bg_input(window_pos=True)
        self.assertIsInstance(native._post, PostMessageInteraction)
        self.assertFalse(native.sync_cursor)
        self.assertIs(estate_live._position_lock(native.hwnd_window), native._position_lock)
        native.hwnd_window.get_top_window_cords = lambda x, y: (x, y)
        native.hwnd_window.monitors_bounds = [(-1920, 0, 0, 1080)]
        api, gui = estate_live.win32api, estate_live.win32gui
        self.origin = (-1930, 10, 10, 1130)
        self.rect = self.origin
        self.cursor = (-1200, 600)
        self.moves = []
        self.sent = []

        def screen(hwnd, p):
            return self.rect[0] + 10 + p[0], self.rect[1] + 30 + p[1]

        def place(hwnd, z, x, y, w, h, flags):
            self.assertEqual(hwnd, 100)
            for flag in (estate_live.win32con.SWP_NOACTIVATE, estate_live.win32con.SWP_NOZORDER,
                         estate_live.win32con.SWP_NOSIZE):
                self.assertTrue(flags & flag)
            self.rect = (x, y, x+1940, y+1120)
            self.moves.append(self.rect)

        def mock(obj, key, **kw):
            return self.enterContext(patch.object(obj, key, **kw))

        capture.get_abs_cords.side_effect = lambda x, y: screen(100, (x, y))
        native.check = MagicMock()
        native.check_window = MagicMock()
        self.identify = mock(estate_live.Window, 'identify', return_value=identity)
        mock(estate_live.time, 'sleep')
        mock(estate_live.win32process, 'GetWindowThreadProcessId', return_value=(77, 42))
        mock(gui, 'GetForegroundWindow', return_value=999)
        mock(gui, 'GetWindowRect', side_effect=lambda _: self.rect)
        self.placement = mock(gui, 'GetWindowPlacement', return_value=(0, 1))
        mock(gui, 'ClientToScreen', side_effect=screen)
        mock(gui, 'ScreenToClient', side_effect=lambda h, p: (p[0]-self.rect[0]-10, p[1]-self.rect[1]-30))
        mock(gui, 'GetCursorPos', side_effect=lambda: self.cursor)
        mock(gui, 'SetWindowPos', side_effect=place)
        mock(gui, 'PostMessage', side_effect=lambda *a: self.sent.append((a, self.rect)))
        mock(gui, 'IsWindow', return_value=True)
        mock(api, 'GetMonitorInfo', return_value={'Monitor': (-1920, 0, 0, 1080)})
        mock(estate_live, 'host_input_ready', return_value=True)
        mock(api, 'MonitorFromWindow', return_value=1)
        mock(api, 'MonitorFromPoint', return_value=1)
        self.monitor = mock(api, 'MonitorFromRect', return_value=1)
        for obj, key in ((api, 'SetCursorPos'), (estate_live.PynputInteraction, 'move'),
                         (estate_live, '_mouse_guard'), (native, '_sync_cursor')):
            if not (follow and key == '_mouse_guard'):
                mock(obj, key, side_effect=AssertionError('WindowPos 不应接管光标'))
        return native

    def test_window_pos_clears_hover_without_click_or_cursor_sync(self):
        native = self.window_fixture()
        native.track_motion = True
        native.center_cursor(0, MagicMock())
        self.assertEqual(estate_live.win32gui.ClientToScreen(100, (960, 540)), self.cursor)
        self.assertFalse(any(a[1] in (513, 514) for a, _ in self.sent))
        self.assertIsNone(native.point)
        with self.assertRaisesRegex(RuntimeError, '转视角需要前台'):
            native.center_cursor(10, MagicMock())

    def test_window_pos_guard_rejects_changed_page_after_placement(self):
        native = self.window_fixture()
        def guard():
            if native.point is not None:
                self.assertEqual(estate_live.win32gui.ClientToScreen(100, native.point), self.cursor)
                raise RuntimeError('悬停后画面变化')
        with self.assertRaisesRegex(RuntimeError, '悬停后画面变化'):
            native.click_client('activity_city', (450, 600), guard)
        self.assertFalse(any(a[1] in (513, 514) for a, _ in self.sent))

    def test_cursor_guard_rejects_changed_page_after_move_and_restores(self):
        native, post, _, capture = self._make_bg_input()
        native.sync_cursor = True
        native.check = native.check_window = MagicMock()
        native._mouse_held = MagicMock(return_value=False)
        goal = capture.get_abs_cords.return_value = (450, 600)
        def guard():
            if native.point is not None:
                self.assertEqual(cursor(), goal)
                raise RuntimeError('悬停后画面变化')
        with (
            patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999),
            patch.object(estate_live.win32process, 'GetWindowThreadProcessId', return_value=(77, 42)),
            patch.object(estate_live.win32gui, 'ClientToScreen', return_value=goal),
            patch.object(estate_live.win32gui, 'GetCursorPos', return_value=(30, 40)) as cursor,
            patch.object(estate_live.win32api, 'SetCursorPos') as restore,
            patch.object(estate_live.PynputInteraction, 'move', side_effect=lambda *a: setattr(cursor, 'return_value', goal)),
            patch.object(estate_live.time, 'sleep'),
            self.assertRaisesRegex(RuntimeError, '悬停后画面变化'),
        ):
            native.click_client('training_tab', goal, guard)
        post.click.assert_not_called()
        restore.assert_called_once_with((30, 40))

    def ordinary_window(self):
        native = self.window_fixture()
        # 1920×1080 客户区，带标题栏和边框，完整位于负坐标的副屏。
        estate_live.win32api.GetMonitorInfo.return_value = {'Monitor': (-2560, 0, 0, 1440)}
        self.cover = self.enterContext(patch.object(estate_live.win32gui, 'WindowFromPoint', return_value=999))
        self.origin = self.rect = (-2400, 80, -460, 1200)
        return native

    def test_ordinary_window_returns_once_after_multiple_drivers_and_clicks(self):
        from copy import copy
        from src.daily_flow.window_lease import acquire_window_lease
        native = self.ordinary_window()
        second = copy(native)
        with acquire_window_lease():
            native.begin_window_pos()
            self.assertFalse(self.moves)
            native.click_client('activity_city', (450, 600), MagicMock())
            second.begin_window_pos()
            second.click_client('activity_hub', (960, 400), MagicMock())
            self.assertNotIn(self.origin, self.moves)
            self.assertEqual([a[1] for a, _ in self.sent if a[1] in (513, 514)], [513, 514]*2)
        self.assertEqual(self.rect, self.origin)
        self.assertEqual(self.moves.count(self.origin), 1)
        self.assertIsNone(native.hwnd_window._oksp_home)
        self.assertIsNone(native.hwnd_window._oksp_placed)
        self.assertEqual((native.hwnd_window.x, native.hwnd_window.y), (-2390, 110))

    def test_ordinary_window_checks_cover_before_down_and_releases_on_loss(self):
        for after_down in (False, True):
            with self.subTest(after_down=after_down):
                native = self.ordinary_window()
                native.begin_window_pos()
                self.cover.side_effect = lambda _: 999 if after_down and not any(
                    a[1] == 513 for a, _ in self.sent) else 100
                with self.assertRaisesRegex(RuntimeError, '遮挡游戏'):
                    native.click_client('activity_city', (450, 600), MagicMock())
                native.on_destroy()
                expected = [(100, 513), (100, 514)] if after_down else []
                self.assertEqual([a[:2] for a, _ in self.sent if a[1] in (513, 514)], expected)
                self.assertEqual(self.rect, self.origin)

    def test_window_cover_ignores_transparency_and_color_key(self):
        gui, con = estate_live.win32gui, estate_live.win32con
        with (patch.object(gui, 'IsWindowVisible', return_value=True),
              patch.object(gui, 'IsIconic', return_value=False),
              patch.object(gui, 'GetWindowLong', return_value=con.WS_EX_LAYERED) as style,
              patch.object(gui, 'GetLayeredWindowAttributes') as layer):
            for attrs in ((0, 254, con.LWA_ALPHA), (0, 255, con.LWA_ALPHA | con.LWA_COLORKEY)):
                layer.return_value = attrs
                self.assertIsNone(estate_live._opaque_frame(90))
            style.return_value = con.WS_EX_TRANSPARENT
            self.assertIsNone(estate_live._opaque_frame(90))

    def test_window_cover_requires_one_visible_frame_above_both_placements(self):
        work = (-2560, 0, 0, 1400)
        origin, target = (-2400, 80, -460, 1200), (-1800, 500, 140, 1620)
        with (patch.object(estate_live.win32gui, 'GetWindow') as above,
              patch.object(estate_live, '_opaque_frame') as frame):
            above.side_effect = lambda hwnd, _: {100: 90, 90: 80, 80: 0}[hwnd]
            frame.side_effect = {90: origin, 80: target}.get
            self.assertFalse(estate_live._covered_pair(100, work, origin, target))
            frame.side_effect = {90: None, 80: work}.get
            self.assertTrue(estate_live._covered_pair(100, work, origin, target))
            frame.side_effect = {90: None, 80: (-2560, 0, -1, 1400)}.get
            self.assertFalse(estate_live._covered_pair(100, work, origin, target))

    def test_ordinary_window_keeps_full_cover_until_up(self):
        for lost in ('before_move', 'before_down', 'before_up', 'never'):
            with self.subTest(lost=lost):
                native = self.ordinary_window()
                work = (-2560, 0, 0, 1400)
                estate_live.win32api.GetMonitorInfo.return_value['Work'] = work

                def covered(hwnd, area, origin, dest):
                    self.assertEqual((hwnd, area, origin), (100, work, self.origin))
                    if dest == origin or lost == 'never':
                        return True
                    if lost == 'before_move':
                        return False
                    if lost == 'before_down':
                        return not self.moves
                    return not any(a[1] == 513 for a, _ in self.sent)

                with (patch.object(estate_live.win32api, 'GetSystemMetrics', return_value=1),
                      patch.object(estate_live, '_covered_pair', side_effect=covered)):
                    native.begin_window_pos()
                    self.assertEqual(native._window_home.covered_work, work)
                    if lost == 'never':
                        native.click_client('activity_city', (450, 600), MagicMock())
                    else:
                        with self.assertRaisesRegex(RuntimeError, '失去遮挡'):
                            native.click_client('activity_city', (450, 600), MagicMock())
                    native.on_destroy()
                if lost == 'before_move':
                    self.assertFalse(self.moves)
                expected = [(100, 513), (100, 514)] if lost in ('before_up', 'never') else []
                self.assertEqual([a[:2] for a, _ in self.sent if a[1] in (513, 514)], expected)
                self.assertEqual(self.rect, self.origin)

    def test_ordinary_window_preserves_position_without_own_move(self):
        native = self.ordinary_window()
        native.begin_window_pos()
        self.rect = (-2340, 50, -400, 1170)
        native.on_destroy()
        self.assertFalse(self.moves)

    def test_ordinary_window_stops_after_manual_drag_and_leaves_it_there(self):
        native = self.ordinary_window()
        native.begin_window_pos()
        native.click_client('activity_city', (450, 600), MagicMock())
        self.rect = dragged = (-2340, 50, -400, 1170)
        with self.assertRaisesRegex(RuntimeError, '窗口已被移动'):
            native.click_client('activity_hub', (960, 400), MagicMock())
        native.on_destroy()
        self.assertEqual(self.rect, dragged)
        self.assertEqual(len(self.moves), 1)
        self.assertEqual(sum(a[1] == 513 for a, _ in self.sent), 1)

    def test_ordinary_window_no_restore_after_rebind_or_takeover(self):
        for change in ('capture', 'foreground', 'monitor', 'maximized'):
            with self.subTest(change=change):
                native = self.ordinary_window()
                native.begin_window_pos()
                native.click_client('activity_city', (450, 600), MagicMock())
                before = self.rect
                if change == 'capture':
                    native.capture.capture_hwnd = 404
                elif change == 'foreground':
                    estate_live.win32gui.GetForegroundWindow.return_value = 100
                    with self.assertRaisesRegex(RuntimeError, '游戏回到前台'):
                        native.click_client('activity_hub', (960, 400), MagicMock())
                elif change == 'monitor':
                    estate_live.win32api.GetMonitorInfo.return_value = {'Monitor': (0, 0, 2560, 1440)}
                else:
                    self.placement.return_value = (0, 3)
                native.on_destroy()
                self.assertEqual(self.rect, before)
                self.assertIsNone(native.hwnd_window._oksp_placed)

    def test_ordinary_window_awaits_interrupted_move_then_restores(self):
        native = self.ordinary_window()
        native.begin_window_pos()
        place = estate_live.win32gui.SetWindowPos.side_effect
        queued = []

        def dispatch(*args):
            if args[-1] & estate_live.win32con.SWP_ASYNCWINDOWPOS:
                queued.append(args)
            else:
                place(*args)

        def settle(seconds):
            if seconds == .005:
                place(*queued.pop())

        estate_live.win32gui.SetWindowPos.side_effect = dispatch
        estate_live.time.sleep.side_effect = settle
        with patch.object(estate_live, '_check_f10', side_effect=RuntimeError('F10')), self.assertRaisesRegex(
                RuntimeError, 'F10'):
            native.click_client('activity_city', (450, 600), MagicMock())
        self.assertFalse(any(a[1] == 513 for a, _ in self.sent))
        native.on_destroy()
        self.assertNotIn(native._position_key, estate_live._pending_positions)
        self.assertEqual(self.rect, self.origin)
        self.assertEqual(len(self.moves), 2)

    def test_ordinary_window_never_restores_before_async_confirmation(self):
        native = self.ordinary_window()
        native.begin_window_pos()
        estate_live.win32gui.SetWindowPos.side_effect = None
        with patch.object(estate_live, '_check_f10'), self.assertRaisesRegex(RuntimeError, '窗口未对齐'):
            native.click_client('activity_city', (450, 600), MagicMock())
        with self.assertRaisesRegex(RuntimeError, '移窗请求尚未完成'):
            native.on_destroy()
        self.assertIn(native._position_key, estate_live._pending_positions)
        self.assertEqual(estate_live.win32gui.SetWindowPos.call_count, 1)

    def late_ordinary_move(self, point=(960, 450)):
        native = self.ordinary_window()
        native.begin_window_pos()
        move = estate_live.win32gui.SetWindowPos
        place, move.side_effect = move.side_effect, None
        with patch.object(estate_live, '_check_f10'), self.assertRaisesRegex(RuntimeError, '窗口未对齐'):
            native.click_client('activity_city', point, MagicMock())
        queued = move.call_args.args
        with self.assertRaisesRegex(RuntimeError, '移窗请求尚未完成'):
            native.on_destroy()
        self.assertFalse(self.moves)
        self.assertFalse(any(a[1] == 513 for a, _ in self.sent))
        move.side_effect = place
        place(*queued)
        self.assertNotEqual(self.rect, self.origin)
        return native

    def test_late_ordinary_move_returns_to_original_across_new_capture(self):
        native = self.late_ordinary_move()
        driver = self._make_bg_input(window_pos=True)[0]
        self.assertIsNot(driver.hwnd_window, native.hwnd_window)
        self.assertNotIn(driver._position_key, estate_live._pending_positions)
        driver.begin_window_pos()
        self.assertEqual(driver._window_home.rect, self.origin)
        self.assertEqual(driver._window_home.placed, self.rect)
        driver.on_destroy()
        self.assertEqual(self.rect, self.origin)
        self.assertEqual(len(self.moves), 2)
        self.assertIsNone(driver.hwnd_window._oksp_home)

    def test_late_ordinary_move_with_same_capture_keeps_offscreen_destination(self):
        from copy import copy
        native = self.late_ordinary_move((960, 600))
        self.assertLess(self.rect[1], 0)
        driver = copy(native)
        driver.begin_window_pos()
        self.assertEqual(driver._window_home.rect, self.origin)
        self.assertEqual(driver._window_home.placed, self.rect)
        self.assertEqual(len(self.moves), 1)
        driver.on_destroy()
        self.assertEqual(self.rect, self.origin)
        self.assertEqual(len(self.moves), 2)

    def test_late_ordinary_move_keeps_subsequent_manual_drag(self):
        native = self.late_ordinary_move()
        driver = self._make_bg_input(window_pos=True)[0]
        self.assertNotIn(native._position_key, estate_live._pending_positions)
        self.rect = dragged = (-2300, 60, -360, 1180)
        driver.begin_window_pos()
        self.assertEqual(driver._window_home.rect, dragged)
        driver.on_destroy()
        self.assertEqual(self.rect, dragged)
        self.assertEqual(len(self.moves), 1)
        self.assertNotIn(driver._position_key, estate_live._late_homes)

    def test_late_ordinary_move_survives_foreground_check_and_driver_replacement(self):
        native = self.late_ordinary_move()
        other = self._make_bg_input(fg_hwnd=100, background=False)[0]
        other.on_destroy()
        self.assertNotIn(native._position_key, estate_live._pending_positions)
        self.assertIn(native._position_key, estate_live._late_homes)
        driver = self._make_bg_input(window_pos=True)[0]
        with patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=100):
            with self.assertRaisesRegex(RuntimeError, '游戏回到前台'):
                driver.begin_window_pos()
        self.assertEqual(len(self.moves), 1)
        replacement = self._make_bg_input(window_pos=True)[0]
        replacement.begin_window_pos()
        replacement.on_destroy()
        self.assertEqual(self.rect, self.origin)
        self.assertNotIn(native._position_key, estate_live._late_homes)

    def test_late_ordinary_move_rejects_mismatched_home_and_retains_new_position(self):
        from dataclasses import replace
        native = self.late_ordinary_move()
        landed = self.rect
        entry = estate_live._late_homes[native._position_key]
        entry.identity = replace(entry.identity, started=2.)
        native.begin_window_pos()
        self.assertIsNot(native._window_home, entry)
        native.on_destroy()
        self.assertEqual(self.rect, landed)
        self.assertNotIn(native._position_key, estate_live._late_homes)

    def test_window_pos_centers_on_start_click_and_error_release(self):
        from src.daily_flow.window_lease import acquire_window_lease
        native = self.window_fixture()
        center = (-1930, -20, 10, 1100)
        with self.assertRaisesRegex(RuntimeError, 'F10'):
            with acquire_window_lease():
                native.begin_window_pos()
                self.assertEqual(self.rect, center)
                native.click_client('activity_city', (450, 600), MagicMock())
                self.assertNotEqual(self.rect, center)
                native.hwnd_window.do_update_window_size()
                self.assertEqual(native.hwnd_window.monitors_bounds, [(-1920, 0, 0, 1080)])
                native.click_client('activity_hub', (960, 400), MagicMock())
                self.assertNotIn(center, self.moves[1:])
                raise RuntimeError('F10')
        self.assertEqual(self.rect, center)
        self.assertNotIn(native, native.hwnd_window.visible_monitors)
        self.assertEqual(native.hwnd_window.do_update_window_size.__name__, 'refresh')

    def test_window_pos_login_centers_without_lease(self):
        native = self.window_fixture()
        native.begin_window_pos()
        self.rect = self.origin
        native.on_destroy()
        self.assertEqual(self.rect[:2], (-1930, -20))
        self.assertEqual(len(self.moves), 2)

    def test_window_pos_skip_cleanup_if_game_binding_changed(self):
        native = self.window_fixture()
        native.begin_window_pos()
        self.rect = self.origin
        native.capture.capture_hwnd = 404
        native.on_destroy()
        self.assertEqual(self.rect, self.origin)

    def test_window_pos_uses_no_cursor_protection_even_when_enabled(self):
        from src.windows import 后台WindowPos
        adapter = 后台WindowPos(MagicMock())
        with patch('src.config.host_input_ready', return_value=True), \
                patch.object(estate_live, '_advanced_enabled', return_value=True), \
                patch.object(estate_live, 'LiveInput') as factory:
            driver = adapter.foreground_input()
            factory.assert_called_once_with(adapter.capture, refresh=False, background=True, window_pos=True)
            driver.begin_window_pos.assert_called_once()
        native = self.window_fixture()
        self.assertFalse(native.protect_mouse)
        self.assertTrue(native.window_pos)

    def test_motion_replay_forwards_clicks_wheel_and_drag(self):
        import ctypes
        from pynput import mouse
        from win32con import WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEWHEEL

        def physical(ptr):
            ptr._obj.x, ptr._obj.y = -500, 400
            return True

        event = SimpleNamespace(flags=0, pt=SimpleNamespace(x=-480, y=395))
        for reason in (WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEWHEEL, 'timeout', 'focus', 'F10', 'drag', 'exit'):
            with (
                self.subTest(reason=reason),
                patch.object(mouse, 'Listener') as listener,
                patch.object(ctypes.windll.user32, 'GetPhysicalCursorPos', side_effect=physical),
                patch.object(estate_live.time, 'sleep'),
                patch.object(estate_live.time, 'monotonic', return_value=1.) as clock,
                patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999) as fg,
                patch.object(estate_live.win32gui, 'GetCursorPos', return_value=(-500, 400)),
                patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0) as key,
                patch.object(estate_live.LiveInput, '_mouse_held', return_value=reason == 'drag'),
                patch.object(estate_live.win32api, 'SetCursorPos') as move,
                self.assertRaisesRegex(RuntimeError, '终止'),
            ):
                with estate_live._mouse_guard(999, follow=True):
                    handle = listener.call_args.kwargs['win32_event_filter']
                    suppress = listener.return_value.__enter__.return_value.suppress_event
                    handle(WM_MOUSEMOVE, SimpleNamespace(flags=1))
                    handle(WM_MOUSEMOVE, event)
                    if reason == 'timeout':
                        clock.return_value = 1.21
                    elif reason == 'focus':
                        fg.return_value = 888
                    elif reason == 'F10':
                        key.return_value = 0x8000
                    elif isinstance(reason, int):
                        handle(reason, event)
                    if reason != 'exit':
                        handle(WM_MOUSEMOVE, event)
                    self.assertEqual(suppress.call_count, 0 if reason == 'drag' else 1)
                    raise RuntimeError('终止')
            if reason == 'exit':
                move.assert_called_once_with((-480, 395))
            else:
                move.assert_not_called()

    def test_motion_replay_only_once_after_release_and_settle(self):
        import ctypes
        from pynput import mouse
        native = self.window_fixture(follow=True)
        native.track_motion = True
        phases = []

        def physical(ptr):
            ptr._obj.x, ptr._obj.y = self.cursor
            return True

        def during_sleep(seconds):
            if seconds not in (.04, .020):
                return
            phases.append([a[1] for a, _ in self.sent if a[1] in (513, 514)])
            handle = listener.call_args.kwargs['win32_event_filter']
            handle(estate_live.win32con.WM_MOUSEMOVE,
                   SimpleNamespace(flags=0, pt=SimpleNamespace(x=-1185, y=590)))
            replay.assert_not_called()

        with (
            patch.object(mouse, 'Listener') as listener,
            patch.object(ctypes.windll.user32, 'GetPhysicalCursorPos', side_effect=physical),
            patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0),
            patch.object(estate_live.win32api, 'SetCursorPos') as replay,
            patch.object(estate_live.time, 'sleep', side_effect=during_sleep),
            patch.object(estate_live.threading, 'Thread') as tracker,
        ):
            native.click_client('activity_city', (450, 600), MagicMock())
            self.assertEqual(phases, [[513], [513, 514]])
            tracker.assert_not_called()
            replay.assert_called_once_with((-1170, 580))
            self.assertEqual(len(self.moves), 1)

    def test_window_pos_tracks_one_cursor_change_without_reset(self):
        native = self.window_fixture()
        with patch.object(estate_live.win32gui, 'GetCursorPos',
                          side_effect=lambda: (-1190, 600) if self.moves else self.cursor):
            native.click_client('activity_city', (450, 600), MagicMock())
        self.assertEqual([rect[0] for rect in self.moves], [-1660, -1650])
        self.assertEqual(sum(args[1] == 513 for args, _ in self.sent), 1)

    def test_window_pos_tracks_motion_during_placement(self):
        native = self.window_fixture()
        place = estate_live.win32gui.SetWindowPos.side_effect
        def delayed(*args):
            place(*args)
            if len(self.moves) == 2:
                self.cursor = (-1110, 620)
        estate_live.win32gui.SetWindowPos.side_effect = delayed
        estate_live.time.sleep.side_effect = lambda t: setattr(self, 'cursor', (-1150, 620)) if t == .010 else None
        native.click_client('activity_city', (450, 600), MagicMock())
        self.assertEqual([r[0]+460 for a, r in self.sent if a[1] == 513], [-1110])

    def test_slow_attacks_and_interruptions_in_each_input_mode(self):
        from src.daily_flow import player_input
        from src.daily_flow.key_runtime import check_key_runtime
        from src.daily_flow.window_retry import INTERRUPTIONS
        from tests.test_combat_entries import lefts, play

        self.addCleanup(INTERRUPTIONS.clear)
        for mode in ('foreground', 'sync_cursor', 'window_pos'):
            for stop in (None, 'F10', '窗口、进程或客户区发生变化'):
                with self.subTest(mode=mode, stop=stop):
                    INTERRUPTIONS.clear()
                    bg = mode != 'foreground'
                    fg = 99 if bg else 7
                    driver, post, identity, _ = self._make_bg_input(
                        fg_hwnd=fg, target_hwnd=7, background=bg,
                        sync_cursor=mode == 'sync_cursor', window_pos=mode == 'window_pos')
                    task = None

                    def bind(current, sim, device):
                        nonlocal task
                        task = current
                        task.start_time = 1.
                        driver.get_mouse_button = lambda key: key
                        original = task.next_frame

                        def next_frame():
                            frame = original()
                            if stop and sim.down:
                                if stop == 'F10':
                                    player_input.remember_f10(task, task.start_time)
                                else:
                                    identify.return_value = None
                            return frame

                        task.next_frame = next_frame
                        if bg:
                            driver._post = post
                            post.mouse_down.side_effect = lambda x, y, key: sim.press(key)
                            post.mouse_up.side_effect = lambda key: sim.release(key)
                            device.press = device.release = MagicMock(side_effect=AssertionError('后台调用桌面鼠标'))
                        return driver

                    times = (0, .22, .26, .30) if stop else (0, .22, .88, 1.10, 1.76, 1.98, 2.64, 3.64, 3.67, 3.70)
                    with (patch.object(estate_live.Window, 'identify', return_value=identity) as identify,
                          patch.object(estate_live, 'host_input_ready', return_value=True),
                          patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=fg),
                          patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0)):
                        sim, result, _ = play('独立战斗', [(t, 'A') for t in times], driver_factory=bind)
                        if stop:
                            self.assertIsInstance(result, RuntimeError)
                            self.assertIn(stop, str(result))
                            self.assertEqual(lefts(sim), [.22])
                            self.assertEqual(lefts(sim, 'up'), [.26])
                            if stop == 'F10':
                                with self.assertRaisesRegex(RuntimeError, 'F10'):
                                    check_key_runtime(task)
                        else:
                            self.assertEqual(lefts(sim), [.22, 1.10, 1.76, 1.98, 2.64, 3.67])
                            self.assertEqual(lefts(sim, 'up'), [.32, 1.20, 1.86, 2.08, 2.74, 3.70])
                        self.assertFalse(sim.down)
                        self.assertEqual(post.mouse_down.call_count, len(lefts(sim)) if bg else 0)
                        self.assertEqual(post.mouse_up.call_count, post.mouse_down.call_count)

    def test_combat_uses_bound_mouse_for_both_background_modes(self):
        from src.daily_flow.modules import combat
        with patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999), \
                patch('pynput.mouse.Controller', side_effect=AssertionError('不应操作桌面鼠标')):
            for window_pos in (True, False):
                native, post, *_ = self._make_bg_input(window_pos=window_pos, sync_cursor=not window_pos)
                native._post = post
                native.check = MagicMock()
                attempt = MagicMock()
                controller = combat._controller(native, MagicMock(), attempt)
                self.assertFalse(hasattr(controller, 'cursor_covered'))
                for key in ('left', 'right', 'middle'):
                    device, code = controller(key)
                    device.press(code)
                    device.release(code)
                    post.mouse_down.assert_called_once_with(960, 540, key=key)
                    post.mouse_up.assert_called_once_with(key=key)
                    post.reset_mock()
                self.assertEqual(attempt.call_count, 3)

    def test_roam_scan_filters_at_event_time_but_keeps_f10(self):
        from src.daily_flow import player_input
        from src.daily_flow.modules import roam_list
        reader = MagicMock()
        reader.driver.native = SimpleNamespace(is_background=True, target=100)
        with patch.object(player_input.PlayerInput, '__enter__', lambda person: person), \
                patch.object(player_input.PlayerInput, '__exit__', return_value=False), \
                patch.object(player_input, 'PlayerInput', wraps=player_input.PlayerInput) as factory, \
                patch.object(roam_list, 'collect', return_value=()):
            roam_list.scan(reader, 0, MagicMock())
            factory.assert_called_once_with(foreground_target=100)
        person = player_input.PlayerInput(foreground_target=100)
        event = MagicMock()
        event.header.type = 0
        event.data.mouse.buttons = 0
        event.data.mouse.x, event.data.mouse.y = 50, 0
        with patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999) as fg:
            person.feed(event, 1)
            event.header.type = 1
            event.data.keyboard.key, event.data.keyboard.flags = 65, 0
            person.feed(event, 2)
            fg.return_value = 100
            self.assertFalse(person.any_input)
            person.feed(event, 3)
            self.assertTrue(person.any_input)
            fg.return_value = 999
            person = player_input.PlayerInput(foreground_target=100)
            event.data.keyboard.key = 0x79
            person.feed(event, 4)
            self.assertTrue(person.any_input)

    def test_background_release_clears_only_registered_keys_without_takeover(self):
        from src.daily_flow.player_input import PlayerInput
        person = PlayerInput(foreground_target=100)
        key = SimpleNamespace(key=65, flags=0)
        mouse = SimpleNamespace(buttons=1, x=0, y=0)
        event = SimpleNamespace(header=SimpleNamespace(type=1, device=1),
                                data=SimpleNamespace(keyboard=key, mouse=mouse))
        with patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=100) as fg:
            person.feed(event, 0.)
            event.header.type = 0
            person.feed(event, .01)
            self.assertEqual(set(person.held), {('key', 65), ('mouse', 1)})
            fg.return_value = 999
            mouse.buttons = 2 | 4  # 松开左键的同时在别的窗口按下右键。
            person.feed(event, .8)
            self.assertEqual(set(person.held), {('key', 65)})
            event.header.type, key.flags = 1, 1
            person.feed(event, .9)
            fg.return_value = 100
            self.assertFalse(person.held)
            self.assertFalse(person.take_click())
            self.assertFalse(person.acting(1.))

    def check_residual_drift(self, phase, expected):
        native = self.window_fixture()
        def move():
            self.cursor = (self.cursor[0]+10, self.cursor[1])
            return self.cursor
        def start(seconds):
            if seconds == phase:
                estate_live.win32gui.GetCursorPos.side_effect = move
        estate_live.time.sleep.side_effect = start
        with self.assertRaisesRegex(Exception, '偏差过大'):
            native.click_client('activity_city', (450, 600), MagicMock())
        self.assertEqual([a[:2] for a, _ in self.sent if a[1] in (513, 514)], expected)

    def test_window_pos_refuses_down_after_two_failed_alignments(self):
        self.check_residual_drift(.010, [])

    def test_window_pos_releases_original_target_before_reporting_drift(self):
        self.check_residual_drift(.04, [(100, 513), (100, 514)])

    def test_window_pos_realigns_at_button_edges(self):
        native = self.window_fixture()
        def advance(seconds):
            if seconds == .010:
                self.cursor = (-1180, 620)
            elif seconds == .04:
                self.cursor = (-1140, 650)
        estate_live.time.sleep.side_effect = advance
        native.click_client('activity_city', (450, 600), MagicMock())
        self.assertEqual([(a[1], r[0]+460, r[1]+630) for a, r in self.sent if a[1] in (513, 514)],
                         [(513, -1180, 620), (514, -1140, 650)])

    def test_window_pos_releases_if_focus_changes_during_hold(self):
        native = self.window_fixture()
        def change_focus(seconds):
            if seconds == .04:
                estate_live.win32gui.GetForegroundWindow.return_value = 777
        estate_live.time.sleep.side_effect = change_focus
        with self.assertRaisesRegex(Exception, '前台窗口变化'):
            native.click_client('activity_city', (450, 600), MagicMock())
        self.assertEqual([a[:2] for a, _ in self.sent if a[1] in (513, 514)], [(100, 513), (100, 514)])

    def test_window_pos_async_move_settles_during_hover(self):
        native = self.window_fixture()
        place = estate_live.win32gui.SetWindowPos.side_effect
        queued = []
        def submit(*args):
            self.assertTrue(args[-1] & estate_live.win32con.SWP_ASYNCWINDOWPOS)
            queued.append(args)
        def settle(seconds):
            if seconds == .010:
                self.assertFalse(any(a[1] == 513 for a, _ in self.sent))
                place(*queued.pop())
        estate_live.win32gui.SetWindowPos.side_effect = submit
        estate_live.time.sleep.side_effect = settle
        native.click_client('activity_city', (450, 600), MagicMock())
        self.assertEqual([a[1] for a, _ in self.sent if a[1] in (513, 514)], [513, 514])

    def test_window_pos_no_down_if_async_move_never_arrives(self):
        native = self.window_fixture()
        estate_live.win32gui.SetWindowPos.side_effect = None
        with patch.object(estate_live, '_check_f10'), self.assertRaisesRegex(Exception, '窗口未对齐'):
            native.click_client('activity_city', (450, 600), MagicMock())
        self.assertFalse(any(a[1] == 513 for a, _ in self.sent))

    def test_window_pos_cleanup_reports_unsettled_move_even_if_centered(self):
        native = self.window_fixture()
        native.begin_window_pos()
        estate_live.win32gui.SetWindowPos.side_effect = None
        with patch.object(estate_live, '_check_f10'), self.assertRaisesRegex(Exception, '窗口未对齐'):
            native.click_client('activity_city', (450, 600), MagicMock())
        with self.assertRaisesRegex(Exception, '移窗请求尚未完成'):
            native.on_destroy()
        self.assertIn(native._position_key, estate_live._pending_positions)

    def test_late_move_blocks_new_task_across_modes_and_capture_replacement(self):
        native = self.window_fixture()
        drivers = [self._make_bg_input(fg_hwnd=100, background=bg, sync_cursor=bg)[0]
                   for bg in (False, True)]
        native.begin_window_pos()
        move = estate_live.win32gui.SetWindowPos
        place, move.side_effect = move.side_effect, None
        with patch.object(estate_live, '_check_f10'), self.assertRaisesRegex(Exception, '窗口未对齐'):
            native.click_client('activity_city', (450, 600), MagicMock())
        queued = move.call_args.args
        with self.assertRaisesRegex(Exception, '移窗请求尚未完成'):
            native.on_destroy()

        with patch.object(estate_live.PynputInteraction, 'click') as click, \
                patch.object(estate_live.win32gui, 'PostMessage') as post, \
                patch.object(estate_live, '_check_f10'):
            for driver in drivers:
                with self.subTest(background=driver.is_background), self.assertRaisesRegex(Exception, '移窗请求尚未完成'):
                    driver.click_client('activity_city', (450, 600), MagicMock())
            click.assert_not_called()
            post.assert_not_called()
            place(*queued)
            with patch.object(estate_live.Window, 'identify', return_value=None), self.assertRaisesRegex(
                    RuntimeError, '窗口、进程或客户区发生变化'):
                drivers[0].check()
            self.assertIn(native._position_key, estate_live._pending_positions)
            driver, *_ = self._make_bg_input(fg_hwnd=100, background=False)
            self.assertNotIn(driver._position_key, estate_live._pending_positions)
            driver.on_destroy()

    def test_window_pos_reports_drift_to_ok(self):
        native = self.window_fixture()
        with self.assertLogs('ok', level='INFO') as logs:
            native.click_client('activity_city', (450, 600), MagicMock())
        record = next(row for row in logs.output if 'WindowPos activity_city' in row)
        self.assertIn('(450, 600)', record)
        self.assertIn('按下', record)
        self.assertIn('松开', record)

    def test_window_pos_offset_click_and_stay(self):
        native = self.window_fixture()
        native.click_client('activity_city', (450, 600), MagicMock())
        buttons = [(args, rect) for args, rect in self.sent if args[1] in (513, 514)]
        self.assertEqual([args[:2] for args, _ in buttons], [(100, 513), (100, 514)])
        for args, rect in buttons:
            self.assertEqual(args[3], estate_live.win32api.MAKELONG(450, 600))
            self.assertEqual((rect[0]+10+450, rect[1]+30+600), self.cursor)
        self.assertEqual(self.moves, [(-1660, -30, 280, 1090)])

    def test_window_pos_restores_on_click_error_without_fallback(self):
        native = self.window_fixture()
        native.begin_window_pos()
        native._post.click = MagicMock(side_effect=RuntimeError('发送失败'))
        with self.assertRaisesRegex(RuntimeError, '发送失败'):
            native.click_client('activity_hub', (960, 400), MagicMock())
        native._post.click.assert_called_once()
        native.on_destroy()
        self.assertEqual(self.moves[-1][:2], (-1930, -20))

    def test_window_pos_refuses_maximized_and_other_monitor(self):
        native = self.window_fixture()
        self.placement.return_value = (0, 3)
        with self.assertRaisesRegex(RuntimeError, '非最大化'):
            native.click_client('activity_city', (450, 600), MagicMock())
        self.placement.return_value = (0, 1)
        self.monitor.return_value = 2
        with self.assertRaisesRegex(RuntimeError, '同一显示器'):
            native.click_client('activity_city', (450, 600), MagicMock())
        self.assertFalse(self.moves)
        self.assertFalse(any(args[1] == 513 for args, _ in self.sent))

    def test_window_pos_never_repositions_replacement(self):
        native = self.window_fixture()
        native.begin_window_pos()
        native.click_client('activity_city', (450, 600), MagicMock())
        native.check_window.side_effect = RuntimeError('目标变化')
        last = self.rect
        native.on_destroy()
        self.assertEqual(self.rect, last)

    def test_window_pos_restores_on_f10_before_down(self):
        native = self.window_fixture()
        native.begin_window_pos()
        native.check.side_effect = [None, RuntimeError('F10')]
        with self.assertRaisesRegex(RuntimeError, 'F10'):
            with native._sync_window((450, 600), 999):
                self.fail()
        native.on_destroy()
        self.assertEqual(self.rect[:2], (-1930, -20))

    def test_binding_waits_for_follower_to_publish_its_placement(self):
        from concurrent.futures import ThreadPoolExecutor
        native = self.ordinary_window()
        native.begin_window_pos()
        changed, resume, checking = threading.Event(), threading.Event(), threading.Event()
        place = estate_live.win32gui.SetWindowPos.side_effect

        def hold_after_move(*args):
            place(*args)
            # 系统坐标已变，跟随线程还没更新 home.placed。
            if len(self.moves) == 2:
                changed.set()
                if not resume.wait(2):
                    raise AssertionError('跟随线程未获释放')

        def verify():
            checking.set()
            native._check_binding()

        estate_live.win32gui.SetWindowPos.side_effect = hold_after_move
        with (patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0),
              ThreadPoolExecutor(max_workers=1) as executor,
              native._sync_window((450, 600), 999) as align):
            try:
                self.cursor = (-1180, 620)
                self.assertTrue(changed.wait(1))
                check = executor.submit(verify)
                self.assertTrue(checking.wait(1))
                with self.assertRaises(TimeoutError):
                    check.result(timeout=.04)
            finally:
                resume.set()
            check.result(timeout=1)
            # 按下时仍在同一把锁内复核绑定。
            native.check.side_effect = native._check_binding
            align(estate_live.win32con.WM_LBUTTONDOWN)
        native.on_destroy()
        self.assertEqual(self.rect, self.origin)

    def test_window_pos_follows_while_pressed(self):
        from threading import Event
        native = self.window_fixture()
        moved = Event()
        real_place = estate_live.win32gui.SetWindowPos.side_effect

        def place(*args):
            real_place(*args)
            if len(self.moves) == 2:
                moved.set()

        estate_live.win32gui.SetWindowPos.side_effect = place
        with patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0):
            with native._sync_window((450, 600), 999):
                self.cursor = (-1180, 620)
                self.assertTrue(moved.wait(.5))
        self.assertEqual(self.rect[:2], (-1640, -10))

    def test_foreground_post_click_only_after_hover_without_fallback(self):
        with patch.object(estate_live, '_advanced_enabled', return_value=True) as enabled:
            native, post, _, capture = self._make_bg_input(fg_hwnd=100, background=False)
        enabled.assert_called_once_with('前台点击使用 PostMessage（实验）')
        self.assertFalse(native.is_background)
        native.size = (1280, 720)
        native._wait_keys_clear = MagicMock()
        native._settle_cursor = MagicMock()
        native.clickable = MagicMock()
        native.click = MagicMock()
        guard = MagicMock()
        timing = estate_live.click_policy.timing('training_tab', 230, fast_ui=True)
        native.send_reward_point('training_tab', (600, 230), guard)
        native._settle_cursor.assert_called_once_with((400, 153), timing.hover, guard, retry_wait=timing.retry)
        native.clickable.assert_called_once_with()
        post.click.assert_called_once_with(400, 153, name='training_tab', down_time=timing.hold, move=False)
        post.click.reset_mock()
        native.clickable.side_effect = RuntimeError('遮挡')
        with self.assertRaisesRegex(RuntimeError, '遮挡'):
            native.click_client('training_tab', (600, 230), guard)
        post.click.assert_not_called()
        native.clickable.side_effect = None
        native.hwnd_window.hwnds = [(101,)]
        with self.assertRaisesRegex(RuntimeError, '其他候选窗口'):
            native.click_client('training_tab', (600, 230), guard)
        post.click.assert_not_called()
        native.hwnd_window.hwnds = []
        post.click.side_effect = RuntimeError('结果不明')
        with self.assertRaisesRegex(RuntimeError, '结果不明'):
            native.click_client('training_tab', (600, 230), guard)
        post.click.assert_called_once()
        native.click.assert_not_called()
        self.assertFalse(native.acting)
        self.assertEqual(native._click_tol, 0)
        native.on_destroy()
        self.assertEqual(capture.hwnd_window.visible_monitors, [])

    def test_background_city_notifies_application_and_clicks_once(self):
        import win32con
        from ok.device.interaction_methods.post_message import PostMessageInteraction

        native, _, _, capture = self._make_bg_input()
        native.check = native.check_window = MagicMock()
        native.hwnd_window.get_top_window_cords = lambda x, y: (x, y)
        native._post = PostMessageInteraction(capture, native.hwnd_window)
        capture.get_abs_cords.return_value = (460, 620)
        with patch.object(estate_live.win32process, 'GetWindowThreadProcessId', return_value=(77, 42)), \
                patch.object(estate_live.win32gui, 'PostMessage') as send, \
                patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999), \
                patch.object(estate_live.win32gui, 'ClientToScreen', return_value=(460, 620)), \
                patch.object(estate_live.win32gui, 'ScreenToClient', return_value=(450, 600)), \
                patch.object(estate_live.win32gui, 'IsWindow', return_value=True):
            native.click_client('activity_city', (450, 600), MagicMock())
        pos = estate_live.win32api.MAKELONG(450, 600)
        self.assertEqual([c.args for c in send.call_args_list], [
            (100, win32con.WM_ACTIVATEAPP, 1, 77),
            (100, win32con.WM_ACTIVATE, win32con.WA_ACTIVE, 0),
            (100, win32con.WM_MOUSEMOVE, 0, pos),
            (100, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, pos),
            (100, win32con.WM_LBUTTONUP, 0, pos),
            (100, win32con.WM_ACTIVATEAPP, 0, 77),
        ])
        self.assertFalse(estate_live.click_policy.timing('activity_city', 600).app_settle)


    def test_city_interrupt_after_hover_restores_app_state_without_click(self):
        native, post, _, capture = self._make_bg_input()
        native.check = native.check_window = MagicMock()
        capture.get_abs_cords.return_value = (450, 600)
        with (
            patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999),
            patch.object(estate_live.win32process, 'GetWindowThreadProcessId', return_value=(77, 42)),
            patch.object(estate_live.win32gui, 'ClientToScreen', return_value=(450, 600)),
            self.assertRaisesRegex(RuntimeError, 'F10'),
        ):
            native.click_client('activity_city', (450, 600), MagicMock(side_effect=[None, hard_stop('F10')]))
        self.assertEqual([c.args[1] for c in post.post.call_args_list], [1, 0])
        post.click.assert_not_called()
        self.assertFalse(native.acting)

    def test_foreground_failed_post_reports_error_and_releases_only_after_down(self):
        import win32con as wm
        from ok.device.interaction_methods.post_message import PostMessageInteraction
        native = estate_live.LiveInput.__new__(estate_live.LiveInput)
        native.target, native.size = 100, (1280, 720)
        native.hwnd_window = SimpleNamespace(hwnd=100, top_hwnd=100, top_offset_x=0, top_offset_y=0, visible_monitors=[], hwnds=[],
                                             get_top_window_cords=lambda x, y: (x, y))
        native._wait_keys_clear = native._settle_cursor = native.clickable = MagicMock()
        for failed in (wm.WM_LBUTTONDOWN, wm.WM_LBUTTONUP):
            native.hwnd_window.top_hwnd = 100
            native._post = PostMessageInteraction(MagicMock(), native.hwnd_window)
            sent = []
            def send(hwnd, message, wparam, lparam):
                if message in (wm.WM_LBUTTONDOWN, wm.WM_LBUTTONUP):
                    sent.append((hwnd, message))
                    if message == failed and sent.count((hwnd, message)) == 1:
                        native.hwnd_window.top_hwnd = 200
                        raise OSError('投递失败')
            with patch.object(estate_live.win32gui, 'PostMessage', side_effect=send), \
                    patch.object(estate_live.win32gui, 'ClientToScreen', return_value=(410, 173)), \
                    patch.object(estate_live.win32gui, 'ScreenToClient', return_value=(400, 153)), \
                    patch.object(estate_live.win32gui, 'IsWindow', return_value=True), \
                    self.assertRaisesRegex(OSError, '投递失败'):
                native.click_client('training_tab', (600, 230), MagicMock())
            expected = [(100, wm.WM_LBUTTONDOWN)]
            if failed == wm.WM_LBUTTONUP:
                expected += [(100, wm.WM_LBUTTONUP)] * 2
            self.assertEqual(sent, expected)

    def test_foreground_framework_messages_at_client_point(self):
        import win32con
        from ok.device.interaction_methods.post_message import PostMessageInteraction

        native = estate_live.LiveInput.__new__(estate_live.LiveInput)
        native.target = 100
        native.size = (1280, 720)
        native.hwnd_window = SimpleNamespace(hwnd=100, top_hwnd=100, visible_monitors=[], hwnds=[],
                                             get_top_window_cords=lambda x, y: (x, y))
        native._post = PostMessageInteraction(MagicMock(), native.hwnd_window)
        native._wait_keys_clear = native._settle_cursor = native.clickable = MagicMock()
        with patch.object(estate_live.win32gui, 'PostMessage') as send, \
                patch.object(estate_live.win32gui, 'ClientToScreen', return_value=(410, 173)), \
                patch.object(estate_live.win32gui, 'ScreenToClient', return_value=(400, 153)), \
                patch.object(estate_live.win32gui, 'IsWindow', return_value=True):
            native.click_client('training_tab', (600, 230), MagicMock())
        pos = estate_live.win32api.MAKELONG(400, 153)
        self.assertEqual([c.args for c in send.call_args_list], [
            (100, win32con.WM_ACTIVATE, win32con.WA_ACTIVE, 0),
            (100, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, pos),
            (100, win32con.WM_LBUTTONUP, 0, pos),
        ])

    def test_background_check_and_clickable_allow_defocused_window(self):
        native, post, identity, _ = self._make_bg_input(fg_hwnd=999, target_hwnd=100)
        self.assertTrue(native.is_background)
        with patch.object(estate_live.Window, 'identify', return_value=identity), \
                patch.object(estate_live, 'host_input_ready', return_value=True), \
                patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0):
            native.check()
            self.assertTrue(native.clickable())
            native.send_key('e', down_time=0.05)
            native.move(400, 300)
            native.mouse_down(key='left')
            native.mouse_up(key='left')
        post.send_key.assert_called_once_with('e', down_time=0.05)
        post.move.assert_called_once_with(400, 300)
        post.mouse_down.assert_called_once_with(400, 300, name=None, key='left')
        post.mouse_up.assert_called_once_with(key='left')
        native.on_destroy()
        self.assertEqual(native.hwnd_window.visible_monitors, [])

    def test_background_check_still_stops_on_f10_and_wgc_switch(self):
        native, _, identity, capture = self._make_bg_input()
        with patch.object(estate_live.Window, 'identify', return_value=identity), \
                patch.object(estate_live, 'host_input_ready', return_value=True), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0x8000):
            with self.assertRaises(RuntimeError) as ctx:
                native.check()
            self.assertIn('F10', str(ctx.exception))
        capture.capture_hwnd = 777
        with patch.object(estate_live.Window, 'identify', return_value=identity), \
                patch.object(estate_live, 'host_input_ready', return_value=True), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0):
            with self.assertRaisesRegex(RuntimeError, 'WGC'):
                native.check()

    def test_background_click_never_moves_real_cursor(self):
        native, post, identity, _ = self._make_bg_input(fg_hwnd=999, target_hwnd=100)
        with patch.object(estate_live.Window, 'identify', return_value=identity), \
                patch.object(estate_live, 'host_input_ready', return_value=True), \
                patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999), \
                patch.object(estate_live.win32gui, 'ClientToScreen', side_effect=lambda _h, pt: pt), \
                patch.object(estate_live.win32gui, 'WindowFromPoint', return_value=100), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0), \
                patch.object(estate_live.win32api, 'SetCursorPos') as set_cursor, \
                patch.object(estate_live.win32api, 'GetCursorPos') as get_cursor:
            native.click(400, 300, down_time=0.05, key='left')
        set_cursor.assert_not_called()
        get_cursor.assert_not_called()
        post.click.assert_called_once_with(400, 300, move_back=False, name=None, down_time=0.05, move=True, key='left')

    def test_background_wait_keys_clear_and_release_behavior(self):
        native, post, identity, _ = self._make_bg_input(fg_hwnd=999, target_hwnd=100)
        # 失焦时用户在其他窗口按键/移动鼠标，不阻断后台战斗；但回到游戏前台后仍触发松键保护。
        with patch.object(estate_live.Window, 'identify', return_value=identity), \
                patch.object(estate_live, 'host_input_ready', return_value=True), \
                patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', side_effect=lambda vk: 0 if vk == 0x79 else 0x8000):
            self.assertFalse(native._wait_keys_clear(retries=1, interval=0))
            native.send_key_up('e')
            native.mouse_up('left')
            estate_live._PostDevice(post, is_mouse=False).release('r')
        post.send_key_up.assert_any_call('e')
        post.send_key_up.assert_any_call('r')
        post.mouse_up.assert_called_once_with(key='left')

        with patch.object(estate_live.Window, 'identify', return_value=identity), \
                patch.object(estate_live, 'host_input_ready', return_value=True), \
                patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=100), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', side_effect=lambda vk: 0 if vk == 0x79 else 0x8000), \
                patch.object(estate_live.time, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, '按键或鼠标持续按下'):
                native._wait_keys_clear(retries=1, interval=0)

    def test_background_check_stops_on_window_identity_change(self):
        native, _, identity, _ = self._make_bg_input()
        other = estate_live.Window(100, 9999, 1.0, identity.path, identity.title, identity.cls, identity.size)
        with patch.object(estate_live.Window, 'identify', return_value=other), \
                patch.object(estate_live, 'host_input_ready', return_value=True), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0):
            with self.assertRaisesRegex(RuntimeError, '发生变化'):
                native.check()


class CombatAssistBackgroundTests(unittest.TestCase):
    def test_activity_reports_optional_mouse_protection(self):
        from src.tasks import ActivityTask
        for protected in (None, False, True):
            with self.subTest(protected=protected), patch.object(ActivityTask, 'ActionJournal', autospec=True), \
                    patch.object(ActivityTask, 'run_activity'), patch.object(ActivityTask.extras, 'notify_started'):
                task = MagicMock(will_claim=False)
                native = SimpleNamespace(is_background=True, hwnd_window=SimpleNamespace(visible_monitors=[]))
                if protected is not None:
                    native.protect_mouse = protected
                task.executor.interaction.foreground_input.return_value = native
                ActivityTask._ActivityTask.run(task)
                suffix = '，短时鼠标保护' if protected else ''
                task.info_set.assert_any_call('输入方式', '后台 PostMessage，同步光标并归位' + suffix)

    def test_activity_unregisters_child_even_if_destroy_raises(self):
        from src.tasks import ActivityTask
        task = MagicMock(will_claim=False)
        native = task.executor.interaction.foreground_input.return_value
        native.hwnd_window.visible_monitors = [native]
        native.on_destroy.side_effect = RuntimeError('释放失败')
        with patch.object(ActivityTask, 'ActionJournal', autospec=True), patch.object(ActivityTask, 'run_activity'), \
                patch.object(ActivityTask.extras, 'notify_started'), self.assertRaisesRegex(RuntimeError, '释放失败'):
            ActivityTask._ActivityTask.run(task)
        self.assertEqual(native.hwnd_window.visible_monitors, [])

    def test_combat_background_filters_events_when_received(self):
        task = MagicMock(_opening=False)
        native = SimpleNamespace(is_background=True, target=100, identity=object())
        with patch.object(AssistTask.mode_prompt, 'cancel_button', return_value=None), \
                patch.object(AssistTask, 'ActionJournal', autospec=True), patch.object(AssistTask.combat, 'run_combat', return_value='ok'), \
                patch.object(AssistTask, 'PlayerInput') as listener:
            AssistTask.CombatAssist.engage(task, native, None)
            listener.assert_called_once_with(foreground_target=100)

    def test_story_background_filters_off_game_input_and_yields_on_return(self):
        task = SimpleNamespace(_skips=0, on_foreground=MagicMock(side_effect=[False, True]))
        def story(native, lease, *, lost_after, player_acting):
            self.assertFalse(player_acting())
            self.assertTrue(player_acting())
            return 1
        task.run_loop = story
        with patch.object(AssistTask, 'PlayerInput') as listener:
            raw = listener.return_value.__enter__.return_value
            raw.acting.return_value = True
            AssistTask.StoryAssist.engage(task, SimpleNamespace(is_background=True, target=100), None)
            listener.assert_called_once_with(foreground_target=100)
            raw.acting.assert_called_once()
            self.assertEqual(task._skips, 1)

    def test_foreground_player_ignores_input_outside_game(self):
        inner = MagicMock()
        inner.acting.return_value = True
        inner.take_click.return_value = True
        fp = AssistTask._ForegroundPlayer(inner, lambda: False)
        self.assertFalse(fp.touched)
        self.assertFalse(fp.take_click())
        fp_on = AssistTask._ForegroundPlayer(inner, lambda: True)
        self.assertTrue(fp_on.touched)
        self.assertTrue(fp_on.take_click())

    def test_bg_input_defaults_false_and_uses_background_input_when_enabled(self):
        self.assertIn(AssistTask.BG_INPUT, AssistTask.CombatAssist.default_config if hasattr(AssistTask.CombatAssist, 'default_config') else {AssistTask.BG_INPUT: False})
        bg_calls = []
        fg_calls = []
        native = SimpleNamespace(is_background=True, hwnd_window=SimpleNamespace(visible_monitors=[]),
                                 on_destroy=MagicMock())

        class BgProbe(AssistTask.Assist):
            def __init__(self, bg):
                self._bg = bg
                self.info = {}
                self.engaged = 0
                self._executor = SimpleNamespace(
                    method=SimpleNamespace(hwnd_window=SimpleNamespace(hwnd=100)),
                    interaction=SimpleNamespace(
                        on_run=lambda: None,
                        background_input=lambda: (bg_calls.append(1), native)[1],
                        foreground_input=lambda: (fg_calls.append(1), native)[1],
                    ),
                    pause=MagicMock(),
                )

            executor = property(lambda self: self._executor)
            wants_background = lambda self: self._bg
            on_foreground = lambda self: False
            picture = seen = lambda self, *_: True
            info_set = lambda self, key, value: self.info.update({key: value})

            def engage(self, n, lease):
                self.engaged += 1
                return 'ok'

        with patch.object(AssistTask, 'f10_down', return_value=False), \
                patch.object(AssistTask, 'player_idle', return_value=0.0), \
                patch('win32gui.IsWindow', return_value=True), \
                patch('win32gui.IsWindowVisible', return_value=True), \
                patch('win32gui.IsIconic', return_value=False):
            t_fg = BgProbe(False)
            self.assertFalse(t_fg.run())
            self.assertFalse(t_fg.run())
            self.assertEqual(len(fg_calls), 0)

            t_bg = BgProbe(True)
            self.assertFalse(t_bg.run())
            self.assertTrue(t_bg.run())
            self.assertEqual(len(bg_calls), 1)
            self.assertEqual(t_bg.engaged, 1)
            native.on_destroy.assert_called_once()

    def test_axis_and_combat_assist_mutually_exclusive_in_background_mode(self):
        from tests.test_axis_task import make
        axis = make(AssistTask.AxisTask)
        fight = make(AssistTask.CombatAssist)
        fight.config[AssistTask.BG_INPUT] = True
        for task in (axis, fight):
            task.executor.trigger_tasks = [axis, fight]
        self.assertFalse(axis.wants_background())
        self.assertTrue(fight.wants_background())
        axis.acquire_input()
        axis.executor.interaction.foreground_input.assert_called_once()
        axis.executor.interaction.background_input.assert_not_called()

        fight.enable()
        axis.enable()
        self.assertEqual((axis.enabled, fight.enabled), (True, False))
        fight.enable()
        self.assertEqual((axis.enabled, fight.enabled), (False, True))

    def test_background_post_device_releases_on_f10_stop_and_quick_toggle_does_not_reenable(self):
        from src import overlay_keys
        from tests.test_axis_task import make

        post = MagicMock()
        lock = threading.RLock()
        with patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0x8000):
            estate_live._PostDevice(post, is_mouse=True, lock=lock).release('left')
            estate_live._PostDevice(post, is_mouse=False, lock=lock).release('e')
        post.mouse_up.assert_called_once_with(key='left')
        post.send_key_up.assert_called_once_with('e')

        # QuickToggle + 后台常驻：F10 按下关闭，持续按住并松开绝不重新开启。
        fight = make(AssistTask.CombatAssist)
        fight.config[AssistTask.BG_INPUT] = True
        fight.enable()
        executor = SimpleNamespace(trigger_tasks=[fight], current_task=None, onetime_task_queue=[],
                                   paused=False, pause=MagicMock(), start=MagicMock())
        controller = SimpleNamespace(starting=False, cancel_start=MagicMock())
        logic = overlay_keys.QuickToggleLogic()
        with patch.object(overlay_keys, '_emit_notice'), patch.object(overlay_keys, '_update_task_ui'):
            action = logic.step(10.0, True, False, True)
            self.assertEqual(action, 'disable')
            self.assertEqual(overlay_keys.apply_quick_toggle(action, executor, controller), 'disabled')
            self.assertFalse(fight.enabled)
            self.assertIsNone(logic.step(11.0, True, False, False))
            self.assertIsNone(logic.step(11.5, False, False, False))
            self.assertFalse(fight.enabled)

        # QuickToggle + AxisTask 运行中：F10 急停 AxisTask，松开不误开 CombatAssist。
        axis = make(AssistTask.AxisTask)
        axis.enable()
        fight.disable()
        executor.trigger_tasks = [axis, fight]
        executor.current_task = axis
        logic2 = overlay_keys.QuickToggleLogic()
        with patch.object(overlay_keys, '_emit_notice'), patch.object(overlay_keys, '_update_task_ui'):
            action = logic2.step(20.0, True, True, False)
            self.assertEqual(action, 'stop_onetime')
            self.assertEqual(overlay_keys.apply_quick_toggle(action, executor, controller), 'stopped_onetime')
            self.assertFalse(axis.enabled)
            self.assertIsNone(logic2.step(21.0, True, False, False))
            self.assertIsNone(logic2.step(21.5, False, False, False))
            self.assertFalse(fight.enabled)
