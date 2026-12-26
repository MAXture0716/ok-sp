"""历练战后从屏边走到 F。全程替身输入，F 只计意图。"""
import unittest
from unittest.mock import patch

from src.daily_flow import turn_rate
from src.daily_flow.modules import training_run as tr
from tests.marker_walk_sim import wall
from tests.training_walk_sim import RewardWorld


class RewardWalkTest(unittest.TestCase):
    def reached(self, world):
        self.assertFalse(world.reason, world.calls)
        self.assertFalse(world.down)
        self.assertEqual(world.violations, 0)
        keys = [k for k, _ in world.calls]
        self.assertEqual(keys.count('f'), 1)
        self.assertLessEqual(world.distance(), world.c.tip)
        self.assertNotIn('side', keys)
        return keys

    def test_fifteen_metres_from_both_sides(self):
        for width in (3840, 2560, 1920, 1280):
            for angle in (150, -150, 25, -25):
                with self.subTest(width=width, angle=angle):
                    world = RewardWorld(angle, width).run()
                    keys = self.reached(world)
                    self.assertLessEqual(world.seconds, 15)
                    self.assertLess(world.metres, 16)
                    self.assertEqual(keys.count('转向'), 2 if abs(angle) == 150 else 1)
                    self.assertGreater(max(v for k, v in world.calls if k == 'w'), 1)
                    self.assertLessEqual(keys.count('w'), 3)

    def test_steer_while_holding_w(self):
        world = RewardWorld(0, 3840).run()
        self.assertIn('微调', self.reached(world))
        self.assertTrue(all(abs(v)*world.rate <= 3.01 for k, v in world.calls if k == '微调'))

    def test_walk_around_a_wall(self):
        world = RewardWorld(0, 1920, (wall(-1, 5, 1, 5),)).run()
        self.reached(world)
        self.assertIn('绕行', str(world.notes))

    def test_rate_changes_after_check_or_first_turn(self):
        class Changed(RewardWorld):
            def view_turn(self, units, guard):
                if len(self.calls) == change:
                    self.rate *= 4.2
                super().view_turn(units, guard)

            def measure(self, guard):
                if self.down:
                    raise AssertionError('边走边量了转速')
                return super().measure(guard)

        # -145 度时放大后碰巧对准，直到行进中微调才暴露转速变化。
        for change in (0, 1):
            for angle in ((150, -150, -145) if change == 0 else (150, -150)):
                with self.subTest(change=change, angle=angle):
                    world = Changed(angle, 2560).run()
                    keys = self.reached(world)
                    self.assertAlmostEqual(world.learned, world.rate)
                    self.assertLessEqual(keys.count('转向'), 4)
                    self.assertLessEqual(world.seconds, 15)

    def test_learn_from_actual_camera_after_a_small_turn(self):
        from tests.test_turn_rate import view

        class Changed(RewardWorld):
            def marker(self):
                return tr.replace(super().marker(), picture=view(self.yaw))

            def view_turn(self, units, guard):
                self.rate = 2*turn_rate.START
                super().view_turn(units, guard)

        world = Changed(13, 1920).run()
        self.reached(world)
        self.assertEqual(world.checks, 1)
        self.assertAlmostEqual(world.learned, world.rate, delta=.0003)

    def test_pinned_edge_cannot_keep_turning_or_authorize_w(self):
        world = RewardWorld(150, 3840)
        with patch.object(world, 'marker', lambda: tr.Scene('reward_right_edge', reward_edge=(1646, 432))):
            world.run()
        self.assertTrue(world.reason)
        self.assertEqual([k for k, _ in world.calls], ['转向']*3)

    def test_release_on_first_prompt_or_lost_marker_and_reject_replacement(self):
        for first in ('reward_prompt', 'unknown', 'reward_world'):
            for replacement in (tr.Scene('reward_walk', reward_marker=(960, 320), reward_distance=321),
                                tr.Scene('reward_right_far', reward_marker=(1500, 320), reward_distance=14)):
                world = RewardWorld(0, 1920)
                start = world.marker()
                flashed = []

                def marker():
                    if not world.calls:
                        return start
                    flashed.append(world.down)
                    return tr.Scene(first) if len(flashed) == 1 else replacement

                with self.subTest(first=first, replacement=replacement), patch.object(world, 'marker', marker):
                    world.run()
                    self.assertIn('未重获', world.reason)
                    self.assertEqual([k for k, _ in world.calls], ['w'])
                    self.assertTrue(flashed[0])
                    self.assertFalse(any(flashed[1:]))

    def test_prompt_must_still_be_present_before_f(self):
        world = RewardWorld(0, 1920)
        start = world.marker()
        samples = iter([tr.Scene('reward_prompt')]*2 + [tr.Scene()])
        held = []

        def marker():
            if not world.calls:
                return start
            held.append(world.down)
            return next(samples)

        with patch.object(world, 'marker', marker):
            world.run()
        self.assertEqual(held, [True, False, False])
        self.assertIn('未发送', world.reason)
        self.assertEqual([k for k, _ in world.calls], ['w'])

    def test_late_prompt_cannot_resume_after_timeout(self):
        for delay, reason in ((5, '未重获'), (60, '60 秒')):
            world = RewardWorld(0, 1920)
            start = world.marker()

            def marker():
                if not world.calls:
                    return start
                if not world.down:
                    world.advance(delay)
                return tr.Scene('reward_prompt')

            with self.subTest(delay=delay), patch.object(world, 'marker', marker):
                world.run()
                self.assertIn(reason, world.reason)
                self.assertFalse(world.down)
                self.assertEqual([k for k, _ in world.calls], ['w'])

    def test_moving_away_releases_w(self):
        world = RewardWorld(0, 1920)
        start = world.marker()
        farther = tr.replace(start, reward_distance=start.reward_distance+1)
        with patch.object(world, 'marker', lambda: farther if world.calls else start):
            world.run()
        self.assertIn('距离增大', world.reason)
        self.assertFalse(world.down)
        self.assertEqual([k for k, _ in world.calls], ['w'])

    def test_battle_or_exception_while_walking_releases_w(self):
        for event in ('battle', 'F10'):
            world = RewardWorld(0, 1920)
            start = world.marker()

            def marker():
                if not world.down:
                    return start
                if event == 'F10':
                    raise RuntimeError('F10')
                return tr.Scene('battle')

            with self.subTest(event=event), patch.object(world, 'marker', marker):
                world.run()
                self.assertTrue(world.reason)
                self.assertFalse(world.down)
                self.assertEqual([k for k, _ in world.calls], ['w'])

    def test_soft_label_still_needs_f_and_all_four_characters(self):
        import cv2
        import numpy as np
        from types import SimpleNamespace as NS
        from tests.test_training_reward_glow import template

        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        label = template('training_take')
        key = template('training_reward_f')
        features = NS(feature_exists=lambda name: True, check_size=lambda f: True, feature_dict={
            'sp_auto_training_take': NS(mat=label), 'sp_auto_training_reward_f': NS(mat=key)})
        window = NS(hwnd=1)
        native = NS(check=lambda: None, size=(1920, 1080), target=1, hwnd_window=window)
        executor = NS(feature_set=features, method=NS(hwnd_window=window), check_enabled=lambda **k: None)
        task = NS(executor=executor, config={'总超时（秒）': 100}, check_exit_policy=lambda: None,
                  next_frame=frame.copy)
        session = tr.open_session(task, native, NS(assert_valid=lambda: None), target=tr.EXERCISE, settings=lambda: None)
        # 模拟整块匹配漏掉提示，仍用真实的键帽和文字复核。
        with patch.object(tr, 'unique_hit', lambda *a, **kw: None):
            text = frame[546:585, 1055:1151]
            text[:] = cv2.GaussianBlur(label, (0, 0), .8)
            self.assertNotEqual(session.sample(True).page, 'reward_prompt')
            frame[548:584, 928:961] = key
            self.assertEqual(session.sample(True).page, 'reward_prompt')
            for x in (7, 27, 47, 67):
                text[:] = label
                text[:, x:x+20] = 0
                self.assertNotEqual(session.sample(True).page, 'reward_prompt')
            text[:] = label
            text[:, 7:27] = label[:, 47:67]
            self.assertNotEqual(session.sample(True).page, 'reward_prompt')
            text[:] = label
            frame[586:625, 1055:1151] = label
            self.assertNotEqual(session.sample(True).page, 'reward_prompt')

    def test_quest_metres_never_supply_a_reward(self):
        def hit(name, *args):
            return {'hud_h': (335, 54), 'hud_alt': (1838, 104), 'training_mark': (940, 320),
                    'training_mark_close': (940, 320)}.get(name)

        with patch.object(tr, 'read_region_words', lambda *a: ('321m',)):
            self.assertEqual(tr.recognize(None, None, hit, True).page, 'unknown')
