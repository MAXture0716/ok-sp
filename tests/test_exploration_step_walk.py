"""#190 合成定位、帧和原生持键生命周期。没有游戏画面、外部地图或系统输入。"""
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from src.daily_flow import key_runtime
from src.daily_flow.modules.exploration import step_walk as walk
from src.daily_flow.modules.exploration.route import MapResourceRef, Route, RoutePoint, RouteSegment, RouteStop
from src.daily_flow.modules.exploration.route_recorder import SyntheticFix


MAP = MapResourceRef('synthetic', region_id='test')
START = (100., 100., 0.)


def route(*points):
    segment = RouteSegment('leg', tuple(RoutePoint(*pt) for pt in points))
    return Route('测试', MAP, segment.start_point, (segment,))


def scene(pose, **changes):
    return replace(walk.StepView(pose, MAP, 'ground', True), **changes)


class StepTest(TestCase):
    def setUp(self):
        self.now = 1.
        self.epoch = 0
        self.held = set()
        self.events = []
        self.current = None
        self.scene = []
        self.interrupt = None
        self.front = 222
        self.enterContext(patch.object(walk, '_foreground', lambda: self.front))
        for module, name in ((walk, 'time'), (walk, 'monotonic'), (key_runtime, 'monotonic')):
            self.enterContext(patch.object(module, name, lambda: self.now))
        self.enterContext(patch.object(key_runtime, 'sleep', self.sleep))

        window = SimpleNamespace(hwnd=111, hwnds=[(111,)])
        capture = SimpleNamespace(hwnd_window=window)
        self.native = SimpleNamespace(
            check=Mock(), run=self.run_keys, is_background=True, _post=SimpleNamespace(hwnd=111), target=111,
            size=(1920, 1080), hwnd_window=window, capture=capture,
        )
        executor = SimpleNamespace(method=capture, check_enabled=Mock(), next_frame=self.capture)
        self.task = SimpleNamespace(executor=executor)
        self.tracker = SimpleNamespace(
            matcher=SimpleNamespace(spec=SimpleNamespace(rotation_means='camera')),
            observe=self.observe, lose=Mock(), is_current=lambda f, now: f is self.current and 0 <= now-f.stamp <= .5,
        )
        self.lease = SimpleNamespace(assert_valid=Mock())

    def sleep(self, seconds):
        self.now += seconds
        if self.interrupt is not None:
            self.interrupt()

    def capture(self, time_out):
        self.assertFalse(self.held, '任何取帧都必须在松键后')
        self.assertTrue(0 < time_out <= .4)
        self.now += .05
        self.task.executor._last_frame_time = self.now
        return SimpleNamespace(shape=(1080, 1920, 3), view=self.scene.pop(0))

    def observe(self, crop, stamp, floor):
        self.assertFalse(self.held)
        if crop is None:
            self.epoch += 1
            return SyntheticFix(False, 'ambiguous', stamp, self.epoch, candidate=(108, 100))
        x, y, heading = crop
        self.current = SyntheticFix(True, 'ok', stamp, self.epoch, (x, y), camera_heading=heading,
                                    character_heading=180., map_rotation=90., confidence=.95)
        return self.current

    def press(self, key):
        self.events.append('+'+key)
        self.held.add(key)

    def release(self, key):
        self.events.append('-'+key)
        self.held.remove(key)

    def run_keys(self, keys, duration, guard, release_when):
        self.assertTrue(0 < duration <= .12)
        key_runtime.hold_keys(lambda k: (self, k), keys, duration, guard, release_when)

    def follow(self, *poses, **kwargs):
        return self.follow_frames(*(p for p in poses for _ in range(2)), **kwargs)

    def follow_frames(self, *poses, path=None, ready=lambda: True, **limits):
        self.scene = [p if isinstance(p, walk.StepView) else scene(p) for p in poses]
        return walk.walk_segment(self.task, self.native, self.lease, path or route((100, 100), (108, 100)),
                                 'leg', self.tracker, lambda frame: frame.view, ready=ready, **limits)

    def test_mirror_and_calibrated_camera(self):
        for x, heading, key in ((108, 0, 'd'), (92, 0, 'a'), (108, 90, 'w'), (108, 270, 's')):
            with self.subTest(x=x, heading=heading):
                self.events.clear()
                at = (100, 100, heading)
                end = (x, 100, heading)
                arrival = self.follow(at, end, path=route(at[:2], end[:2]))
                self.assertEqual((arrival.position, arrival.steps), (end[:2], 1))
                self.assertEqual(self.events, ['+'+key, '-'+key])

    def test_turn_at_recorded_corner_then_return_target_without_interaction(self):
        path = route((100, 100), (108, 100), (108, 92))
        stop = RouteStop('box', '测试箱', 'chest_interact', 108, 92, 'leg', 2)
        result = self.follow(START, (108, 100, 0), scene((108, 92, 0), target='box'),
                             path=replace(path, stops=(stop,)))
        self.assertEqual(result.stop, stop)
        self.assertEqual(self.events, ['+d', '-d', '+w', '-w'])

    def test_loss_waits_for_relock_without_moving_on_candidate(self):
        result = self.follow(START, None, (104, 100, 0), (108, 100, 0))
        self.assertEqual(result.steps, 2)
        self.assertEqual(self.events, ['+d', '-d']*2)

    def test_permanent_loss_does_not_retry_motion(self):
        with self.assertRaisesRegex(RuntimeError, '重新确认'):
            self.follow(START, *([None]*30))
        self.assertEqual(self.events, ['+d', '-d'])
        self.tracker.lose.assert_called_once()

    def test_wall_has_one_bounded_retry_after_relocalization(self):
        with self.assertRaisesRegex(RuntimeError, '受阻'):
            self.follow(START, START, START)
        self.assertEqual(self.events, ['+d', '-d']*2)

    def test_wrong_way_drift_heading_and_overshoot_stop_before_correction(self):
        for pose, reason in (((98, 100, 0), '位移'), ((104, 104, 0), '偏离'), ((104, 100, 45), '镜头'),
                             ((109, 100, 0), '往返')):
            with self.subTest(pose=pose):
                self.events.clear()
                with self.assertRaisesRegex(RuntimeError, reason):
                    self.follow(START, pose, path=route((100, 100), (106, 100)))
                self.assertEqual(self.events, ['+d', '-d'])

    def test_bad_confirmed_fix_stops_before_later_stable_pair(self):
        path = route((100, 100), (124, 100))
        tail = [(104, 100, 0)]*2 + [(114, 100, 0)]*2 + [(124, 100, 0)]*2
        for bad, reason in (((108, 108, 0), '偏离'), ((111, 100, 0), '跳变'), ((104, 104, 0), '偏离'),
                            ((98, 100, 0), '位移'), ((104, 100, 30), '镜头')):
            with self.subTest(bad=bad):
                self.events.clear()
                self.tracker.lose.reset_mock()
                with self.assertRaisesRegex(RuntimeError, reason):
                    self.follow_frames(START, START, bad, *tail, path=path)
                self.assertEqual(len(self.scene), len(tail))
                self.assertEqual(self.events, ['+d', '-d'])
                self.tracker.lose.assert_called_once()

    def test_step_distance_stays_relative_to_pre_step_fix_while_settling(self):
        with self.assertRaisesRegex(RuntimeError, '跳变'):
            self.follow_frames(START, START, (106, 100, 0), (111, 100, 0), (108, 100, 0), (108, 100, 0))
        self.assertEqual(len(self.scene), 2)
        self.assertEqual(self.events, ['+d', '-d'])

    def test_first_fix_in_stable_pair_must_match_pre_step_heading(self):
        with self.assertRaisesRegex(RuntimeError, '镜头'):
            self.follow_frames(START, START, (108, 100, 24), (108, 100, 18))
        self.assertEqual(len(self.scene), 1)
        self.assertEqual(self.events, ['+d', '-d'])

    def test_valid_motion_can_settle_before_stable_pair(self):
        arrival = self.follow_frames(START, START, (104, 100, 0), (108, 100, 0), (108, 100, 0))
        self.assertEqual(arrival.position, (108, 100))
        self.assertEqual(self.events, ['+d', '-d'])

    def test_floor_loading_combat_foreign_prompt_and_bad_heading(self):
        for bad in (scene(START, floor='upper'), scene(START, floor=None), scene(START, clear=False),
                    scene(START, target='other'), scene(START, resource=replace(MAP, region_id='other')),
                    scene((100, 100, None)), scene((100, 100, float('nan')))):
            with self.subTest(bad=bad), self.assertRaises(RuntimeError):
                self.follow(bad)
        self.assertFalse(self.events)

    def test_does_not_move_on_unapproved_or_disconnected_path(self):
        with self.assertRaisesRegex(RuntimeError, '路段条件'):
            self.follow(START, ready=lambda: False)
        with self.assertRaisesRegex(ValueError, '不连续'):
            self.follow(START, path=route((100, 100), (145, 100)))
        self.tracker.matcher.spec.rotation_means = 'character'
        with self.assertRaisesRegex(ValueError, '标定'):
            self.follow(START)
        self.assertFalse(self.events)

    def test_f10_releases_both_keys_without_further_capture(self):
        self.task.start_time = object()
        self.interrupt = lambda: setattr(self.task, '_f10_run', self.task.start_time)
        with self.assertRaisesRegex(RuntimeError, 'F10'):
            self.follow(START, path=route((100, 100), (108, 92)))
        self.assertEqual(self.events, ['+w', '+d', '-d', '-w'])
        self.assertFalse(self.held)

    def test_takeover_mid_step_releases_before_exit(self):
        self.interrupt = lambda: setattr(self, 'front', self.native.target)
        with self.assertRaisesRegex(RuntimeError, '焦点'):
            self.follow(START)
        self.assertEqual(self.events, ['+d', '-d'])

    def test_child_rejected_before_host_access_or_input(self):
        from src.daily_flow.failure import Kind, known_cause

        class Child:
            is_child_session = True

            def __getattr__(self, name):
                raise AssertionError(f'子会话不应访问 {name}')

        self.native = Child()
        with patch.object(walk, '_foreground', side_effect=AssertionError), self.assertRaisesRegex(RuntimeError, '子会话') as caught:
            self.follow(START)
        self.lease.assert_valid.assert_not_called()
        self.task.executor.check_enabled.assert_not_called()
        self.assertEqual(self.events, [])
        self.assertEqual(len(self.scene), 2)
        self.assertIs(known_cause(str(caught.exception)).kind, Kind.NOT_SUBMITTED)

    def test_driver_cannot_fall_back_to_global_input(self):
        for key, value in (('is_background', False), ('_post', None)):
            with patch.object(self.native, key, value), self.assertRaisesRegex(RuntimeError, '绑定'):
                self.follow(START)
        self.assertFalse(self.events)

    def foreground(self):
        self.front = self.native.target
        self.native.is_background = False
        self.native._no_steal_focus = True
        self.native._post = None

    def test_foreground_requires_explicit_selection_and_no_reclaim(self):
        self.foreground()
        with self.assertRaisesRegex(RuntimeError, '绑定'):
            self.follow(START)
        self.native._no_steal_focus = False
        with self.assertRaisesRegex(RuntimeError, '绑定'):
            self.follow(START, foreground=True)
        self.foreground()
        self.front = 222
        with self.assertRaisesRegex(RuntimeError, '焦点'):
            self.follow(START, foreground=True)
        self.assertFalse(self.events)

    def test_foreground_runs_only_bound_direction_and_releases(self):
        self.foreground()
        reached = self.follow(START, (108, 100, 0), foreground=True)
        self.assertEqual((reached.steps, self.events), (1, ['+d', '-d']))
        self.assertFalse(self.held)

    def test_foreground_focus_loss_during_chord(self):
        self.foreground()
        self.interrupt = lambda: setattr(self, 'front', 222)
        with self.assertRaisesRegex(RuntimeError, '焦点'):
            self.follow(START, path=route((100, 100), (108, 92)), foreground=True)
        self.assertEqual(self.events, ['+w', '+d', '-d', '-w'])
        self.assertFalse(self.held)

    def test_foreground_mode_switch_stops_without_more_frames(self):
        self.foreground()
        self.interrupt = lambda: setattr(self.native, 'is_background', True)
        with self.assertRaisesRegex(RuntimeError, '绑定'):
            self.follow(START, foreground=True)
        self.assertEqual(self.events, ['+d', '-d'])
        self.assertFalse(self.held)

    def test_sender_retarget_during_step_releases_and_stops(self):
        self.interrupt = lambda: setattr(self.native._post, 'hwnd', 777)
        with self.assertRaisesRegex(RuntimeError, '绑定'):
            self.follow(START)
        self.assertEqual(self.events, ['+d', '-d'])

    def test_only_second_key_release_fails_first_is_still_released(self):
        release = self.release

        def fail(key):
            release(key)
            if key == 'd':
                raise RuntimeError('模拟松键超时')

        self.release = fail
        with self.assertRaisesRegex(RuntimeError, '松键超时'):
            self.follow(START, path=route((100, 100), (108, 92)))
        self.assertEqual(self.events, ['+w', '+d', '-d', '-w'])

    def test_total_time_and_step_limits(self):
        with self.assertRaisesRegex(RuntimeError, '时间不足'):
            self.follow(START, timeout=.15)
        self.assertFalse(self.events)
        with self.assertRaisesRegex(RuntimeError, '步数上限'):
            self.follow(START, (104, 100, 0), max_steps=1)
        self.assertEqual(self.events, ['+d', '-d'])

    def test_prompts_never_authorize_another_step_or_unconfirmed_chest(self):
        path = route((100, 100), (108, 100))
        stop = RouteStop('box', '测试箱', 'chest_interact', 108, 100, 'leg', 1)
        path = replace(path, stops=(stop,))
        arrived = self.follow(START, (108, 100, 0), path=path)
        self.assertIsNone(arrived.stop)
        self.events.clear()
        with self.assertRaisesRegex(RuntimeError, '提示'):
            self.follow(scene(START, target='box'), path=path)
        self.assertFalse(self.events)

    def test_old_frame_after_release_is_rejected_even_if_newer_than_preceding_frame(self):
        def buffered(time_out):
            frame = self.capture(time_out)
            if self.events:
                self.task.executor._last_frame_time = self.now-.08
            return frame
        self.task.executor.next_frame = buffered
        with self.assertRaisesRegex(RuntimeError, '停步后的新画面'):
            self.follow(START, (108, 100, 0))
        self.assertEqual(self.events, ['+d', '-d'])

    def test_frozen_buffer_copy_cannot_trigger_second_step(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('无 NumPy')
        def capture(time_out):
            self.now += .05
            self.task.executor._last_frame_time = self.now
            return np.full((1080, 1920, 3), 1 if self.now < 1.09 else 2, dtype=np.uint8)
        self.task.executor.next_frame = capture
        with self.assertRaisesRegex(RuntimeError, '冻结'):
            walk.walk_segment(self.task, self.native, self.lease, route((100, 100), (108, 100)),
                              'leg', self.tracker, lambda _: scene(START), ready=lambda: True)
        self.assertEqual(self.events, ['+d', '-d'])

    def test_tracker_on_synthetic_minimap_crops(self):
        try:
            import numpy as np
            import cv2  # noqa: F401
        except ImportError:
            self.skipTest('无 OpenCV 或 NumPy')
        from src.daily_flow.modules.exploration.locate import Matcher, MinimapSpec, Tracker
        from src.daily_flow.modules.exploration.replay import Look, render, synthetic_map
        ground = synthetic_map(42, 384, 352)
        spec = MinimapSpec(1., 46., 9., True, 'camera')
        self.tracker = Tracker(Matcher(ground, spec))
        rng = np.random.default_rng(45)
        self.scene = [scene(render(ground, spec, (x, 165, 90), Look(noise=1, icons=0), rng))
                      for x in (190, 190, 190, 190, 196, 196)]
        result = walk.walk_segment(self.task, self.native, self.lease, route((190, 165), (196, 165)),
                                   'leg', self.tracker, lambda frame: frame.view, ready=lambda: True)
        self.assertEqual(self.events, ['+w', '-w'])
        self.assertLess(abs(result.position[0]-196), 1.)

    def test_confirmed_but_stale_never_authorizes_input(self):
        self.tracker.is_current = lambda *args: False
        with self.assertRaisesRegex(RuntimeError, '定位已失效'):
            self.follow(START)
        self.assertFalse(self.events)
