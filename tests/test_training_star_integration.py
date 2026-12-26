"""一键日常历练：星芒只在自动倍率战后采样，并接入既有领奖流程。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily_flow.journal import ActionJournal

try:
    from src.daily_flow.modules import training_run as tr
except ModuleNotFoundError as exc:
    if exc.name != "numpy":
        raise
    tr = None


@unittest.skipIf(tr is None, "需要 NumPy")
class StarSessionSamplingTests(unittest.TestCase):
    """只替换取帧/识别，保留 open_session 的窗口、守卫与采样逻辑。"""
    def setUp(self):
        window = SimpleNamespace(hwnd=42)
        self.page = "reward_world"
        self.frame = SimpleNamespace(shape=(1080, 1920, 3))
        self.task = SimpleNamespace(
            config={tr.ALLOW: True, tr.RATE: tr.DOUBLE, "总超时（秒）": 120},
            info_set=Mock(), sleep=Mock(),
            executor=SimpleNamespace(feature_set=Mock(), method=SimpleNamespace(hwnd_window=window),
                                     check_enabled=lambda **_: None),
            check_exit_policy=lambda: None,
            next_frame=lambda: self.frame,
        )
        self.native = SimpleNamespace(size=(1920, 1080), hwnd_window=window, target=42,
                                      check=lambda: None, view_turn=lambda units, guard: (guard(), None))
        self.enterContext(patch.object(tr.FrameGate, "accept", lambda _, frame, *a, **kw: frame))
        self.enterContext(patch.object(tr, "recognize", lambda *a, **kw: tr.Scene(self.page)))
        self.enterContext(patch.object(tr, "_turn_tiles", lambda frame: ()))
        self.enterContext(patch.object(tr.turn_rate, "TURN", tr.turn_rate.TurnRate()))
        self.lease = SimpleNamespace(assert_valid=lambda: None)

    def make_session(self, *, auto_rate):
        return tr.open_session(self.task, self.native, self.lease, target=tr.EXERCISE,
                               settings=lambda: None, auto_rate=auto_rate)

    def test_star_is_sampled_only_for_auto_rate_reward_frames(self):
        from src.daily_flow.modules import training_reward_star

        cases = (
            ("reward_world", True, True, True),
            ("reward_prompt", True, True, True),
            ("reward_walk", True, True, True),
            ("reward_world", False, True, False),
            ("reward_world", True, False, False),
            ("single", True, True, False),
            ("double", True, True, False),
            ("result", True, True, False),
        )
        for page, auto_rate, reward, expected in cases:
            with self.subTest(page=page, auto_rate=auto_rate, reward=reward):
                self.page = page
                with patch.object(training_reward_star, "daily_star_point", return_value=(1010, 488)) as detect:
                    view = self.make_session(auto_rate=auto_rate).sample(reward=reward)
                self.assertEqual(view.page, page)
                self.assertIs(view.reward_star_checked, expected)
                if expected:
                    detect.assert_called_once_with(self.frame)
                    self.assertEqual(view.reward_star, (1010, 488))
                else:
                    detect.assert_not_called()
                    self.assertIsNone(view.reward_star)

    def test_checked_is_kept_even_when_star_is_not_visible(self):
        from src.daily_flow.modules import training_reward_star

        self.page = "reward_world"
        with patch.object(training_reward_star, "daily_star_point", return_value=None) as detect:
            view = self.make_session(auto_rate=True).sample(reward=True)
        detect.assert_called_once_with(self.frame)
        self.assertIs(view.reward_star_checked, True)
        self.assertIsNone(view.reward_star)


@unittest.skipIf(tr is None, "需要 NumPy")
class StarRewardFlowTests(unittest.TestCase):
    """用替身走完一次自动倍率战后领奖：对中→长按冲刺/连点 F→原有领取提交。"""
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.journal = ActionJournal(root / "pending.json", root / "legacy.txt")
        self.task = SimpleNamespace(config={tr.ALLOW: True, tr.RATE: tr.DOUBLE},
                                    info_set=Mock(), sleep=Mock())
        self.first = tr.Scene("enter", (1675, 987), 240, 4)

    def test_auto_rate_star_aims_then_uses_one_hold_with_taps_before_existing_reward(self):
        state = [self.first]
        clicks, sweeps, walks, taps = [], [], [], []

        def single():
            return tr.Scene("single", (1132, 762), 240, alternate=(1314, 611))

        def double():
            return tr.Scene("double", (1132, 762), 240, alternate=(1314, 477))

        def click(name, point, guard):
            guard()
            clicks.append(name)
            if name == "training_enter":
                state[0] = tr.Scene("battle")
            elif name == "training_single":
                self.assertTrue(self.journal.has_pending() is False)
                state[0] = double()
            elif name == "training_confirm":
                self.assertTrue(self.journal.has_pending())
                state[0] = tr.Scene("result", (708, 988), double_badge=True)
            elif name == "training_result":
                state[0] = tr.Scene("open_prompt")
            else:
                self.fail(f"星芒流程不应点击 {name}")

        def keys(buttons, seconds, guard, release_when=None):
            guard()
            if buttons == ("w", "shift"):
                self.assertEqual(seconds, 6.0)
                self.assertTrue(callable(release_when))
                walks.append((buttons, seconds, release_when))
                # 外层守卫与连点回调都走真实 check_budget/guard 路径；一次只按一下 F。
                self.assertIs(release_when(), False)
                state[0] = tr.Scene("reward_prompt")
            elif buttons == ("f",):
                self.assertEqual(seconds, .06)
                state[0] = single()
            else:
                self.fail(f"星芒流程不应走官方找奖励按键 {buttons}")

        def tap(key, guard):
            guard()
            self.assertEqual(key, "f")
            taps.append(key)

        def sweep(direction, guard, observe, *, max_seconds=10.0, speed=None):
            guard()
            current = state[0]
            self.assertEqual((current.page, current.reward_star), ("reward_world", (1000, 400)))
            self.assertTrue(current.reward_star_checked)
            sweeps.append((direction, max_seconds, speed))
            state[0] = tr.replace(current, reward_star=(955, 400))
            seen = observe()
            self.assertIsNotNone(seen)
            return seen

        native = SimpleNamespace(click_client=click, activity_keys=keys,
                                 activity_tap_during_hold=tap, training_aim_sweep=sweep)

        def combat(*args, **kwargs):
            self.assertTrue(kwargs["training"])
            state[0] = tr.Scene("reward_world", reward_star=(1000, 400), reward_star_checked=True)
            return "模拟战斗结束"

        with patch.object(tr.combat, "run_combat", side_effect=combat):
            message = tr.execute(self.task, native, Mock(), self.journal, lambda _reward: state[0],
                                 lambda: None, auto_rate=True)

        self.assertIn("已显示双倍奖励", message)
        self.assertEqual(sweeps, [("right", tr.AIM_FINE_SECONDS, tr.AIM_FINE_SPEED)])
        self.assertEqual([(b, s) for b, s, _ in walks], [(("w", "shift"), 6.0)])
        self.assertEqual(taps, ["f"])
        self.assertEqual(clicks, ["training_enter", "training_single", "training_confirm", "training_result"])
        self.assertFalse(self.journal.has_pending())
        self.assertTrue(any(call.args and "历练星芒" in str(call.args[0])
                            for call in self.task.info_set.call_args_list))


if __name__ == "__main__":
    unittest.main()
