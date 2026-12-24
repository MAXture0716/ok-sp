"""精力计划的离线校验与试算；不启动 Qt、不连接游戏、不发送输入。"""
import unittest

from src.daily_flow import consumption_plan as cp


A, B, C = '实战锻炼', '动机分析', '燃烧实验'


def count_config(entries, rate=cp.SINGLE, mode=cp.MODE_COUNT):
    return {cp.TRAIN_MODE_KEY: mode, cp.RATE_KEY: rate,
            cp.TRAIN_COUNT_PLAN_KEY: cp.training_count_to_config(entries),
            cp.TRAIN_ALL_PLAN_KEY: '[]'}


def all_config(targets, mode=cp.MODE_ALL):
    return {cp.TRAIN_MODE_KEY: mode,
            cp.TRAIN_COUNT_PLAN_KEY: '[]',
            cp.TRAIN_ALL_PLAN_KEY: cp.training_all_to_config(targets)}


class DefaultsAndAuthorization(unittest.TestCase):
    def test_unselected_never_plans_or_authorizes(self):
        for key in (cp.TRAIN_MODE_KEY, cp.WEEK_MODE_KEY):
            config = {key: cp.MODE_NONE}
            self.assertFalse(cp.training_plan({cp.TRAIN_MODE_KEY: cp.MODE_NONE}).ok)
            self.assertIn('未选择', cp.training_plan({cp.TRAIN_MODE_KEY: cp.MODE_NONE}).error)
            self.assertIn('未选择', cp.execution_reason_for_weekly({cp.WEEK_MODE_KEY: cp.MODE_NONE}))
        self.assertIn('不会自动历练', cp.execution_reason_for_training({}))

    def test_missing_key_defaults_to_unselected(self):
        self.assertEqual(cp.training_plan({}).ok, False)
        self.assertEqual(cp.weekly_plan({}).ok, False)

    def test_only_training_all_is_executable_other_new_modes_are_preview_only(self):
        self.assertIsNone(cp.execution_reason_for_training(all_config((A, B))))
        for config in (count_config(((A, 30),)),
                       {cp.WEEK_MODE_KEY: cp.MODE_COUNT, **{k: 1 for k in cp.WEEK_COUNT_KEYS.values()}}):
            if cp.WEEK_MODE_KEY in config:
                self.assertTrue(cp.weekly_plan(config).ok)
                reason = cp.execution_reason_for_weekly(config)
            else:
                self.assertTrue(cp.training_plan(config).ok)
                reason = cp.execution_reason_for_training(config)
            self.assertIn('尚未接入执行器', reason)
            self.assertIn('未发送任何输入', reason)

    def test_invalid_plan_never_authorizes(self):
        bad = all_config(())
        self.assertFalse(cp.training_plan(bad).ok)
        self.assertIn('尚未选择', cp.execution_reason_for_training(bad))
        self.assertNotIn('尚未接入执行器', cp.execution_reason_for_training(bad))

    def test_unknown_mode_is_rejected(self):
        self.assertFalse(cp.training_plan({cp.TRAIN_MODE_KEY: '随便花'}).ok)
        self.assertFalse(cp.weekly_plan({cp.WEEK_MODE_KEY: '随便花'}).ok)


class TrainingCount(unittest.TestCase):
    def test_catalog_excludes_weekly_review(self):
        self.assertNotIn('重案回顾', dict(cp.TRAINING_GROUPS))
        self.assertNotIn('永恒与瞬息', cp.TRAIN_TARGETS)
        self.assertIn(A, cp.TRAIN_TARGETS)
        self.assertIn('滚石的炮火', cp.TRAIN_TARGETS)
        self.assertEqual(cp.training_category(C), '潜质探索')

    def test_multi_target_single_rate_allocations(self):
        config = count_config(((A, 60), (B, 30), (C, 90)))
        plan = cp.training_plan(config)
        self.assertTrue(plan.ok, plan.error)
        self.assertEqual(plan.allocations, ((A, 2), (B, 1), (C, 3)))
        self.assertIn(f'预计 {60} 精力 → 单倍 2 场', plan.text)
        self.assertIn(f'{B}：预计 30 精力 → 单倍 1 场', plan.text)
        self.assertIn('共 6 场', plan.text)

    def test_double_rate_is_60_per_run_and_still_estimated_energy(self):
        plan = cp.training_plan(count_config(((A, 120), (B, 60)), rate=cp.DOUBLE))
        self.assertTrue(plan.ok, plan.error)
        self.assertEqual(plan.allocations, ((A, 2), (B, 1)))
        self.assertIn('双倍 2 场', plan.text)

    def test_double_rate_rejects_thirty_multiple_not_sixty(self):
        problem = cp.validate_training_count_entries(((A, 90),), cp.DOUBLE)
        self.assertIn('60 的倍数', problem)
        self.assertFalse(cp.training_plan(count_config(((A, 90),), rate=cp.DOUBLE)).ok)

    def test_energy_must_be_integer_thirty_multiple_in_range(self):
        for bad in (0, -30, 29, 45, 70, 99900, 30.0, '60', True, None):
            problem = cp.validate_training_count_entries(((A, bad),))
            self.assertIsNotNone(problem, repr(bad))
        self.assertIsNone(cp.validate_training_count_entries(((A, 30), (B, 60), (C, 9990))))

    def test_empty_duplicate_and_unknown_rows_invalid(self):
        for entries in ((), ((A, 30), (A, 60)), (('不存在', 30),)):
            self.assertFalse(cp.training_plan(count_config(entries)).ok)

    def test_rate_and_target_not_in_legacy_catalog(self):
        self.assertFalse(cp.training_plan(count_config(((A, 30),), rate='自动选择')).ok)
        self.assertFalse(cp.training_plan(count_config((('永恒与瞬息', 60),))).ok)

    def test_strict_roundtrip_and_malformed_json(self):
        entries = ((A, 30), (B, 60))
        config = count_config(entries)
        self.assertEqual(cp.training_count_entries_from_config(config), entries)
        for raw in ('not json', '{}', '[{"target":"%s"}]' % A,
                    '[{"target":"%s","energy":30,"runs":1}]' % A,
                    '[{"target":"%s","energy":"30"}]' % A):
            self.assertIsNone(cp.training_count_entries_from_config({cp.TRAIN_COUNT_PLAN_KEY: raw}))
            self.assertFalse(cp.training_plan({cp.TRAIN_MODE_KEY: cp.MODE_COUNT, cp.RATE_KEY: cp.SINGLE,
                                               cp.TRAIN_COUNT_PLAN_KEY: raw}).ok)

    def test_all_mode_does_not_read_count_rows(self):
        config = {cp.TRAIN_MODE_KEY: cp.MODE_ALL, cp.TRAIN_ALL_PLAN_KEY: cp.training_all_to_config((A, B)),
                  cp.TRAIN_COUNT_PLAN_KEY: 'broken'}
        self.assertTrue(cp.training_plan(config).ok)


class TrainingAll(unittest.TestCase):
    def test_95_energy_two_targets_is_A_B_A(self):
        config = all_config((A, B))
        self.assertEqual(cp.total_training_runs(95), 3)
        self.assertEqual(cp.split_training_runs((A, B), 95), ((A, 2), (B, 1)))
        self.assertEqual(cp.round_robin_training_runs((A, B), 95), (A, B, A))
        plan = cp.training_plan(config, 95)
        self.assertTrue(plan.ok, plan.error)
        self.assertEqual(plan.allocations, ((A, 2), (B, 1)))
        self.assertEqual(plan.schedule, (A, B, A))
        self.assertIn('95 → 3 场', plan.title)
        self.assertIn('执行顺序：实战锻炼 → 动机分析 → 实战锻炼', plan.text)
        self.assertIn('不足 30 的 5 精力不计', plan.text)

    def test_round_robin_first_gets_remainder_and_fair_split(self):
        self.assertEqual(cp.split_training_runs((A, B), 180), ((A, 3), (B, 3)))
        self.assertEqual(cp.round_robin_training_runs((A, B), 180), (A, B, A, B, A, B))
        self.assertEqual(cp.split_training_runs((A, B, C), 210), ((A, 3), (B, 2), (C, 2)))
        self.assertEqual(cp.round_robin_training_runs((A, B, C), 210), (A, B, C, A, B, C, A))
        self.assertEqual(cp.split_training_runs((A, B), 60), ((A, 1), (B, 1)))
        self.assertEqual(cp.round_robin_training_runs((A, B), 60), (A, B))

    def test_single_target_gets_all_runs(self):
        self.assertEqual(cp.split_training_runs((A,), 150), ((A, 5),))
        self.assertEqual(cp.round_robin_training_runs((A,), 150), (A,) * 5)
        self.assertEqual(cp.training_plan(all_config((A,)), 150).allocations, ((A, 5),))

    def test_below_one_run_or_zero_energy_has_empty_schedule(self):
        for energy in (0, 29):
            self.assertEqual(cp.round_robin_training_runs((A, B), energy), ())
            plan = cp.training_plan(all_config((A, B)), energy)
            self.assertTrue(plan.ok)
            self.assertIn('本次不执行任何场次', plan.text)

    def test_negative_or_nonint_energy_rejected(self):
        for bad in (-1, 30.0, '60'):
            with self.assertRaises(ValueError):
                cp.total_training_runs(bad)
            self.assertFalse(cp.training_plan(all_config((A,)), bad).ok)
        with self.assertRaises(ValueError):
            cp.split_training_runs((), 60)
        with self.assertRaises(ValueError):
            cp.split_training_runs((A, A), 60)

    def test_config_has_only_target_no_energy_and_strict_parser(self):
        raw = cp.training_all_to_config((A, B))
        self.assertNotIn('energy', raw)
        config = {cp.TRAIN_MODE_KEY: cp.MODE_ALL, cp.TRAIN_ALL_PLAN_KEY: raw}
        self.assertEqual(cp.training_all_targets_from_config(config), (A, B))
        for bad in ((), 'not json', '[{"target":"%s","energy":30}]' % A,
                    '[{"target":"%s","runs":2}]' % A, '[{"target":"不存在"}]'):
            config = {cp.TRAIN_MODE_KEY: cp.MODE_ALL, cp.TRAIN_ALL_PLAN_KEY: bad}
            self.assertFalse(cp.training_plan(config).ok)
        self.assertFalse(cp.training_plan(all_config((A, A))).ok)
        self.assertFalse(cp.training_plan(all_config(('重案回顾',))).ok)

    def test_all_without_energy_only_shows_rule_not_invented_amounts(self):
        plan = cp.training_plan(all_config((A, B)))
        self.assertTrue(plan.ok, plan.error)
        self.assertEqual(plan.allocations, ())
        self.assertIn('进入历练时读取实际精力', plan.text)
        self.assertIn('按每场 30 计算', plan.text)
        self.assertIn('向下取整', plan.text)
        self.assertIn('轮流', plan.text)


class Weekly(unittest.TestCase):
    def cfg(self, mode, first, second, legacy='[]'):
        return {cp.WEEK_MODE_KEY: mode, cp.WEEK_COUNT_KEYS['永恒与瞬息']: first,
                cp.WEEK_COUNT_KEYS['告别与焚毁']: second, cp.WEEK_COUNT_PLAN_KEY: legacy}

    def test_count_and_all_both_use_direct_counters_and_fixed_fee(self):
        for mode in (cp.MODE_COUNT, cp.MODE_ALL):
            plan = cp.weekly_plan(self.cfg(mode, 1, 2))
            self.assertTrue(plan.ok, plan.error)
            self.assertEqual(plan.allocations, (('永恒与瞬息', 1), ('告别与焚毁', 2)))
            self.assertIn('每次固定 60 精力', plan.text)
            self.assertIn('最多消耗 180 精力', plan.text)
            self.assertIn('永恒与瞬息 ×1 次（最多 60 精力）', plan.text)
            self.assertIn('告别与焚毁 ×2 次（最多 120 精力）', plan.text)

    def test_total_cap_three_for_both_modes(self):
        for mode in (cp.MODE_COUNT, cp.MODE_ALL):
            plan = cp.weekly_plan(self.cfg(mode, 2, 2))
            self.assertFalse(plan.ok)
            self.assertIn('上限为 3 次', plan.error)
            self.assertIn('当前合计填写 4 次', plan.error)
            self.assertTrue(cp.weekly_plan(self.cfg(mode, 3, 0)).ok)
            self.assertTrue(cp.weekly_plan(self.cfg(mode, 1, 2)).ok)

    def test_zero_rows_and_out_of_range_invalid(self):
        for first, second in ((0, 0), (-1, 1), (4, 0), (1, 4), (1.5, 1), ('1', 1), (True, 1), (None, 1)):
            for mode in (cp.MODE_COUNT, cp.MODE_ALL):
                self.assertFalse(cp.weekly_plan(self.cfg(mode, first, second)).ok, (mode, first, second))

    def test_unknown_legacy_entries_rejected_and_never_add_extra_dungeon(self):
        for legacy in ('not json', '[{"target":"不存在","count":1}]',
                       '[{"target":"永恒与瞬息","count":0}]',
                       '[{"target":"永恒与瞬息","count":4}]',
                       '[{"target":"永恒与瞬息","count":1},{"target":"永恒与瞬息","count":2}]',
                       '[{"target":"永恒与瞬息","count":1,"extra":1}]'):
            self.assertFalse(cp.weekly_plan(self.cfg(cp.MODE_COUNT, 0, 0, legacy)).ok, legacy)

    def test_count_legacy_rows_are_read_only_compatibility(self):
        legacy = cp.weekly_count_to_config((('永恒与瞬息', 2),))
        plan = cp.weekly_plan(self.cfg(cp.MODE_COUNT, 0, 0, legacy))
        self.assertTrue(plan.ok, plan.error)
        self.assertEqual(plan.allocations, (('永恒与瞬息', 2),))
        self.assertEqual(cp.weekly_count_entries_from_config({cp.WEEK_COUNT_PLAN_KEY: legacy}),
                         (('永恒与瞬息', 2),))
        self.assertEqual(cp.weekly_count_entries_from_config({cp.WEEK_COUNT_PLAN_KEY: '[]'}), ())

    def test_new_weekly_modes_never_authorize_input(self):
        config = self.cfg(cp.MODE_ALL, 1, 2)
        self.assertTrue(cp.weekly_plan(config).ok)
        reason = cp.execution_reason_for_weekly(config)
        self.assertIn('尚未接入执行器', reason)
        self.assertIn('未发送任何输入', reason)


if __name__ == '__main__':
    unittest.main()
