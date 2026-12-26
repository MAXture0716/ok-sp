"""一键日常历练：星芒只在自动倍率战后采样，并接入既有领奖流程。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import time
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

    def test_background_native_is_refused_before_opening_a_session(self):
        self.native.is_background = True
        with self.assertRaisesRegex(RuntimeError, "后台输入模式不支持自动历练，未发送输入"):
            self.make_session(auto_rate=True)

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

    def test_walk_probe_uses_lightweight_frame_check_without_full_recognition(self):
        from src.daily_flow.modules import training_reward_star

        session = self.make_session(auto_rate=True)
        with patch.object(tr, "recognize", side_effect=AssertionError("轻量探测不得走整帧识别")):
            with patch.object(tr, "_walk_reward_ui", return_value=None) as ui:
                with patch.object(training_reward_star, "daily_star_point",
                                  return_value=(955, 400)) as detect:
                    self.assertEqual(session.walk_probe(), (None, (955, 400)))
        ui.assert_called_once_with(self.frame, self.task.executor.feature_set)
        detect.assert_called_once_with(self.frame)

        with patch.object(tr, "recognize", side_effect=AssertionError("轻量探测不得走整帧识别")):
            with patch.object(tr, "_walk_reward_ui", return_value="reward_panel") as ui:
                with patch.object(training_reward_star, "daily_star_point",
                                  side_effect=AssertionError("已看到面板时不再找星芒")):
                    self.assertEqual(session.walk_probe(), ("reward_panel", None))
        ui.assert_called_once_with(self.frame, self.task.executor.feature_set)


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

    def test_background_native_is_refused_before_any_training_input(self):
        native = SimpleNamespace(
            is_background=True, check=Mock(), click_client=Mock(), activity_keys=Mock(),
            activity_tap_during_hold=Mock(), training_aim_sweep=Mock(), training_turn=Mock())
        sample = Mock(side_effect=AssertionError("拒绝后台驱动前不得取画面或执行流程"))
        with self.assertRaisesRegex(RuntimeError, "后台输入模式不支持自动历练，未发送输入"):
            tr.execute(self.task, native, Mock(), self.journal, sample, lambda: None, auto_rate=True)
        for action in (native.check, native.click_client, native.activity_keys,
                       native.activity_tap_during_hold, native.training_aim_sweep, native.training_turn):
            action.assert_not_called()
        sample.assert_not_called()
        self.assertFalse(self.journal.has_pending())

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

        def combat(*args, wait_reason, resume_wait, watch):
            self.assertIs(wait_reason, tr.wait_for_clock)
            self.assertEqual(resume_wait, 12)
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

    def test_walk_probe_stops_on_reward_panel_without_extra_f_and_keeps_reward(self):
        def single():
            return tr.Scene("single", (1132, 762), 240, alternate=(1314, 611))

        def double():
            return tr.Scene("double", (1132, 762), 240, alternate=(1314, 477))

        state = [self.first]
        clicks, walks, taps, probes = [], [], [], []

        def click(name, point, guard):
            guard()
            clicks.append(name)
            if name == "training_enter":
                state[0] = tr.Scene("battle")
            elif name == "training_single":
                self.assertIs(self.journal.has_pending(), False)
                state[0] = double()
            elif name == "training_confirm":
                self.assertTrue(self.journal.has_pending())
                state[0] = tr.Scene("result", (708, 988), energy=240, double_badge=True)
            elif name == "training_result":
                state[0] = tr.Scene("open_prompt", energy=240)
            else:
                self.fail(f"星芒流程不应点击 {name}")

        def keys(buttons, seconds, guard, release_when=None):
            guard()
            self.assertEqual(buttons, ("w", "shift"))
            self.assertEqual(seconds, 6.0)
            self.assertTrue(callable(release_when))
            walks.append((buttons, seconds))
            # 模拟长按期间每个 F 节拍后的新帧观察；命中面板后必须立刻返回 True 松手。
            for _ in range(10):
                if release_when():
                    return
            self.fail("领奖面板出现后仍未停止冲刺与连点 F")

        def tap(key, guard):
            guard()
            self.assertEqual(key, "f")
            taps.append(key)

        def probe():
            probes.append(1)
            if len(probes) == 1:
                return None, (966, 400)  # 第一拍后星芒仍居中，可继续。
            state[0] = single()  # 第二拍后轻量新帧先看到面板，完整 sample 才会判单/双倍。
            return "reward_panel", None

        native = SimpleNamespace(click_client=click, activity_keys=keys,
                                 activity_tap_during_hold=tap, walk_probe=probe)

        def combat(*args, wait_reason, resume_wait, watch):
            self.assertIs(wait_reason, tr.wait_for_clock)
            state[0] = tr.Scene("reward_world", reward_star=(960, 400),
                                reward_star_checked=True, energy=240)
            return "模拟战斗结束"

        ticks = iter(range(1, 10000))
        with patch.object(time, "monotonic", side_effect=lambda: next(ticks)):
            with patch.object(tr.combat, "run_combat", side_effect=combat):
                message = tr.execute(self.task, native, Mock(), self.journal,
                                     lambda _reward: state[0], lambda: None, auto_rate=True,
                                     walk_probe=probe)

        self.assertIn("已显示双倍奖励", message)
        self.assertEqual(walks, [(("w", "shift"), 6.0)])
        self.assertEqual(taps, ["f", "f"])
        self.assertEqual(len(probes), 2)
        self.assertEqual(clicks, ["training_enter", "training_single",
                                  "training_confirm", "training_result"])
        self.assertFalse(self.journal.has_pending())
        logs = " ".join(str(call.args) for call in self.task.info_set.call_args_list)
        self.assertIn("提前松开：新帧确认单倍/双倍面板已出现", logs)
        self.assertIn("连点 F 2 次", logs)

    def test_walk_probe_lost_star_releases_hold_and_does_not_tap_again(self):
        state = [self.first]
        clicks, walks, taps, probes = [], [], [], []

        def click(name, point, guard):
            guard()
            clicks.append(name)
            if name == "training_enter":
                state[0] = tr.Scene("battle")
            else:
                self.fail(f"提前松手后不应继续点击 {name}")

        def keys(buttons, seconds, guard, release_when=None):
            guard()
            walks.append((buttons, seconds))
            for _ in range(10):
                if release_when():
                    return
            self.fail("轻量观察失败后仍未停止冲刺与连点 F")

        def tap(key, guard):
            guard()
            taps.append(key)

        def probe():
            probes.append(1)
            return None, None

        native = SimpleNamespace(click_client=click, activity_keys=keys,
                                 activity_tap_during_hold=tap, walk_probe=probe)

        def combat(*args, wait_reason, resume_wait, watch):
            state[0] = tr.Scene("reward_world", reward_star=(960, 400),
                                reward_star_checked=True, energy=240)
            return "模拟战斗结束"

        ticks = iter(range(1, 10000))
        with patch.object(time, "monotonic", side_effect=lambda: next(ticks)):
            with patch.object(tr.combat, "run_combat", side_effect=combat):
                with self.assertRaises(RuntimeError) as caught:
                    tr.execute(self.task, native, Mock(), self.journal,
                               lambda _reward: state[0], lambda: None, auto_rate=True,
                               walk_probe=probe)
        self.assertIn("提前松手原因：新帧未见领奖星芒", str(caught.exception))
        self.assertEqual(taps, ["f"])
        self.assertEqual(probes, [1])
        self.assertEqual(clicks, ["training_enter"])
        self.assertEqual(walks, [(("w", "shift"), 6.0)])
        self.assertFalse(self.journal.has_pending())

    def test_walk_probe_error_releases_hold_and_does_not_tap_again(self):
        state = [self.first]
        clicks, walks, taps, probes = [], [], [], []

        def click(name, point, guard):
            guard()
            clicks.append(name)
            if name == "training_enter":
                state[0] = tr.Scene("battle")
            else:
                self.fail(f"提前松手后不应继续点击 {name}")

        def keys(buttons, seconds, guard, release_when=None):
            guard()
            walks.append((buttons, seconds))
            for _ in range(10):
                if release_when():
                    return
            self.fail("轻量观察失败后仍未停止冲刺与连点 F")

        def tap(key, guard):
            guard()
            taps.append(key)

        def probe():
            probes.append(1)
            raise RuntimeError("窗口或前台校验失败")

        native = SimpleNamespace(click_client=click, activity_keys=keys,
                                 activity_tap_during_hold=tap, walk_probe=probe)

        def combat(*args, wait_reason, resume_wait, watch):
            state[0] = tr.Scene("reward_world", reward_star=(960, 400),
                                reward_star_checked=True, energy=240)
            return "模拟战斗结束"

        ticks = iter(range(1, 10000))
        with patch.object(time, "monotonic", side_effect=lambda: next(ticks)):
            with patch.object(tr.combat, "run_combat", side_effect=combat):
                with self.assertRaises(RuntimeError) as caught:
                    tr.execute(self.task, native, Mock(), self.journal,
                               lambda _reward: state[0], lambda: None, auto_rate=True,
                               walk_probe=probe)
        self.assertIn("提前松手原因：观察异常（RuntimeError: 窗口或前台校验失败）",
                      str(caught.exception))
        self.assertEqual(taps, ["f"])
        self.assertEqual(probes, [1])
        self.assertEqual(clicks, ["training_enter"])
        self.assertEqual(walks, [(("w", "shift"), 6.0)])
        self.assertFalse(self.journal.has_pending())


class StarGuidanceAndCapabilityTests(unittest.TestCase):
    """引路/粗中细/停稳复核/超时停手/无平滑能力退化，均走真实 execute+star_reward 分支。"""

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.journal = ActionJournal(root / "pending.json", root / "legacy.txt")
        self.task = SimpleNamespace(config={tr.ALLOW: True, tr.RATE: tr.DOUBLE},
                                    info_set=Mock(), sleep=Mock())
        self.first = tr.Scene("enter", (1675, 987), 240, 4)

    def _star(self, x, y=400):
        return tr.Scene("reward_world", reward_star=(x, y),
                        reward_star_checked=True, energy=240)

    def _flow(self, *, reward_world, sweep=None, turn=None, available=None,
              state=None, sweeps=None, record=None):
        state = state if state is not None else {"current": None, "settle": []}
        if state["current"] is None:
            state["current"] = self.first
        sweeps = sweeps if sweeps is not None else []
        record = record if record is not None else {}
        clicks = record.setdefault("clicks", [])
        walks = record.setdefault("walks", [])
        taps = record.setdefault("taps", [])

        def single():
            return tr.Scene("single", (1132, 762), 240, alternate=(1314, 611))

        def double():
            return tr.Scene("double", (1132, 762), 240, alternate=(1314, 477))

        def sample(_reward=False):
            if state["settle"]:
                state["current"] = state["settle"].pop(0)
            return state["current"]

        def click(name, point, guard):
            guard()
            clicks.append(name)
            if name == "training_enter":
                state["current"] = tr.Scene("battle")
            elif name == "training_single":
                self.assertIs(self.journal.has_pending(), False)
                state["current"] = double()
            elif name == "training_confirm":
                self.assertTrue(self.journal.has_pending())
                state["current"] = tr.Scene("result", (708, 988), energy=240, double_badge=True)
            elif name == "training_result":
                state["current"] = tr.Scene("open_prompt", energy=240)
            else:
                self.fail(f"星芒流程不应点击 {name}")

        def keys(buttons, seconds, guard, release_when=None):
            guard()
            if buttons == ("w", "shift"):
                self.assertEqual(seconds, 6.0)
                self.assertTrue(callable(release_when))
                walks.append((buttons, seconds, release_when))
                self.assertIs(release_when(), False)
                state["current"] = tr.Scene("reward_prompt", energy=240)
            elif buttons == ("f",):
                self.assertEqual(seconds, .06)
                state["current"] = single()
            else:
                self.fail(f"星芒流程不应走官方找奖励按键 {buttons}")

        def tap(key, guard):
            guard()
            self.assertEqual(key, "f")
            taps.append(key)

        native = SimpleNamespace(click_client=click, activity_keys=keys,
                                 activity_tap_during_hold=tap)
        if sweep is not None:
            native.training_aim_sweep = sweep
        if turn is not None:
            native.training_turn = turn
        if available is not None:
            native.training_aim_sweep_available = available

        def combat(*args, wait_reason, resume_wait, watch):
            self.assertIs(wait_reason, tr.wait_for_clock)
            self.assertEqual(resume_wait, 12)
            state["current"] = reward_world
            return "模拟战斗结束"

        with patch.object(tr.combat, "run_combat", side_effect=combat):
            message = tr.execute(self.task, native, Mock(), self.journal, sample,
                                 lambda: None, auto_rate=True)
        self.assertFalse(self.journal.has_pending())
        return SimpleNamespace(message=message, clicks=clicks, walks=walks,
                               taps=taps, sweeps=sweeps)

    def test_guide_then_coarse_mid_fine_and_settle_recheck_before_reward(self):
        state = {"current": None, "settle": []}
        sweeps = []
        missing = tr.Scene("reward_world", reward_star_checked=True, energy=240)
        plan = [
            # 引路：屏边宝箱只定一次方向；引路结束后必须等停稳再取坐标。
            dict(direction="right", max_seconds=15.0, speed=None,
                 move_to=1480, settle=[self._star(1480)]),
            # 粗调 500/s 后停稳时画面继续滑到 1100，须由下一次中调 180/s 接上。
            dict(direction="right", max_seconds=tr.AIM_FINE_SECONDS, speed=tr.AIM_COARSE_SPEED,
                 move_to=1020, settle=[self._star(1100)]),
            dict(direction="right", max_seconds=tr.AIM_FINE_SECONDS, speed=tr.AIM_MID_SPEED,
                 move_to=985, settle=[self._star(1040)]),
            # 微调后先读到一帧没有星芒，须等待并重读；停稳在 966 才允许前进。
            dict(direction="right", max_seconds=tr.AIM_FINE_SECONDS, speed=tr.AIM_FINE_SPEED,
                 move_to=975, settle=[missing, self._star(966)]),
        ]

        def sweep(direction, guard, observe, *, max_seconds=10.0, speed=None):
            guard()
            self.assertTrue(plan, "训练流程不应多调一次 aim sweep")
            step = plan.pop(0)
            sweeps.append((direction, max_seconds, speed))
            self.assertEqual((direction, max_seconds, speed),
                             (step["direction"], step["max_seconds"], step["speed"]))
            x = step["move_to"]
            state["current"] = tr.replace(state["current"], page="reward_world",
                                          reward_star=(x, 400), reward_star_checked=True,
                                          reward_edge=None)
            seen = observe()
            self.assertIsNotNone(seen, "假驱动在训练流程判定应停的位置仍未停")
            state["settle"].extend(step["settle"])
            return seen

        result = self._flow(reward_world=tr.Scene(
            "reward_right", reward_edge=(1800, 500), reward_star_checked=True, energy=240),
            sweep=sweep, state=state, sweeps=sweeps)

        self.assertEqual(plan, [])
        self.assertEqual(sweeps, [
            ("right", 15.0, None),
            ("right", tr.AIM_FINE_SECONDS, tr.AIM_COARSE_SPEED),
            ("right", tr.AIM_FINE_SECONDS, tr.AIM_MID_SPEED),
            ("right", tr.AIM_FINE_SECONDS, tr.AIM_FINE_SPEED),
        ])
        self.assertIn("已显示双倍奖励", result.message)
        self.assertEqual(result.clicks, ["training_enter", "training_single",
                                         "training_confirm", "training_result"])
        self.assertEqual([(buttons, seconds) for buttons, seconds, _ in result.walks],
                         [(("w", "shift"), 6.0)])
        self.assertEqual(result.taps, ["f"])
        logs = " ".join(str(call.args) for call in self.task.info_set.call_args_list)
        self.assertIn("引路停稳复核", logs)
        self.assertIn("停止时 x=1480，停稳后 x=1480", logs)
        self.assertIn("停止时 x=1020，停稳后 x=1100", logs)
        self.assertIn("停止时 x=975，停稳后 x=966", logs)
        self.assertIn("用 500/秒", logs)
        self.assertIn("用 180/秒", logs)

    def test_guide_without_star_times_out_without_walking_or_pressing_f(self):
        state = {"current": None, "settle": []}
        sweeps = []
        records = {}
        edge = tr.Scene("reward_right", reward_edge=(1800, 500),
                        reward_star_checked=True, energy=240)

        def sweep(direction, guard, observe, *, max_seconds=10.0, speed=None):
            guard()
            sweeps.append((direction, max_seconds, speed))
            state["current"] = edge
            self.assertIsNone(observe())
            return None

        ticks = iter(range(1, 10000))
        with patch.object(time, "monotonic", side_effect=lambda: next(ticks)):
            with self.assertRaisesRegex(RuntimeError, "已连续寻找 60 秒仍未观察到蓝白星芒；未前进、未按 F"):
                self._flow(reward_world=edge, sweep=sweep, state=state,
                           sweeps=sweeps, record=records)
        self.assertTrue(sweeps)
        self.assertTrue(all(direction == "right" and seconds == 15.0 and speed is None
                            for direction, seconds, speed in sweeps))
        # 未前进、未按 F、未发生任何领奖点击；只保留入场点击。
        self.assertEqual(records["clicks"], ["training_enter"])
        self.assertEqual(records["walks"], [])
        self.assertEqual(records["taps"], [])
        self.assertEqual(state["settle"], [])

    def test_unavailable_sweep_capability_falls_back_to_right_small_turn(self):
        state = {"current": None, "settle": []}
        turns = []

        def sweep(*args, **kwargs):
            self.fail("后台等不可用能力不得调用 training_aim_sweep")

        def turn(direction, guard):
            guard()
            turns.append(direction)
            self.assertEqual(direction, "right_small")
            state["current"] = tr.replace(state["current"], reward_star=(968, 400))
            return "turned"

        result = self._flow(reward_world=self._star(1000), sweep=sweep, turn=turn,
                            available=lambda: False, state=state)
        self.assertEqual(turns, ["right_small"])
        self.assertEqual(result.sweeps, [])
        self.assertIn("已显示双倍奖励", result.message)
        self.assertEqual(result.clicks, ["training_enter", "training_single",
                                         "training_confirm", "training_result"])
        logs = " ".join(str(call.args) for call in self.task.info_set.call_args_list)
        self.assertIn("无右键 right_small 尝试1", logs)
        self.assertIn("已对中：领奖点 x=968", logs)

    def test_native_without_sweep_uses_left_small_turn_and_defined_direction_log(self):
        state = {"current": None, "settle": []}
        turns = []

        def turn(direction, guard):
            guard()
            turns.append(direction)
            self.assertEqual(direction, "left_small")
            state["current"] = tr.replace(state["current"], reward_star=(952, 400))
            return "turned"

        result = self._flow(reward_world=self._star(920), turn=turn, state=state)
        self.assertEqual(turns, ["left_small"])
        self.assertIn("已显示双倍奖励", result.message)
        logs = " ".join(str(call.args) for call in self.task.info_set.call_args_list)
        self.assertIn("无右键 left_small 尝试1", logs)
        self.assertIn("已对中：领奖点 x=952", logs)

    def test_capability_query_controls_sweep_even_if_method_exists(self):
        sweep = lambda: None
        self.assertTrue(tr._can_aim_sweep(SimpleNamespace(training_aim_sweep=sweep)))
        self.assertFalse(tr._can_aim_sweep(SimpleNamespace(
            training_aim_sweep=sweep, training_aim_sweep_available=lambda: False)))
        self.assertTrue(tr._can_aim_sweep(SimpleNamespace(
            training_aim_sweep=sweep, training_aim_sweep_available=lambda: True)))
        self.assertFalse(tr._can_aim_sweep(SimpleNamespace(training_turn=lambda *_: "turned")))


@unittest.skipIf(tr is None, "需要 NumPy")
class WalkRewardUiTests(unittest.TestCase):
    """冲刺途中只用既有模板/键帽内芯粗判提示或面板，阈值与真实模板名保持同源。"""

    def setUp(self):
        names = ("sp_auto_training_reward_f", "sp_auto_training_take",
                 "sp_auto_training_interact", "sp_auto_training_reward_f",
                 "sp_auto_training_payout")
        self.features = SimpleNamespace(
            feature_exists=lambda name: name in names,
            feature_dict={name: SimpleNamespace(mat=name) for name in names})
        self.frame = object()

    def test_plain_key_with_take_text_fallback_returns_prompt(self):
        with patch.object(tr, "prompt_key", return_value=True) as prompt, \
                patch.object(tr, "unique_hit", return_value=None) as hit, \
                patch.object(tr, "take_label", return_value=(1112, 567)) as label:
            self.assertEqual(tr._walk_reward_ui(self.frame, self.features), "reward_prompt")
        prompt.assert_called_once_with(self.frame, "sp_auto_training_reward_f")
        label.assert_called_once_with(self.frame, "sp_auto_training_take")
        self.assertEqual([call.args[2].name for call in hit.call_args_list],
                         ["sp_auto_training_take"])
        spec, threshold = hit.call_args.args[2:]
        self.assertEqual(spec.region, (1021/1920, 505/1080, 1223/1920, 630/1080))
        self.assertEqual(threshold, .84)

    def test_interact_and_take_templates_return_prompt_without_text_ocr(self):
        def hit(_frame, _features, spec, threshold):
            return {"sp_auto_training_interact": (940, 560),
                    "sp_auto_training_take": (1110, 566)}.get(spec.name)

        with patch.object(tr, "prompt_key", return_value=False), \
                patch.object(tr, "unique_hit", side_effect=hit) as unique, \
                patch.object(tr, "take_label", side_effect=AssertionError("已有模板命中无需平滑文字")) as label:
            self.assertEqual(tr._walk_reward_ui(self.frame, self.features), "reward_prompt")
        label.assert_not_called()
        self.assertEqual([(call.args[2].name, call.args[3]) for call in unique.call_args_list],
                         [("sp_auto_training_interact", .81), ("sp_auto_training_take", .84)])

    def test_payout_title_alone_releases_for_panel(self):
        def hit(_frame, _features, spec, threshold):
            return (570, 300) if spec.name == "sp_auto_training_payout" else None

        with patch.object(tr, "prompt_key", return_value=False), \
                patch.object(tr, "unique_hit", side_effect=hit) as unique, \
                patch.object(tr, "take_label", side_effect=AssertionError("未确认 F 键不得读领取文字")) as label:
            self.assertEqual(tr._walk_reward_ui(self.frame, self.features), "reward_panel")
        label.assert_not_called()
        self.assertEqual([call.args[2].name for call in unique.call_args_list],
                         ["sp_auto_training_interact", "sp_auto_training_reward_f",
                          "sp_auto_training_payout"])
        self.assertEqual(unique.call_args.args[3], .90)

    def test_no_prompt_and_no_panel_keeps_walking(self):
        with patch.object(tr, "prompt_key", return_value=False), \
                patch.object(tr, "unique_hit", return_value=None) as unique, \
                patch.object(tr, "take_label", side_effect=AssertionError("未确认 F 键不得读领取文字")) as label:
            self.assertIsNone(tr._walk_reward_ui(self.frame, self.features))
        label.assert_not_called()
        self.assertEqual([call.args[2].name for call in unique.call_args_list],
                         ["sp_auto_training_interact", "sp_auto_training_reward_f",
                          "sp_auto_training_payout"])


if __name__ == "__main__":
    unittest.main()
