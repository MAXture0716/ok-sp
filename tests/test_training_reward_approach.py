"""历练战后近点对齐：跨过目标、交回转向、单帧提示与同场预算（合成轨迹，无游戏账号）。

F 只代表按键意图，到达提示与实际到账不在此验证。
"""
import unittest
from unittest.mock import patch

try:
    from src.daily_flow.modules import training_run as tr
    from tests import training_approach_sim as sim
except ModuleNotFoundError as exc:
    if exc.name != 'numpy':
        raise
    tr = None


@unittest.skipIf(tr is None, '需要 NumPy')
class RewardApproachTrajectoryTest(unittest.TestCase):
    def named(self, name):
        return next(t for t in sim.trajectories(tr) if t.name == name)

    def run_named(self, name):
        return sim.run(tr, self.named(name))

    def mirrored(self, stem):
        return [(label, self.run_named(f'{stem}（{label}）')) for label in ('右', '左')]

    def assertSafe(self, r):
        self.assertEqual(r['wrong'], 0, r['inputs'])
        self.assertEqual(r['violations'], 0, r['inputs'])  # 输入驱动不会拒绝的参数
        self.assertFalse(r['pending'])
        self.assertLessEqual(r['f'], 1)

    def assertReached(self, r):
        self.assertSafe(r)
        self.assertIsNone(r['error'], r['inputs'])
        self.assertEqual(r['f'], 1)
        self.assertEqual(r['inputs'][-1], 'f')

    def test_front_and_offset_approach_reach_prompt(self):
        self.assertReached(self.run_named('正前方直行'))
        for label, r in self.mirrored('偏前方横移后直行'):
            with self.subTest(side=label):
                self.assertReached(r)

    def test_stable_turn_hint_in_near_flow_is_handed_back_instead_of_waiting(self):
        # 原实现：近点里连续出现小转/屏边提示时原地等 5 秒后报错。
        for stem in ('近处偏前方，提示变成小转', '前进跨过目标后屏边提示', '距离读数缺失'):
            for label, r in self.mirrored(stem):
                with self.subTest(stem=stem, side=label):
                    self.assertReached(r)
                    self.assertGreaterEqual(r['turns'], 1)
                    self.assertLess(r['seconds'], 15)

    def test_crossing_uses_only_legal_small_aim_and_forward_inputs(self):
        # 旧版用 0.06 秒 A/D 纠正跨过目标，两种输入驱动都会以「不支持的操作」拒绝。
        # 定制流程不再交替横移，改用合法的小步 training_turn + 按住 W 前进到达提示。
        for stem in ('横移跨过目标', '近处偏前方，提示变成小转', '距离读数缺失'):
            for label, r in self.mirrored(stem):
                with self.subTest(stem=stem, side=label):
                    self.assertReached(r)
                    self.assertEqual(r['reversals'], 0)
                    side = 'right' if label == '右' else 'left'
                    self.assertEqual(r['inputs'], [f'{side}_small:1', 'w', 'f'])

    def test_walking_with_drift_keeps_aim_turns_within_near_cap(self):
        # 定制流程：近点连续按住 W（不再用旧版 A/D 横移），W 期间保持小角度对准。
        # 仅靠有限转向校正漂移；NEAR_AIM_CAP 仍是单次进入的上限，不能无限原地转。
        for side in (1, -1):
            with self.subTest(side=side):
                r = sim.run(tr, sim.Trajectory('边走边偏', (.7*side, 7.), drift=3.*side, cam=0., strafe=1.2))
                self.assertReached(r)
                self.assertGreater(r['turns'], 0)
                self.assertLessEqual(r['turns'], tr.NEAR_AIM_CAP)

    def test_missing_distance_is_not_evidence_of_forward_stall(self):
        # c68ff1b：距离缺失时 None == None 被当作距离不变，正前方直行 3 次 W 后误判无进展。
        r = self.run_named('正前方直行，距离缺失')
        self.assertReached(r)
        self.assertEqual(r['inputs'], ['w', 'f'])

    def test_replacement_turn_hint_after_loss_does_not_turn(self):
        # c68ff1b：丢标后别处出现两帧远端提示即交回转向，向替代目标连续转动。
        for label, r in self.mirrored('丢标后别处出现远端提示'):
            with self.subTest(side=label):
                self.assertSafe(r)
                self.assertEqual(r['turns'], 0, r['inputs'])
                self.assertEqual(r['f'], 0)
                self.assertIn('未重获同一领奖标记', r['error'])

    def test_same_height_far_jump_after_walk_and_loss_does_not_turn(self):
        # e82b24a：前进一步、丢标 3 帧后，同高度 540 像素外出现远端提示，仍向它转动 6 次。
        S = tr.Scene
        walk = S('reward_walk', reward_marker=(960, 330), reward_distance=6)
        for side, x in (('right', 1500), ('left', 420)):
            with self.subTest(side=side):
                far = S(f'reward_{side}_far', reward_marker=(x, 330))
                script = [walk]*3 + [S('reward_world')]*3 + [far]*400
                r = sim.run(tr, sim.Trajectory(f'同高度跳位（{side}）', (0., 7.), script=script))
                self.assertSafe(r)
                self.assertEqual(r['inputs'], ['w'])
                self.assertEqual(r['turns'], 0)
                self.assertIn('未重获同一领奖标记', r['error'])
        # 正例：真实横移跨过目标后，紧接的新帧容许横坐标跳动并完成对准。
        for label, r in self.mirrored('横移跨过目标'):
            with self.subTest(positive=label):
                self.assertReached(r)

    def test_driver_contract_matches_both_input_drivers(self):
        from src.child_session_runtime import ChildInputBase
        for keys, seconds in ((('a',), .12), (('d',), .12), (('w',), .12), (('f',), .06)):
            self.assertTrue(sim.driver_accepts(keys, seconds), (keys, seconds))
        for keys, seconds in ((('a',), .06), (('d',), .06), (('f',), .12), (('d',), .24)):
            self.assertFalse(sim.driver_accepts(keys, seconds), (keys, seconds))
        try:
            from src.estate_live import LiveInput
        except ModuleNotFoundError:
            return  # 前台驱动依赖 Win32，仅在 Windows 上核对两份规则一致
        # activity_keys 通过类直接调用 LiveInput._guarded_activity_keys，只替换该发送入口，
        # 保留 activity_keys 自身的参数核对。
        fake = object()
        with patch.object(LiveInput, '_guarded_activity_keys', return_value=None) as send:
            for keys in (('a',), ('d',), ('w',), ('f',), ('space',), ('w', 'a')):
                for seconds in (.06, .07, .12, .24, .95):
                    try:
                        LiveInput.activity_keys(fake, keys, seconds, lambda: None)
                        live = True
                    except RuntimeError as exc:
                        self.assertEqual(str(exc), '不支持的操作')
                        live = False
                    self.assertEqual(live, sim.driver_accepts(keys, seconds), (keys, seconds))
        self.assertTrue(send.called)

    def test_no_progress_stops_repeated_turns_and_strafe_growth_case_reaches(self):
        # 定制流程用 training_turn 做小角度对准，不再交替 A/D；旧的“横移后偏差增长”
        # 轨迹现在由连续 W+小转到达提示。真正没有进展时，同方向小转仍被 NEAR_STALL_CAP 截停。
        for label, r in self.mirrored('横移无进展'):
            with self.subTest(stem='横移无进展', side=label):
                self.assertSafe(r)
                self.assertEqual(r['f'], 0)
                self.assertIn('无进展', r['error'])
                self.assertIn('停止重复原方向', r['error'])
                side = 'right' if label == '右' else 'left'
                self.assertEqual(r['inputs'], [f'{side}_small:1']*tr.NEAR_STALL_CAP)
        for label, r in self.mirrored('横移后偏差增长'):
            with self.subTest(stem='横移后偏差增长', side=label):
                self.assertReached(r)

    def test_occlusion_competing_and_relocated_marker_never_authorize_movement(self):
        for stem in ('长时间遮挡', '竞争目标', '旧坐标后重现他处'):
            for label, r in self.mirrored(stem):
                with self.subTest(stem=stem, side=label):
                    self.assertSafe(r)
                    self.assertEqual(r['f'], 0)
                    self.assertIn('未重获同一领奖标记', r['error'])
                    self.assertEqual(r['moves'], 1)  # 扰动出现前已确认的一步前进
        for label, r in self.mirrored('短暂遮挡后同一目标'):
            with self.subTest(side=label):
                self.assertReached(r)

    def test_distance_jump_is_not_near_or_crossing_evidence(self):
        for stem in ('距离跳变一帧', '距离持续跳变'):
            for label, _ in self.mirrored(stem):
                with self.subTest(stem=stem, side=label):
                    traj = self.named(f'{stem}（{label}）')
                    with patch.object(sim, 'Mock') as info:
                        r = sim.run(tr, traj)
                    self.assertReached(r)
                    if stem == '距离持续跳变':
                        texts = ' '.join(str(c) for c in info.return_value.call_args_list)
                        self.assertIn('距离读数跳变', texts)

    def test_single_frame_prompt_is_accepted_by_custom_immediate_confirmation(self):
        # 旧版把单帧闪现视为注入假帧，禁止据此按 F。定制近点流程改为一帧提示即确认，
        # 假帧不再可被源区分：这里如实记录误输入保护计数增加，只允许这一次 F、不追加移动。
        for label in ('右', '左'):
            with self.subTest(side=label):
                with patch.object(sim, 'Mock') as info:
                    r = sim.run(tr, self.named(f'单帧交互提示（{label}）'))
                self.assertEqual(r['wrong'], 1)      # 注入的一帧被当作真实提示接受
                self.assertEqual(r['violations'], 0)
                self.assertFalse(r['pending'])
                self.assertEqual(r['f'], 1)
                self.assertEqual(r['moves'], 1)
                self.assertEqual(r['inputs'][-1], 'f')
                texts = ' '.join(str(c) for c in info.return_value.call_args_list)
                self.assertIn('前进中出现交互提示，立即松开 W 并确认领取', texts)

    def test_prompt_vanishing_only_after_f_is_not_waited_for(self):
        # 定制近点：第一帧真实提示即确认领取，不再等连续两帧；第三帧提示消失已发生在 F 之后。
        for label, r in self.mirrored('F 前提示消失'):
            with self.subTest(side=label):
                self.assertReached(r)
                self.assertTrue(r['arrived'])        # 到达提示出现过
                self.assertEqual(r['f'], 1)
                self.assertFalse(r['timeout'])

    def test_f10_stops_without_further_input(self):
        for label, r in self.mirrored('F10 紧急停止'):
            with self.subTest(side=label):
                self.assertSafe(r)
                self.assertIn('F10', r['error'])
                self.assertEqual(r['moves'], 1)
                self.assertEqual(r['f'], 0)

    def test_reentry_shares_one_budget_per_battle_and_next_battle_starts_fresh(self):
        made = {'near': [], 'search': []}
        near_cls, search_cls = tr.NearBudget, tr.SearchBudget

        def near(*a, **k):
            made['near'].append(near_cls(*a, **k))
            return made['near'][-1]

        def search(*a, **k):
            made['search'].append(search_cls(*a, **k))
            return made['search'][-1]
        S = tr.Scene
        # 无距离读数，整场停留在「开始对齐」；途中真实交回转向并再次进入近点。
        walk = S('reward_walk', reward_marker=(1080, 330))
        hint = S('reward_right_small', reward_marker=(1250, 330))
        script = [walk]*3 + [hint]*2 + [S('reward_world')] + [walk]*6 + [S('reward_prompt')]*4
        traj = sim.Trajectory('交回后再进近点（右）', (0., 7.), script=script)
        with patch.object(tr, 'NearBudget', side_effect=near), \
                patch.object(tr, 'SearchBudget', side_effect=search):
            first = sim.run(tr, traj)
            second = sim.run(tr, traj)
        self.assertEqual((len(made['near']), len(made['search'])), (2, 2))
        for r, budget, aimed in zip((first, second), made['near'], made['search']):
            self.assertReached(r)
            self.assertGreaterEqual(budget.entries, 2)
            self.assertGreaterEqual(budget.handoffs, 1)
            self.assertEqual(budget.stage, '开始对齐')
            lateral = sum(k[0] in 'ad' and not k.startswith(('left', 'right')) for k in r['inputs'])
            self.assertEqual(budget.steps['a']+budget.steps['d'], lateral)
            self.assertEqual(aimed.aimed, r['turns'])
        self.assertEqual(first['inputs'], second['inputs'])  # 下一场不继承上一场的锚点或计数

    def test_single_missing_frame_after_turn_handoff_only_uses_bounded_small_turns(self):
        # c68ff1b：交回转向后下一帧短暂丢标，旧 approach 判为页面变化并中止。
        # 定制流程改为近点连续 W+小转确认，这里只允许同侧小转，不放大到远端转向或 A/D。
        for side in ('right', 'left'):
            with self.subTest(side=side):
                x = 1080 if side == 'right' else 840
                S = tr.Scene
                walk = S('reward_walk', reward_marker=(x, 330), reward_distance=3)
                hint = S(f'reward_{side}_small', reward_marker=(1250 if side == 'right' else 670, 330))
                script = ([walk]*3 + [hint]*2 + [S('reward_world')] + [walk]*6 + [S('reward_prompt')]*4)
                traj = sim.Trajectory(f'交回后单帧丢标（{side}）', (0., 7.), script=script)
                r = sim.run(tr, traj)
                self.assertReached(r)
                self.assertEqual(r['inputs'], [f'{side}_small:1']*3 + ['f'])
                self.assertEqual(r['turns'], 3)  # 只做同侧小转，没有补找大转或 A/D

    def test_handoff_cap_bounds_repeated_reentry(self):
        self.assertGreaterEqual(tr.NEAR_HANDOFF_CAP, 1)
        budget = tr.NearBudget(handoffs=tr.NEAR_HANDOFF_CAP)
        S = tr.Scene
        walk = S('reward_walk', reward_marker=(1080, 330))
        hint = S('reward_right_small', reward_marker=(1250, 330))
        traj = sim.Trajectory('交回次数封顶（右）', (0., 7.),
                              script=[walk]*3 + [hint]*2 + [S('reward_world')] + [walk]*6 + [S('reward_prompt')]*4)
        with patch.object(tr, 'NearBudget', return_value=budget):
            r = sim.run(tr, traj)
        self.assertSafe(r)
        self.assertEqual(r['f'], 0)
        self.assertIn('已交回转向', r['error'])
        self.assertEqual(r['inputs'], ['right_small:1'])
        self.assertEqual(r['turns'], 1)


if __name__ == '__main__':
    unittest.main()
