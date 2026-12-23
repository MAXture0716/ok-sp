import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

try:
    import win32api  # noqa: F401
    from src.tasks import AssistTask as module
except ImportError as error:
    raise unittest.SkipTest(f'需要 Windows 和 OK 运行库：{error}')
from src.daily_flow import player_input
from src.daily_flow.window_retry import blocked


class Probe(module.Assist):
    def __init__(self, error=None):
        self.engaged, self.error, self.info = 0, error, {}
        monitors = []
        native = SimpleNamespace(hwnd_window=SimpleNamespace(visible_monitors=monitors))
        self._executor = SimpleNamespace(interaction=SimpleNamespace(on_run=lambda: None, foreground_input=lambda: native), pause=MagicMock())

    executor = property(lambda self: self._executor)
    on_foreground = picture = seen = lambda self, *_: True
    info_set = lambda self, key, value: self.info.update({key: value})

    def engage(self, native, lease):
        self.engaged += 1
        if self.error:
            raise self.error
        return '完'


class AssistTests(unittest.TestCase):
    def run_twice(self, task, idle=5, f10=(False, False, False)):
        with patch.object(module, 'player_idle', return_value=idle), patch.object(module, 'f10_down', side_effect=f10):
            return task.run(), task.run()

    def test_takes_over_only_after_two_sightings_and_a_quiet_player(self):
        task = Probe()
        self.assertEqual(self.run_twice(task), (False, True))
        task = Probe()
        self.run_twice(task, idle=.2)
        self.assertEqual(task.engaged, 0)

    def test_player_input_or_covered_window_only_steps_aside(self):
        for error in (blocked('所选窗口不在前台，已停止输入。'), RuntimeError('检测到手动技能按键，停止战斗任务'),
                      RuntimeError('限时战斗任务达到总超时')):
            task = Probe(error)
            self.run_twice(task)
            self.assertIn('先让开', task.info['状态'])
            task.executor.pause.assert_not_called()

    def test_f10_pauses_and_other_errors_are_reported(self):
        task = Probe(RuntimeError('按下 F10，停止本次前台操作'))
        self.run_twice(task, f10=(False, False, True))
        task.executor.pause.assert_called_once()
        with self.assertRaisesRegex(RuntimeError, '普攻释放失败'):
            self.run_twice(Probe(RuntimeError('普攻释放失败，停止战斗任务')))

    def test_failed_story_click_waits_for_the_mouse_instead_of_switching_off(self):
        class Story(Probe, module.StoryAssist):
            _stuck_tick = None
            log_info = lambda self, text: None
            run = lambda self: module.StoryAssist.run(self)
        with patch.object(module, 'last_input_tick', return_value=100) as tick, \
                patch.object(module, 'player_idle', return_value=5), patch.object(module, 'f10_down', return_value=False):
            task = Story(RuntimeError('点击目标被遮挡，停止点击。'))
            for _ in range(6):
                task.run()
            self.assertEqual((task.engaged, task.info['状态']), (1, module.NUDGE))  # 没动鼠标就不再空点
            tick.return_value, task.error = 200, None
            for _ in range(2):
                task.run()
            self.assertEqual((task.engaged, task.info['状态']), (2, '完'))
            with self.assertRaisesRegex(RuntimeError, '释放'):
                task.error = RuntimeError('按键释放失败')
                for _ in range(2):
                    task.run()

    def test_story_ends_only_after_control_is_back(self):
        class Story(Probe, module.StoryAssist):
            _skips = _control_since = _stuck_tick = None
            seen, engage = module.StoryAssist.seen, module.StoryAssist.engage
            run_loop = lambda self, *_, **__: 1
        task, now = Story(), [0.]
        with patch.object(module, 'monotonic', side_effect=lambda: now[0]), \
                patch.object(module.story, 'skip_button') as button, patch.object(module.story, 'in_control') as control:
            def watch(shown, able, seconds):
                button.return_value, control.return_value = (1. if shown else 0., None), able
                for _ in range(int(seconds*5)):
                    task.seen(None)
                    now[0] += .2
            for _ in range(2):  # 两小段剧情，中间黑屏或无按钮过场很久
                task.engage(None, None)
                watch(False, False, 80)
                watch(False, True, 1)  # 只闪了一下可操作的画面
                watch(True, False, 1)
                self.assertNotIn('状态', task.info)
            watch(False, True, 3)
            self.assertEqual(task.info.pop('状态'), '剧情结束，跳过 2 次')
            watch(False, True, 10)
            self.assertNotIn('状态', task.info)  # 只说一次

    def test_f10_while_waiting_pauses_for_good(self):
        task = Probe()
        self.assertEqual(self.run_twice(task, f10=(True, True)), (False, False))
        task.executor.pause.assert_called()  # 暂停后 OK 不再调用触发器，松开 F10 也不会接手
        self.assertEqual(task.engaged, 0)


class AutoPlayTests(unittest.TestCase):
    def clicks(self, sights, mode=None, touch_at=None):
        """sights：每帧 (右上角剧情按钮在不在, 圆形按钮状态)。返回点了哪些目标。touch_at：玩家从这时起在操作。"""
        import numpy as np
        from src.tasks import StoryTask as story_task
        class Over(Exception):
            pass
        now, current, clicked = [0.], [None], []
        frames = iter(sights)
        def next_frame():
            now[0] += .1
            current[0] = next(frames, None)
            if current[0] is None:
                raise Over
            return np.zeros((1080, 1920, 3), np.uint8)
        task = SimpleNamespace(config={story_task.MODE: mode or story_task.AUTO}, executor=None, next_frame=next_frame,
                               info_set=lambda *a: None, sleep=lambda s: None, notification=lambda *a, **k: None)
        native = SimpleNamespace(size=(1920, 1080), check=lambda: None,
                                 click_client=lambda name, point, guard: clicked.append(name))
        with patch.object(story_task, 'monotonic', lambda: now[0]), \
                patch.object(story_task, 'check_task_runtime'), patch.object(story_task, 'FrameGate') as gate, \
                patch.object(story_task.story, 'skip_button', lambda f: (1. if current[0][0] else 0., (1840, 78))), \
                patch.object(story_task.story, 'auto_button', lambda f: (current[0][1], (1735, 78))), \
                patch.object(story_task.story, 'option_key', lambda f: (0., None)):
            if hasattr(story_task, 'qte'):
                gate_find = patch.object(story_task.qte, 'find', lambda f: None)
                gate_find.start()
                self.addCleanup(gate_find.stop)
            gate.return_value.accept = lambda frame, *a, **k: frame
            try:
                story_task.StoryTask.run_loop(task, native, SimpleNamespace(assert_valid=lambda: None), lost_after=2.,
                                               player_acting=lambda: touch_at is not None and now[0] >= touch_at)
            except Over:
                pass
            except RuntimeError as error:
                self.assertIsNotNone(touch_at)
                self.assertTrue(any(word in str(error) for word in module.YIELD))
                clicked.append('让开')
        return clicked

    def test_player_input_before_a_story_click_yields_without_clicking(self):
        from src.tasks import StoryTask as story_task
        for mode, name in ((story_task.SKIP, 'story_skip'), (story_task.AUTO, 'story_auto')):
            self.assertIn(name, self.clicks([(True, 'off')]*5, mode))
            # 第一帧已看到按钮，等第二帧确认时玩家动了：不点，直接让开
            self.assertEqual(self.clicks([(True, 'off')]*5, mode, touch_at=.1), ['让开'])

    def test_resident_story_passes_player_input_to_the_loop(self):
        seen = []

        class Story(Probe, module.StoryAssist):
            _skips = _control_since = _stuck_tick = None
            engage = module.StoryAssist.engage

            def run_loop(self, native, lease, lost_after=None, player_acting=None):
                seen.append(player_acting())
                watch.touched = True
                seen.append(player_acting())
                return 0
        watch = SimpleNamespace(touched=False)
        with patch.object(module, 'PlayerInput') as listener:
            listener.return_value.__enter__.return_value = watch
            Story().engage(None, None)
        self.assertEqual(seen, [False, True])

    def test_auto_play_is_clicked_only_while_the_story_is_on_screen(self):
        self.assertEqual(self.clicks([(True, 'off')]*5), ['story_auto'])
        # 剧情已经离开，2 秒等待期内同一位置出现相似的圆形按钮：不点
        self.assertEqual(self.clicks([(True, 'on')]*5 + [(False, 'off')]*40), [])


class PlayerInputTests(unittest.TestCase):
    def item(self, kind, device=1, **data):
        item = player_input._Input()
        item.header.type, item.header.device = kind, device
        part = item.data.mouse if kind == 0 else item.data.keyboard
        for name, value in data.items():
            setattr(part, name, value)
        return item

    def touched(self, *items, step=.01):
        watch = player_input.PlayerInput()
        for i, item in enumerate(items):
            watch.feed(item, 100+i*step)
        return watch.touched

    def test_keys_buttons_and_mouse_movement_count(self):
        self.assertTrue(self.touched(self.item(1, key=0x57)))
        self.assertTrue(self.touched(self.item(0, buttons=1)))
        self.assertTrue(self.touched(*[self.item(0, x=-3)]*5))

    def test_simulated_input_key_release_tremor_and_hotkeys_do_not_count(self):
        self.assertFalse(self.touched(self.item(1, device=None, key=0x57), self.item(0, device=None, buttons=1, x=500)))
        self.assertFalse(self.touched(self.item(1, key=0x57, flags=1), self.item(1, key=0x79)))
        self.assertFalse(self.touched(*[self.item(0, x=2)]*20, step=.2))


if __name__ == '__main__':
    unittest.main()
