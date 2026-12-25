"""精力消耗设置的纯规划测试：不发输入、不调用 OCR、不把试算当实耗。"""
import json
import unittest

from src.daily_flow import consumption_plan as cp
from src.daily_flow.modules import weekly_review
from src.daily_flow.modules import daily_training, energy_refill, training_run as tr
from src.daily_flow.modules.training_run import DOUBLE, SINGLE


D0, D1 = weekly_review.DUNGEONS[:2]
T0, T1, T2 = '凶手的执意', '资金筹集', '实战锻炼'


def train_count(entries=((T0, 90), (T1, 60)), rate=cp.RATE_AUTO):
    return {cp.TRAIN_MODE_KEY: cp.MODE_COUNT, cp.RATE_KEY: rate,
            cp.TRAIN_COUNT_PLAN_KEY: cp.training_count_to_config(entries),
            cp.TRAIN_ALL_PLAN_KEY: '[]'}


def train_all(targets=(T0, T1, T2)):
    return {cp.TRAIN_MODE_KEY: cp.MODE_ALL, cp.RATE_KEY: cp.RATE_AUTO,
            cp.TRAIN_COUNT_PLAN_KEY: '[]', cp.TRAIN_ALL_PLAN_KEY: cp.training_all_to_config(targets)}


def week_count(target=D1, count=2):
    return {cp.WEEK_MODE_KEY: cp.MODE_COUNT,
            cp.WEEK_COUNT_PLAN_KEY: json.dumps([{'target': target, 'count': count}], ensure_ascii=False),
            cp.WEEK_COUNT_KEYS[D0]: 0, cp.WEEK_COUNT_KEYS[D1]: 0}


def week_all(d0=0, d1=0):
    return {cp.WEEK_MODE_KEY: cp.MODE_ALL, cp.WEEK_COUNT_PLAN_KEY: '[]',
            cp.WEEK_COUNT_KEYS[D0]: d0, cp.WEEK_COUNT_KEYS[D1]: d1}


class TrainingPlanTests(unittest.TestCase):
    def test_none_never_authorizes(self):
        for config in ({}, {cp.TRAIN_MODE_KEY: cp.MODE_NONE, cp.TRAIN_COUNT_PLAN_KEY: '[]'}):
            self.assertFalse(cp.training_plan(config).ok)
            self.assertIsNotNone(cp.execution_reason_for_training(config))

    def test_count_and_all_have_bounded_executors(self):
        self.assertTrue(cp.training_plan(train_count()).ok)
        self.assertIsNone(cp.execution_reason_for_training(train_count()))
        self.assertTrue(cp.training_plan(train_all()).ok)
        self.assertIsNone(cp.execution_reason_for_training(train_all()))

    def test_all_mode_round_robin_spreads_remainder_across_first_round(self):
        # 全部消耗：先算单倍等效次数=精力//30，再平分给副本；每副本奇数份=整数次双倍+1次单倍。
        self.assertEqual(cp.training_auto_charges(102), (60, 30))
        self.assertEqual(cp.training_auto_charges(95), (60, 30))
        self.assertEqual(cp.training_auto_charges(179), (60, 60, 30))
        self.assertEqual(cp.split_training_runs((T0, T1), 95), ((T0, 2), (T1, 1)))
        self.assertEqual(cp.round_robin_training_runs((T0, T1), 95), (T0, T1, T0))
        self.assertEqual(cp.round_robin_training_runs((T0, T1), 102), (T0, T1, T0))
        self.assertEqual(cp.round_robin_training_runs((T0, T1), 170), (T0, T1, T0, T1, T0))
        self.assertEqual(cp.round_robin_training_runs((T0, T1), 179), (T0, T1, T0, T1, T0))
        self.assertEqual(cp.round_robin_training_runs((T0, T1), 88), (T0, T1))
        self.assertEqual(cp.round_robin_training_runs((T0, T1), 25), ())
        # 一键日常「全部消耗」按副本连续成组：同组走结算页「再来一次」，
        # 只有换副本才回列表；170 精力→5份，A得3份→双倍+单倍(2场)，B得2份→双倍(1场)。
        self.assertEqual(cp.grouped_training_runs((T0, T1), 170), (T0, T0, T1))
        self.assertEqual(cp.grouped_training_runs((T0, T1), 95), (T0, T1))
        self.assertEqual(cp.grouped_training_runs((T0, T1), 65), (T0, T1))
        self.assertEqual(cp.grouped_training_runs((T0, T1), 179), (T0, T0, T1))
        self.assertEqual(cp.grouped_training_runs((T0, T1), 25), ())

    def test_count_mode_supports_multiple_categories_targets_and_budgets(self):
        config = train_count(((T0, 90), (T1, 60)))
        self.assertEqual(cp.training_count_entries_from_config(config), ((T0, 90), (T1, 60)))
        plan = cp.training_plan(config)
        self.assertTrue(plan.ok)
        self.assertIn('次数消耗 · 2 个副本 · 预计 150 精力', plan.title)
        self.assertIn('1. 手法积累 · 凶手的执意：预计 90 精力 → 双倍 1 场 + 单倍 1 场', plan.text)
        self.assertIn('2. 日常筹备 · 资金筹集：预计 60 精力 → 双倍 1 场', plan.text)
        self.assertIn('合计 2 个副本，预计消耗 150 精力、共 3 场', plan.text)
        self.assertIn('逐场结算为准', plan.text)
        self.assertEqual(plan.allocations, ((T0, 2), (T1, 1)))

    def test_count_mode_rate_rules_apply_to_each_row(self):
        entries = ((T0, 120), (T1, 30))
        single = cp.training_plan(train_count(entries, SINGLE))
        self.assertTrue(single.ok)
        self.assertEqual(single.allocations, ((T0, 4), (T1, 1)))
        self.assertIn('双倍', cp.training_plan(train_count(((T0, 120),), DOUBLE)).text)
        bad = cp.training_plan(train_count(((T0, 60), (T1, 30)), DOUBLE))
        self.assertFalse(bad.ok)
        self.assertIn(T1, bad.error)
        self.assertIn('60 的倍数', bad.error)
        self.assertFalse(cp.training_plan(train_count(rate='三倍')).ok)

    def test_count_mode_validates_each_energy_and_target(self):
        for entries in ((), ((T0, 0),), ((T0, 45),), ((T0, 75),), ((T0, 9991),),
                        ((T0, 30), (T0, 60)), (('不存在', 30),), (('永恒与瞬息', 30),),
                        ((T0, True),), ((T0, '60'),)):
            with self.subTest(entries=entries):
                # 串行化器拒绝把 bool/字符串当预算；原始损坏配置也必须被读取校验拦住。
                if entries and type(entries[0][1]) is not int:
                    config = {cp.TRAIN_MODE_KEY: cp.MODE_COUNT, cp.RATE_KEY: cp.RATE_AUTO,
                              cp.TRAIN_ALL_PLAN_KEY: '[]',
                              cp.TRAIN_COUNT_PLAN_KEY: json.dumps([{'target': t, 'energy': e} for t, e in entries],
                                                                 ensure_ascii=False)}
                else:
                    config = train_count(entries)
                self.assertFalse(cp.training_plan(config).ok)
        config = train_count()
        self.assertFalse(cp.training_plan({**config, cp.TRAIN_COUNT_PLAN_KEY: '不是JSON'}).ok)
        self.assertFalse(cp.training_plan({**config, cp.TRAIN_COUNT_PLAN_KEY: '[{"target":"%s","count":2}]' % T0}).ok)

    def test_all_mode_only_stores_category_dungeon_choices(self):
        config = train_all((T0, T1))
        self.assertEqual(cp.training_all_targets_from_config(config), (T0, T1))
        plan = cp.training_plan(config)
        self.assertTrue(plan.ok)
        self.assertEqual(plan.allocations, ())  # 尚未提供实际精力时不编造场数。
        self.assertIn('全部消耗 · 已选 2 个副本', plan.title)
        self.assertIn(f'1. 手法积累 · {T0}', plan.text)
        self.assertIn(f'2. 日常筹备 · {T1}', plan.text)
        self.assertIn('每30精力记1次', plan.text)
        self.assertIn('偶数 n → 领 n/2 次双倍', plan.text)
        self.assertIn('奇数 n → 领 (n-1)/2 次双倍 + 1 次单倍', plan.text)
        self.assertIn('尽量平分', plan.text)
        self.assertNotIn('当前精力', plan.text)
        self.assertNotIn('×', plan.text)
        self.assertEqual(config[cp.TRAIN_ALL_PLAN_KEY], '[{"target":"凶手的执意"},{"target":"资金筹集"}]')

    def test_all_mode_divides_all_actual_energy_by_thirty_then_splits_evenly(self):
        config = train_all((T0, T1, T2))
        plan = cp.training_plan(config, energy=210)
        self.assertTrue(plan.ok)
        self.assertEqual(plan.allocations, ((T0, 2), (T1, 1), (T2, 1)))
        self.assertIn('当前精力 210 → 4 场', plan.title)
        self.assertIn(f'1. 手法积累 · {T0} ×2 场', plan.text)
        self.assertIn(f'2. 日常筹备 · {T1} ×1 场', plan.text)
        self.assertIn(f'3. 日常筹备 · {T2} ×1 场', plan.text)
        self.assertIn('前 1 个副本各 3 份，其余各 2 份', plan.text)
        self.assertIn(f'{T0} ×2 场（1 次双倍 + 1 次单倍）', plan.text)
        self.assertIn(f'{T1} ×1 场（1 次双倍）', plan.text)
        self.assertIn('逐场结算', plan.text)

    def test_all_mode_remainders_and_extra_runs_follow_declared_rule(self):
        config = train_all((T0, T1, T2))
        self.assertEqual(cp.training_plan(config, energy=180).allocations, ((T0, 1), (T1, 1), (T2, 1)))
        self.assertEqual(cp.training_plan(config, energy=65).allocations, ((T0, 1), (T1, 1), (T2, 0)))
        plan = cp.training_plan(config, energy=95)
        self.assertEqual(plan.allocations, ((T0, 1), (T1, 1), (T2, 1)))
        self.assertIn('当前精力 95 → 3 场', plan.title)
        self.assertIn('不足 30 的 5 精力不计', plan.text)
        low = cp.training_plan(config, energy=29)
        self.assertTrue(low.ok)
        self.assertEqual(low.text.count(' 0 场'), 4)  # 标题与三行副本明细
        self.assertIn('不足 30，本次不执行任何场次', low.text)
        self.assertEqual(cp.training_plan(train_all((T1, T2)), energy=185).allocations, ((T1, 2), (T2, 2)))

    def test_all_mode_rejects_bad_config_and_bad_runtime_energy(self):
        one = cp.training_plan(train_all((T0,)))
        self.assertTrue(one.ok)
        self.assertEqual(one.allocations, ())
        self.assertEqual(cp.training_plan(train_all((T0,)), energy=61).allocations, ((T0, 1),))
        for targets in ((), (T0, T0), ('不存在',), ('永恒与瞬息',)):
            with self.subTest(targets=targets):
                self.assertFalse(cp.training_plan(train_all(targets)).ok)
        config = train_all((T0,))
        self.assertFalse(cp.training_plan(config, energy=-1).ok)
        self.assertFalse(cp.training_plan(config, energy='120').ok)
        self.assertFalse(cp.training_plan(config, energy=True).ok)
        self.assertFalse(cp.training_plan({**config, cp.TRAIN_ALL_PLAN_KEY: '[{"target":"%s","count":3}]' % T0}).ok)
        self.assertFalse(cp.training_plan({**config, cp.TRAIN_ALL_PLAN_KEY: '{"target":"x"}'}).ok)
        old_only = {cp.TRAIN_MODE_KEY: cp.MODE_ALL, cp.LEGACY_TRAIN_PLAN_KEY: '[{"target":"%s","count":2}]' % T0}
        self.assertFalse(cp.training_plan(old_only).ok)

    def test_pure_allocator_refuses_empty_duplicates_and_negative_energy(self):
        for targets, energy in (([], 120), ((T0, T0), 120), ((T0,), -1), ((T0,), '60')):
            with self.assertRaises(ValueError):
                cp.split_training_runs(targets, energy)


class WeeklyPlanTests(unittest.TestCase):
    def test_none_is_blocked_and_valid_modes_execute_through_bounded_runner(self):
        self.assertFalse(cp.weekly_plan({cp.WEEK_MODE_KEY: cp.MODE_NONE}).ok)
        self.assertTrue(cp.execution_reason_for_weekly({cp.WEEK_MODE_KEY: cp.MODE_NONE}))
        self.assertIsNone(cp.execution_reason_for_weekly(week_all(d0=1)))
        self.assertIsNone(cp.execution_reason_for_weekly(week_count(D1, 2)))
        self.assertTrue(cp.execution_reason_for_weekly(week_count(D0, 0)))
        self.assertTrue(cp.execution_reason_for_weekly(week_all(d0=4)))

    def test_count_uses_selected_dungeons_and_explicit_counts(self):
        plan = cp.weekly_plan(week_count(D1, 2))
        self.assertTrue(plan.ok)
        self.assertIn(f'次数消耗 · 1 个周本 · 共 2 次 · 最多 120 精力', plan.title)
        self.assertIn(f'1. {D1} ×2 次（最多 120 精力）', plan.text)
        self.assertNotIn(D0, plan.text)
        self.assertIn('不自动增加次数或改打未选择的周本', plan.text)
        self.assertEqual(plan.allocations, ((D1, 2),))
        both = cp.weekly_plan({**week_count(D0, 1), cp.WEEK_COUNT_PLAN_KEY:
                               cp.weekly_count_to_config(((D0, 1), (D1, 1)))})
        self.assertTrue(both.ok)
        self.assertEqual(both.allocations, ((D0, 1), (D1, 1)))
        self.assertIn('共 2 次 · 最多 120 精力', both.title)
        self.assertIn(f'1. {D0} ×1 次', both.text)
        self.assertIn(f'2. {D1} ×1 次', both.text)
        self.assertEqual(cp.weekly_count_entries_from_config({cp.WEEK_COUNT_PLAN_KEY:
                         cp.weekly_count_to_config(((D0, 1), (D1, 1)))}), ((D0, 1), (D1, 1)))

    def test_count_rejects_empty_invalid_duplicate_or_legacy_budget(self):
        for config in ({cp.WEEK_MODE_KEY: cp.MODE_COUNT},
                       week_count('不存在', 1), week_count(D0, 0), week_count(D0, -1),
                       week_count(D0, cp.WEEKLY_MAX_COUNT + 1), week_count(D0, True),
                       week_count(D0, '2'),
                       {cp.WEEK_MODE_KEY: cp.MODE_COUNT, cp.WEEK_COUNT_PLAN_KEY:
                        json.dumps([{'target': D0, 'count': 1}, {'target': D0, 'count': 1}])},
                       {cp.WEEK_MODE_KEY: cp.MODE_COUNT, cp.WEEK_COUNT_PLAN_KEY:
                        json.dumps([{'target': D0, 'count': 1, 'extra': 2}])}):
            with self.subTest(config=config):
                self.assertFalse(cp.weekly_plan(config).ok)
        with self.assertRaises(ValueError):
            cp.weekly_count_to_config(((D0, True),))
        old_budget = {cp.WEEK_MODE_KEY: cp.MODE_COUNT, cp.LEGACY_WEEK_EXPECTED_KEY: 180}
        self.assertFalse(cp.weekly_plan(old_budget).ok)
        self.assertIsNone(cp.execution_reason_for_weekly(week_count(D0, 1)))

    def test_all_reads_two_direct_count_fields_without_json(self):
        plan = cp.weekly_plan(week_all(d0=2, d1=1))
        self.assertTrue(plan.ok)
        self.assertIn(f'{D0}：2 次（最多 120 精力）', plan.text)
        self.assertIn(f'{D1}：1 次（最多 60 精力）', plan.text)
        self.assertIn('合计 3 次', plan.text)
        self.assertIn('180', plan.text)
        self.assertIn('不自行把次数加到另一个周本', plan.text)
        self.assertEqual(plan.allocations, ((D0, 2), (D1, 1)))

    def test_all_accepts_zero_for_one_dungeon_but_not_both_or_overflow(self):
        only_second = cp.weekly_plan(week_all(d0=0, d1=2))
        self.assertTrue(only_second.ok)
        self.assertIn(f'{D0}：0 次', only_second.text)
        self.assertIn(f'{D1}：2 次', only_second.text)
        self.assertTrue(cp.weekly_plan(week_all(d0=3, d1=0)).ok)
        self.assertFalse(cp.weekly_plan(week_all()).ok)
        for invalid in (-1, cp.WEEKLY_MAX_COUNT + 1, '2', True):
            with self.subTest(invalid=invalid):
                self.assertFalse(cp.weekly_plan({**week_all(d0=1), cp.WEEK_COUNT_KEYS[D0]: invalid}).ok)
        for d0, d1 in ((3, 1), (2, 2)):
            with self.subTest(d0=d0, d1=d1):
                plan = cp.weekly_plan(week_all(d0=d0, d1=d1))
                self.assertFalse(plan.ok)
                self.assertIn('每周可收取次数上限为 3 次', plan.error)
                self.assertIn(f'当前合计填写 {d0 + d1} 次', plan.error)

    def test_weekly_total_three_is_enforced_in_both_modes_and_not_per_dungeon(self):
        self.assertEqual(cp.WEEKLY_MAX_COUNT, 3)
        for d0, d1 in ((3, 1), (2, 2)):
            with self.subTest(d0=d0, d1=d1):
                direct = {cp.WEEK_MODE_KEY: cp.MODE_COUNT,
                          cp.WEEK_COUNT_KEYS[D0]: d0, cp.WEEK_COUNT_KEYS[D1]: d1}
                legacy = {cp.WEEK_MODE_KEY: cp.MODE_COUNT, cp.WEEK_COUNT_PLAN_KEY:
                          cp.weekly_count_to_config(((D0, d0), (D1, d1)))}
                for config in (direct, legacy):
                    plan = cp.weekly_plan(config)
                    self.assertFalse(plan.ok)
                    self.assertIn('合计填写 4 次', plan.error)
        for d0, d1 in ((3, 0), (0, 3), (2, 1)):
            config = {cp.WEEK_MODE_KEY: cp.MODE_COUNT,
                      cp.WEEK_COUNT_KEYS[D0]: d0, cp.WEEK_COUNT_KEYS[D1]: d1}
            plan = cp.weekly_plan(config)
            self.assertTrue(plan.ok, plan.error)
            self.assertIn(f'共 {d0 + d1} 次', plan.title)


class NewSettingsIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from tests.test_task_settings import make
            cls.task = make('DailyUnifiedTask')
            cls.weekly = make('WeeklyReviewTask')
        except Exception as error:  # 默认解释器没有 OK 运行环境时跳过集成层。
            raise unittest.SkipTest(str(error))

    def test_daily_exposes_multi_target_editors_for_both_modes(self):
        cfg = self.task.config_type
        default = self.task.default_config
        self.assertEqual(cfg['自动历练']['sub_configs'][True], [cp.TRAIN_MODE_KEY])
        mode = cfg[cp.TRAIN_MODE_KEY]['sub_configs']
        self.assertEqual(mode[cp.MODE_COUNT], [cp.EDIT_TRAIN_PLAN_KEY, cp.RATE_KEY, energy_refill.LIMIT,
                                               cp.TRAIN_PREVIEW_KEY])
        self.assertEqual(mode[cp.MODE_ALL], [cp.EDIT_TRAIN_PLAN_KEY, cp.TRAIN_PREVIEW_KEY])
        self.assertEqual(default[cp.TRAIN_MODE_KEY], cp.MODE_NONE)
        self.assertEqual(default[cp.TRAIN_COUNT_PLAN_KEY], '[]')
        self.assertEqual(default[cp.TRAIN_ALL_PLAN_KEY], '[]')
        self.assertTrue(cfg[cp.TRAIN_COUNT_PLAN_KEY].get('hidden'))
        self.assertTrue(cfg[cp.TRAIN_ALL_PLAN_KEY].get('hidden'))
        for old in (cp.LEGACY_EXPECTED_KEY, cp.LEGACY_TRAIN_PLAN_KEY, '编辑历练刷取清单'):
            self.assertNotIn(old, cfg)
            self.assertNotIn(old, default)

    def test_weekly_both_modes_keep_two_direct_inline_fields_without_dialog(self):
        for task in (self.task, self.weekly):
            with self.subTest(task=type(task).__name__):
                cfg, default = task.config_type, task.default_config
                self.assertEqual(default[cp.WEEK_MODE_KEY], cp.MODE_NONE)
                self.assertNotIn(cp.WEEK_COUNT_PLAN_KEY, default)
                self.assertNotIn(cp.WEEK_COUNT_TARGET_KEY, default)
                self.assertNotIn(cp.WEEK_COUNT_VALUE_KEY, default)
                self.assertNotIn(cp.WEEK_COUNT_PLAN_KEY, cfg)
                self.assertNotIn(cp.WEEK_COUNT_EDIT_KEY, cfg)
                self.assertEqual([default[k] for k in cp.WEEK_COUNT_KEYS.values()], [0, 0])
                self.assertEqual(cfg[cp.WEEK_MODE_KEY]['sub_configs'], {
                    cp.MODE_COUNT: [*cp.WEEK_COUNT_KEYS.values(), cp.WEEK_PREVIEW_KEY],
                    cp.MODE_ALL: [*cp.WEEK_COUNT_KEYS.values(), cp.WEEK_PREVIEW_KEY]})
                for old in ('重案回顾副本', cp.LEGACY_WEEK_EXPECTED_KEY, cp.WEEK_COUNT_TARGET_KEY,
                            cp.WEEK_COUNT_VALUE_KEY, '分配方式', '编辑刷取清单',
                            '_周本刷取清单', '允许消耗精力领奖', '编辑周本清单'):
                    self.assertNotIn(old, cfg)
                    self.assertNotIn(old, default)

    def test_old_weekly_prototype_list_migrates_to_two_fields(self):
        raw = {cp.LEGACY_PLAN_KEY: '[{"dungeon":"%s","count":2},{"dungeon":"%s","count":1}]' % (D0, D1),
               '分配方式': 'x'}
        cfg = {cp.LEGACY_PLAN_KEY: raw[cp.LEGACY_PLAN_KEY], '分配方式': 'x'}
        notes = cp.migrate_plan_keys(raw, cfg)
        self.assertEqual(cfg[cp.WEEK_COUNT_KEYS[D0]], 2)
        self.assertEqual(cfg[cp.WEEK_COUNT_KEYS[D1]], 1)
        self.assertNotIn(cp.LEGACY_PLAN_KEY, raw)
        self.assertNotIn('分配方式', raw)
        self.assertTrue(notes)

    def test_old_flat_training_and_weekly_budget_are_discarded_not_reused(self):
        raw = {cp.TRAIN_MODE_KEY: cp.MODE_COUNT, cp.LEGACY_EXPECTED_KEY: 120, cp.RATE_KEY: SINGLE,
               cp.LEGACY_TRAIN_PLAN_KEY: '[{"target":"%s","count":2}]' % T0,
               cp.WEEK_MODE_KEY: cp.MODE_COUNT, cp.LEGACY_WEEK_EXPECTED_KEY: 180}
        cfg = dict(raw)
        notes = cp.migrate_plan_keys(raw, cfg)
        self.assertEqual(cfg[cp.TRAIN_MODE_KEY], cp.MODE_NONE)
        self.assertEqual(cfg[cp.WEEK_MODE_KEY], cp.MODE_NONE)
        self.assertEqual(cfg[cp.RATE_KEY], SINGLE)
        for old in (cp.LEGACY_EXPECTED_KEY, cp.LEGACY_TRAIN_PLAN_KEY, cp.LEGACY_WEEK_EXPECTED_KEY):
            self.assertNotIn(old, raw)
            self.assertNotIn(old, cfg)
        self.assertGreaterEqual(len(notes), 2)

    def test_new_schema_survives_migration(self):
        raw = {**train_count(((T0, 120), (T1, 60))), **week_count(D1, 2)}
        cfg = dict(raw)
        cp.migrate_plan_keys(raw, cfg)
        self.assertEqual(cp.training_count_entries_from_config(cfg), ((T0, 120), (T1, 60)))
        self.assertEqual(cp.weekly_plan(cfg).allocations, ((D1, 2),))

    def test_daily_build_names_new_modes_and_builds_executors(self):
        task = self.task
        task.info_set = lambda *a, **k: None
        for extras, expected in ((train_count(((T0, 120), (T1, 60))), daily_training.DailyTrainingCount),
                                 (train_all((T0, T1)), daily_training.DailyTrainingAll)):
            task.config = {**task.default_config, '自动历练': True, '自动战斗': True,
                           '自动重案回顾': False, **extras}
            modules = task.build_modules()
            training = [m for m in modules if m.module_id == 'training']
            self.assertEqual(len(training), 1)
            self.assertIsInstance(training[0], expected)
            self.assertFalse(task._build_skips)

    def test_old_authorization_default_cannot_run(self):
        task = self.weekly
        task.config = dict(task.default_config)
        task.info_set = lambda *a, **k: None
        self.assertEqual(task.build_modules(), [])
        self.assertTrue(task._build_skips)
        self.assertIn('未选择', task._build_skips[0].note)

    def test_data_only_no_old_single_claim_is_started(self):
        self.assertEqual(cp.weekly_plan({}).ok, False)
        self.assertEqual(len(cp.MODES), 3)


if __name__ == '__main__':
    unittest.main()
