"""#142 手动任务的设置：首屏常用项、默认收起的高级设置、默认值与旧配置迁移。

离屏界面测试用 OK 原生的 ConfigForm（需 PySide6 与 ok-script），不连接游戏、不发输入。
"""
import importlib
import importlib.util
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

try:
    from src import task_settings
except ImportError:  # 负对照：旧版没有共用设置组件，用例应在断言处失败
    task_settings = None

ADVANCED = '高级设置'
AUTO = '自动历练'

try:
    from src.daily_flow.modules import bounty, combat, street_hunt, training_options, training_run as tr
    from src.daily_flow.modules.training_goal import GOAL, ONLY
except ModuleNotFoundError as error:
    if error.name != 'numpy':
        raise
    tr = None

HAS_OK = tr is not None and importlib.util.find_spec('ok') is not None
HAS_QT = HAS_OK and importlib.util.find_spec('PySide6') is not None
OLD_DODGE = 'Shift 闪避（需本地预警模板）'


def settings():
    assert task_settings is not None, '缺少共用设置组件 src.task_settings'
    return task_settings


def migrate(raw, config):
    function = getattr(tr, 'migrate_daily', None)
    assert function is not None, '缺少一键日常旧场数迁移'
    return function(raw, config)


def make(name):
    """真实 OK BaseTask 上构造任务；执行器只给日志需要的属性。"""
    from src.tasks.ActivityTask import CoffeeTask, VineTask
    from src.tasks.BountyTask import BountyTask
    from src.tasks.CombatTask import CombatTask
    from src.tasks.DailyUnifiedTask import DailyUnifiedTask
    from src.tasks.HotelTask import HotelTask
    from src.tasks.StreetHuntTask import StreetHuntTask
    from src.tasks.TrainingTask import TrainingTask
    from src.tasks.WeeklyReviewTask import WeeklyReviewTask
    cls = {'DailyUnifiedTask': DailyUnifiedTask, 'CombatTask': CombatTask, 'TrainingTask': TrainingTask,
           'WeeklyReviewTask': WeeklyReviewTask, 'CoffeeTask': CoffeeTask, 'VineTask': VineTask,
           'HotelTask': HotelTask, 'BountyTask': BountyTask, 'StreetHuntTask': StreetHuntTask}[name]
    return cls(executor=SimpleNamespace(scene=None), app=None)


ORDER = ('DailyUnifiedTask', 'CombatTask', 'WeeklyReviewTask', 'TrainingTask', 'CoffeeTask', 'VineTask', 'HotelTask',
         'BountyTask', 'StreetHuntTask')


def first_screen():
    """卡片表格的「首屏常用设置」，展开前可见（子项按当前值另行显示）。"""
    hotel = __import__('src.daily_flow.modules.hotel_difficulty', fromlist=['MODE']).MODE
    return {
        'DailyUnifiedTask': ['城市地产', '地产协助', '邮件', '自动战斗', '城中漫游/足迹', '侦探行令', '每日送礼'],
        'CombatTask': [combat.ATTACK, combat.OPTIONAL['parry'], combat.OPTIONAL['dodge']],
        'WeeklyReviewTask': ['周本精力消耗', '重案回顾阶段'],
        'TrainingTask': [tr.TARGET, GOAL, tr.ALLOW, tr.RATE, tr.energy_refill.LIMIT],
        'CoffeeTask': ['领取次数', '通关后进入下一关'],
        'VineTask': ['领取次数'],
        'HotelTask': [hotel, '旅馆自动选人', '旅馆选牌策略'],
        'BountyTask': [bounty.LIMIT, bounty.WAIT, bounty.SKIP],
        'StreetHuntTask': [street_hunt.LIMIT, street_hunt.CLAIMS, street_hunt.WHERE],
    }


@unittest.skipUnless(HAS_OK, '需要 NumPy 与 ok-script')
class LayoutTests(unittest.TestCase):
    def test_seven_tasks_put_common_settings_first_and_fold_the_rest(self):
        expected = first_screen()
        for name in ORDER:
            with self.subTest(task=name):
                task = make(name)
                keys = [k for k in task.default_config if not k.startswith('_')]
                common = expected[name]
                self.assertEqual(keys[:len(common)+1], [*common, ADVANCED])
                self.assertIs(task.default_config[ADVANCED], False)
                folded = task.config_type[ADVANCED]['sub_configs'][True]
                self.assertEqual(tuple(folded), getattr(task, 'advanced_keys', ()))
                nested = {k for spec in task.config_type.values() if isinstance(spec, dict)
                          for ks in (spec.get('sub_configs') or {}).values() for k in ks}
                # 每个可见项要么在首屏，要么在高级设置，要么是某项的子项。
                for key in keys:
                    self.assertTrue(key in common or key == ADVANCED or key in folded or key in nested, key)
                self.assertFalse(set(common) & set(folded))

    def test_table_items_land_in_advanced(self):
        vine_plan = __import__('src.daily_flow.modules.vine_plan', fromlist=['POLICY_OPTION'])
        must = {
            'DailyUnifiedTask': ['保存执行报告', '总超时（秒）', '周本耗尽记录'],
            'CombatTask': [combat.LOCK_ONCE, combat.SINGLE, '大招 Q', '技能 E', '总超时（秒）'],
            'TrainingTask': [combat.ATTACK, combat.FINISH, tr.RUNS, tr.BUDGET, tr.RESERVE, '启用历练队列', '历练队列', '总超时（秒）'],
            'CoffeeTask': ['当前关为末关', '总超时（秒）'],
            'VineTask': [vine_plan.POLICY_OPTION, '使用秘密线索升级牌型', 'E_s 自动出售知情者换卡',
                         '通关后切换下一位已解锁角色', '胜利领奖后继续下一关', '失败重挑战次数', '当前关为末关',
                         '总超时（秒）'],
            'HotelTask': ['旅馆目标阵容', '旅馆偏好属性', '旅馆流派偏好', '选人后自动登记', '旅馆智能选卡',
                          '优先牌名', combat.ATTACK, combat.OPTIONAL['parry'], combat.HOTEL_DODGE, '总超时（秒）'],
        }
        for name, keys in must.items():
            with self.subTest(task=name):
                task = make(name)
                for key in keys:
                    self.assertIn(key, getattr(task, 'advanced_keys', ()))
        # 一键日常：自动战斗 →（自动重案回顾、自动历练 → 精力消耗方式 → 多选方案、战斗设置）
        daily = make('DailyUnifiedTask')
        self.assertEqual(daily.config_type.get(AUTO, {}).get('sub_configs'),
                         {True: ['历练精力消耗']})
        self.assertEqual(daily.config_type['历练精力消耗']['sub_configs'],
                         {'次数消耗': ['设置历练目标', '领取倍率', tr.energy_refill.LIMIT, '查看历练试算'],
                          '全部消耗': ['设置历练目标', '查看历练试算']})
        self.assertNotIn(tr.TARGET, daily.default_config)
        self.assertNotIn(tr.TARGET, daily.config_type)
        self.assertEqual(daily.config_type['自动战斗']['sub_configs'],
                         {True: ['自动重案回顾', AUTO, '战斗设置']})
        self.assertEqual(daily.config_type['战斗设置']['sub_configs'],
                         {True: [combat.ATTACK, combat.OPTIONAL['parry'], combat.OPTIONAL['dodge'], combat.FINISH]})
        self.assertEqual(daily.config_type[ADVANCED]['sub_configs'],
                         {True: ['保存执行报告', '总超时（秒）', '周本耗尽记录']})
        # 独立入口保持 v0.36 原有设置（自动历练 → 分类 → 副本；场数/预算/预留/队列在高级设置）。
        training = make('TrainingTask')
        self.assertNotIn(training_options.AUTO, training.config_type)
        self.assertNotIn(training_options.AUTO, training.default_config)
        self.assertEqual(training.config_type[tr.TARGET]['sub_configs'],
                         {group: [group] for group in training_options.GROUPS})

    def test_texts_are_one_line_and_keep_required_notes(self):
        texts = {}
        for name in ORDER:
            task = make(name)
            texts[name] = task
            self.assertLessEqual(len(task.description), 50, task.description)
            self.assertIn('F10', task.description)
            self.assertNotIn('\n', task.description)
            self.assertTrue(getattr(task, 'instructions', None))
            shown = {k: v for k, v in task.config_description.items() if k in task.default_config}
            for key, text in shown.items():
                self.assertNotIn('\n', text, key)
                self.assertLessEqual(len(text), 36, (name, key, text))
            everything = ' '.join([*task.default_config, *shown.values(), *getattr(task, 'config_tooltip', {}).values(),
                                   task.description, getattr(task, 'instructions', None) or ''])
            self.assertNotIn('需本地预警模板', everything)
            self.assertNotIn('单场测试', task.name)
            self.assertNotIn('最高已解锁）', task.name)
        self.assertEqual([texts[n].name for n in ORDER],
                         ['一键日常', '自动战斗', '自动重案回顾', '自动历练', '咖啡工坊', '红藤秘弈',
                          '希尔伯特旅馆（实验）', '自动悬赏', '自动刷狼人（实验）'])
        coffee, vine = texts['CoffeeTask'], texts['VineTask']
        self.assertEqual(coffee.config_description['领取次数'], '0 不领奖，每次领取按关卡消耗 4～20 点行程。')
        self.assertEqual(vine.config_description['领取次数'], '0 不领奖，每次领取消耗 5 点行程。')
        self.assertIn('不可撤销', vine.config_description['E_s 自动出售知情者换卡'])
        self.assertIn('不刷新', vine.config_description['使用秘密线索升级牌型'])
        self.assertIn('未选择', texts['DailyUnifiedTask'].config_description['自动历练'])
        # 独立入口保留 v0.36 的逐次消费授权：默认关闭、文案说明不消耗精力。
        self.assertIn('不消耗精力', texts['TrainingTask'].config_description[tr.ALLOW])
        self.assertIn('消耗', getattr(texts['TrainingTask'], 'config_tooltip', {}).get(tr.ALLOW, ''))

    def test_card_defaults_for_new_configs(self):
        vine = __import__('src.daily_flow.modules.vine', fromlist=['RETRY_OPTION'])
        daily = make('DailyUnifiedTask').default_config
        for key in (AUTO, '自动重案回顾'):
            self.assertIs(daily.get(key), False, key)
        self.assertNotIn(tr.ALLOW, daily)
        for key in ('城市地产', '邮件', '自动战斗', '战斗设置', '城中漫游/足迹', '侦探行令', '保存执行报告'):
            self.assertIs(daily[key], True)
        self.assertIs(daily['地产协助'], False)
        self.assertEqual(daily['总超时（秒）'], 600)
        self.assertEqual(daily[tr.RATE], '自动选择')
        for key in (tr.BUDGET, tr.RESERVE):
            self.assertNotIn(key, daily)
        self.assertEqual((daily['历练精力消耗'], daily['周本精力消耗']), ('未选择', '未选择'))
        self.assertNotIn(tr.RUNS, daily)
        for name in ('DailyUnifiedTask', 'CombatTask', 'TrainingTask', 'HotelTask'):
            config = make(name).default_config
            dodge = combat.HOTEL_DODGE if name == 'HotelTask' else combat.OPTIONAL['dodge']
            for key in (combat.ATTACK, combat.OPTIONAL['parry'], dodge):
                self.assertIs(config[key], True, (name, key))
            for key in (combat.LOCK_ONCE, combat.SINGLE, '大招 Q', '技能 E'):
                self.assertIs(config.get(key, False), False, (name, key))
        training = make('TrainingTask').default_config
        self.assertIs(training[tr.ALLOW], False)
        self.assertEqual((training[tr.RUNS], training[tr.BUDGET], training['启用历练队列']), (1, 0, False))
        self.assertEqual(training[tr.RATE], tr.SINGLE)
        self.assertEqual(training[tr.energy_refill.LIMIT], 0)
        for name in ('CoffeeTask', 'VineTask'):
            config = make(name).default_config
            self.assertEqual(config['领取次数'], 0)
            self.assertIs(config['通关后进入下一关'], True)
        self.assertEqual(make('StreetHuntTask').default_config['领取次数'], 0)
        config = make('VineTask').default_config
        self.assertEqual(config['红藤出牌策略'], '上游新策略 E_s')
        for key in ('使用秘密线索升级牌型', 'E_s 自动出售知情者换卡', '通关后切换下一位已解锁角色', '胜利领奖后继续下一关'):
            self.assertIs(config[key], True)
        self.assertEqual((config[vine.RETRY_OPTION], config['当前关为末关'], config['末关额外次数']), (3, False, 0))
        hotel = make('HotelTask').default_config
        self.assertEqual((hotel['旅馆自动选人'], hotel['旅馆智能选卡']), (False, True))

    def test_arrange_rejects_unclassified_or_duplicated_keys(self):
        def task():
            return SimpleNamespace(default_config={'a': 1, 'b': 2, 'c': 3, '_x': 0},
                                   config_type={'a': {'sub_configs': {1: ['c']}}}, config_description={})
        with self.assertRaisesRegex(ValueError, '未归类'):
            settings().arrange(task(), ['a'], [])
        with self.assertRaisesRegex(ValueError, '重复'):
            settings().arrange(task(), ['a', 'b'], ['b'])
        with self.assertRaisesRegex(ValueError, '子项'):
            settings().arrange(task(), ['a', 'c'], ['b'])
        one = task()
        settings().arrange(one, ['b'], ['a'])
        self.assertEqual(list(one.default_config), ['b', ADVANCED, 'a', 'c', '_x'])


class DailyMigrationTableTests(unittest.TestCase):
    """旧一键日常的场数折算进预算：同倍率下最多场数和精力都不超过旧版，旧预算 0 不解释为不限量。"""

    @unittest.skipIf(tr is None, '需要 NumPy')
    def test_documented_rows(self):
        base = {tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE, tr.ALLOW: True}
        rows = (  # 旧场数、旧预算、倍率 -> 新预算、授权
            (3, 180, tr.SINGLE, 90, True), (3, 180, tr.DOUBLE, 180, True), (1, 0, tr.SINGLE, 0, True),
            (1, 0, tr.DOUBLE, 0, True), (3, 0, tr.SINGLE, 0, False), (8, 480, tr.SINGLE, 240, True),
            (8, 480, tr.DOUBLE, 480, True), (3, 100, tr.DOUBLE, 60, True), (2, 20, tr.SINGLE, 20, True),
            (9, 180, tr.SINGLE, 180, False), (3, 500, tr.SINGLE, 500, False), (True, 180, tr.SINGLE, 180, False),
            (3, 180, '旧倍率', 90, True), (None, 180, tr.SINGLE, 180, False), (None, None, tr.DOUBLE, 180, False),
            (3.0, 180, tr.SINGLE, 90, True))
        for runs, budget, rate, new_budget, allow in rows:
            with self.subTest(runs=runs, budget=budget, rate=rate):
                # None 表示缺这个键。缺场数键的文件不按旧版折算（可能是手工删了开关的新文件），只关闭历练和授权。
                raw = {**base, tr.RATE: rate, **({} if runs is None else {tr.RUNS: runs}),
                       **({} if budget is None else {tr.BUDGET: budget})}
                config = {k: v for k, v in raw.items() if k != tr.RUNS}
                config.setdefault(tr.BUDGET, 180)  # 与 OK 加载结果一致
                self.assertTrue(migrate(raw, config))
                self.assertEqual((config[tr.BUDGET], config[AUTO], config[tr.ALLOW]),
                                 (new_budget, allow, False))
        # 已迁移（带「自动历练」键）的文件不再改动，即使还残留场数键。
        for raw in ({**base, AUTO: True, tr.BUDGET: 300},
                    {**base, AUTO: False, tr.RUNS: 1, tr.BUDGET: 300}):
            config = {**base, tr.BUDGET: 300}
            self.assertEqual(migrate(raw, config), [])
            self.assertEqual(config, {**base, tr.BUDGET: 300})

    @unittest.skipIf(tr is None, '需要 NumPy')
    def test_daily_spending_requires_new_plan_or_official_rate(self):
        """自动倍率逐场按余额选来自新消耗计划；旧字典仍按官方 v0.0.37 的倍率/预算规则。"""
        from src.daily_flow import consumption_plan as cp
        # 旧字典缺倍率：官方语义没有「按余额自动选倍率」，不承诺也不授权消费。
        self.assertIsNone(tr.cost(SimpleNamespace(config={})))
        old = {tr.ALLOW: True, tr.RATE: tr.SINGLE, tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE, tr.BUDGET: 180}
        self.assertEqual(tr.estimate({**old, tr.RATE: None}, daily=True).reason, '领取倍率无效，请重新选择')
        # 旧字典官方配置：单倍 30、预算 180 → 最多 6 场（官方规则）。
        policy = tr.RunPolicy.read(SimpleNamespace(config=old), daily=True)
        self.assertEqual((policy.cost, policy.reserve, policy.runs, policy.verify_each), (30, 0, 6, True))
        plan = tr.estimate(old, daily=True)
        self.assertEqual((plan.rate, plan.cost, plan.max_runs, plan.max_energy), (tr.SINGLE, 30, 6, 180))
        self.assertIn('预算 180 · 本轮预计最多 6 场、180 精力', plan.text())
        # 新消耗计划（全部消耗）：运行前只展示实读精力后的平分与奇偶折算规则，不承诺场数，也不设单倍扣费兜底。
        new = {cp.TRAIN_MODE_KEY: cp.MODE_ALL, cp.TRAIN_ALL_PLAN_KEY: cp.training_all_to_config((tr.EXERCISE,))}
        self.assertEqual(tr.cost(SimpleNamespace(config=new)), 30)
        policy = tr.RunPolicy.read(SimpleNamespace(config=new), daily=True)
        self.assertEqual((policy.cost, policy.reserve, policy.runs, policy.verify_each),
                         (30, 0, tr.AUTO_DAILY_RUNS, True))
        plan = tr.estimate(new, daily=True)
        self.assertTrue(plan.reason)
        self.assertEqual((plan.max_runs, plan.max_energy), (0, 0))
        self.assertIn('全部消耗 · 已选 1 个副本', plan.text())
        self.assertIn('进入历练、开始任务时读取当时实际精力', plan.text())
        self.assertIn('当前仅展示分配规则', plan.text())


@unittest.skipUnless(HAS_OK, '需要 NumPy 与 ok-script')
class SavedConfigTests(unittest.TestCase):
    """用 OK 真实的 Config 和任务的 load_config：迁移、保存、重启、重置。"""

    def setUp(self):
        from ok.util.config import Config
        self.folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(Config, 'config_folder', self.folder))
        # 旧版上限 1 场 30 精力。放在 setUp：缺 NumPy 时 tr 为 None，类定义阶段不能取其属性。
        self.OLD_SINGLE = {tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE, tr.ALLOW: True, tr.RATE: tr.SINGLE,
                           tr.RUNS: 1, tr.BUDGET: 180}

    def path(self, name):
        return Path(self.folder, f'{name}.json')

    def write(self, name, saved):
        self.path(name).write_text(json.dumps(saved, ensure_ascii=False), encoding='utf-8')

    def load(self, name):
        task = make(name)
        task.load_config()
        return task

    def daily_cap(self, config):
        plan = tr.estimate(dict(config, **{AUTO: True}), daily=True)
        return plan.max_runs, plan.max_energy

    def test_interrupted_migration_never_widens_on_restart(self):
        # 迁移中断后重启：旧预算键会被清理，不会把旧的 180 当成新规则的上限。
        import src.tasks.DailyUnifiedTask as module
        self.write('DailyUnifiedTask', self.OLD_SINGLE)
        task = make('DailyUnifiedTask')
        with patch.object(module, 'migrate_config', side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            task.load_config()
        config = self.load('DailyUnifiedTask').config
        self.assertEqual((config.get(AUTO), config.get(tr.ALLOW, False)), (True, False))
        self.assertEqual(config[tr.RATE], '自动选择')
        for key in (tr.BUDGET, tr.RESERVE, tr.RUNS):
            self.assertNotIn(key, config)

    def test_migration_error_turns_spending_off(self):
        import src.tasks.DailyUnifiedTask as module
        self.write('DailyUnifiedTask', self.OLD_SINGLE)
        with patch.object(module, 'migrate_config', side_effect=RuntimeError('迁移出错')):
            config = self.load('DailyUnifiedTask').config
        self.assertIs(config.get(tr.ALLOW, False), False)
        on_disk = json.loads(self.path('DailyUnifiedTask').read_text(encoding='utf-8'))
        self.assertIs(on_disk.get(tr.ALLOW, False), False)
        config = self.load('DailyUnifiedTask').config  # 重启后再迁移也不会重新打开授权
        self.assertIs(config.get(tr.ALLOW, False), False)

    def test_old_off_config_with_saved_exercise_needs_new_authorisation(self):
        # 审查 S2：旧版「不刷」但下面还存着副本和授权，迁移后开关关闭且授权关闭。
        self.write('DailyUnifiedTask', dict(self.OLD_SINGLE, **{tr.TARGET: tr.OFF, tr.RUNS: 3}))
        config = self.load('DailyUnifiedTask').config
        self.assertEqual((config.get(AUTO), config.get(tr.ALLOW, False)), (False, False))
        # 审查用例 C：手工删掉开关键后重启，迁移不会打开历练或授权。
        on_disk = json.loads(self.path('DailyUnifiedTask').read_text(encoding='utf-8'))
        del on_disk[AUTO]
        on_disk[tr.ALLOW] = True
        self.write('DailyUnifiedTask', on_disk)
        config = self.load('DailyUnifiedTask').config
        self.assertIs(config.get(AUTO), False)
        self.assertIs(config.get(tr.ALLOW, False), False)
        self.assertEqual(training_options.selected(config, daily=True), training_options.OFF)

    def test_advanced_switch_never_reaches_disk(self):
        # 审查用例 A：展开后再改别的设置，文件里也没有「高级设置」。
        for name in ORDER:
            with self.subTest(task=name):
                task = self.load(name)
                self.assertNotIn(ADVANCED, json.loads(self.path(name).read_text(encoding='utf-8')))  # 新建时
                keys = list(task.config)
                self.assertEqual(keys, [k for k in task.default_config])  # 顺序与首屏一致
                dict.__setitem__(task.config, ADVANCED, True)
                task.config['总超时（秒）'] = task.config['总超时（秒）'] + 1
                on_disk = json.loads(self.path(name).read_text(encoding='utf-8'))
                self.assertNotIn(ADVANCED, on_disk)
                self.assertEqual(on_disk['总超时（秒）'], task.config['总超时（秒）'])
                task.config.reset_to_default()
                self.assertIs(task.config.get(ADVANCED), False)
                self.assertNotIn(ADVANCED, json.loads(self.path(name).read_text(encoding='utf-8')))
                self.assertIs(self.load(name).config.get(ADVANCED), False)

    def test_new_config_uses_defaults_and_starts_collapsed(self):
        for name in ORDER:
            with self.subTest(task=name):
                task = self.load(name)
                self.assertEqual(dict(task.config), task.default_config)
                self.assertTrue(self.path(name).exists())

    def test_hotel_difficulty_default_and_saved_choices(self):
        self.assertEqual(self.load('HotelTask').config['旅馆难度'], '最低')
        for mode in ('最低', '最高', '最高-X', '难度 IV'):
            self.write('HotelTask', {'旅馆难度': mode, 'X（降低档数）': 3})
            task = self.load('HotelTask')
            self.assertIn(mode, task.config_type['旅馆难度']['options'])
            self.assertEqual((task.config['旅馆难度'], task.config['X（降低档数）']), (mode, 3))

    def test_hotel_free_rewards_default_on_and_keep_saved_off(self):
        key = '领取旅馆免费奖励'
        self.write('HotelTask', {'刷取次数': 2})
        task = self.load('HotelTask')
        self.assertIs(task.config[key], True)
        self.assertIn(key, task.advanced_keys)
        task.config[key] = False
        self.assertIs(self.load('HotelTask').config[key], False)

    def test_vine_total_limit_default_and_saved_values(self):
        """#178：只有红藤新配置用 7200 秒；OK 保留文件里类型相符的旧值，900 秒不会被改写。"""
        key = '总超时（秒）'
        self.assertEqual(self.load('VineTask').config[key], 7200)
        self.assertEqual(self.load('CoffeeTask').config[key], 1800)
        self.assertEqual(json.loads(self.path('VineTask').read_text(encoding='utf-8'))[key], 7200)
        old = {k: v for k, v in make('VineTask').default_config.items() if k != ADVANCED}
        for saved, expected in ((900, 900), (1200, 1200), (60, 60), (None, 7200)):
            with self.subTest(saved=saved):
                self.write('VineTask', {**{k: v for k, v in old.items() if k != key},
                                        **({} if saved is None else {key: saved})})
                for _ in range(2):  # 再次启动仍不变
                    self.assertEqual(self.load('VineTask').config[key], expected)
                    self.assertEqual(json.loads(self.path('VineTask').read_text(encoding='utf-8'))[key], expected)
        self.write('VineTask', {**old, key: 900})
        task = self.load('VineTask')
        self.assertIn('7200', task.config_description[key])
        self.assertIn('旧版默认是 900 秒', task.config_tooltip[key])
        self.assertIn(f"可调大到 {task.config_type[key]['max']} 秒", task.config_tooltip[key])
        task.config.reset_to_default()  # 用户主动重置才换成新默认
        self.assertEqual(self.load('VineTask').config[key], 7200)

    def test_real_ok_executor_keeps_the_game_open_after_an_early_stop(self):
        """#178：用 OK 真实的 TaskExecutor.execute 跑一次任务，看它是否按「完成后退出」关闭游戏。"""
        from unittest.mock import MagicMock
        import ok.task.TaskExecutor as module
        # 从实例取父类再替换：别的测试会重新导入任务模块，按模块名替换可能换到旧的那份。
        executor_class = getattr(module, 'TaskExecutor', module)
        module = importlib.import_module(executor_class.__module__)
        for cut_short, closed in ((True, 0), (False, 1)):
            with self.subTest(cut_short=cut_short):
                task = self.load('VineTask')
                task.exit_after_task, task.disable = True, lambda: None
                fake = MagicMock(paused=False, _exclusive_owner=None, _last_frame_time=float('inf'))
                fake.exit_event.is_set.side_effect = [False, True]
                fake._pop_job.return_value = None
                fake.next_task.return_value = (task, False, False)
                with patch('ok.og', SimpleNamespace(global_config=SimpleNamespace(get_config=lambda name: {}))), \
                        patch.object(type(task).__bases__[0], 'run', lambda self: setattr(self, 'vine_cut_short', cut_short)), \
                        patch.object(module, 'communicate', MagicMock()), patch.object(module, 'alert_info', MagicMock()), \
                        patch.object(module, 'prevent_sleeping', MagicMock()), \
                        patch.object(module, 'time', SimpleNamespace(time=lambda: 0., sleep=lambda seconds: None)):
                    executor_class.execute(fake)
                self.assertEqual(fake.device_manager.stop_hwnd.call_count, closed)

    def test_vine_run_hints_at_a_saved_old_limit_without_changing_it(self):
        for saved, hinted in ((900, True), (1200, False), (7200, False)):
            with self.subTest(saved):
                self.write('VineTask', {'总超时（秒）': saved})
                task = self.load('VineTask')
                shown = {}
                task.info_set = shown.__setitem__
                with patch('ok.og', SimpleNamespace(global_config=SimpleNamespace(get_config=lambda name: {}))), \
                        patch.object(type(task).__bases__[0], 'run', lambda self: None):
                    task.run()
                self.assertEqual('高级设置 → 总超时（秒）' in shown.get('总超时提示', ''), hinted)
                self.assertEqual(task.config['总超时（秒）'], saved)
                self.assertEqual(json.loads(self.path('VineTask').read_text(encoding='utf-8'))['总超时（秒）'], saved)

    def test_old_daily_config_migrates_once_and_keeps_switches_off(self):
        saved = {tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE, tr.ALLOW: True, tr.RATE: tr.SINGLE,
                 tr.RUNS: 3, tr.BUDGET: 180, tr.RESERVE: 30, combat.OPTIONAL['parry']: False,
                 '侦探行令': False, '邮件': False, combat.ATTACK: True, '保存执行报告': True}
        self.write('DailyUnifiedTask', saved)
        task = self.load('DailyUnifiedTask')
        config = task.config
        self.assertIs(config.get(AUTO), True)
        self.assertEqual(config['历练精力消耗'], '未选择')
        self.assertNotIn('预计消耗', config)
        self.assertNotIn('编辑历练刷取清单', config)
        self.assertEqual(config['_历练次数消耗清单'], '[]')
        self.assertEqual(config['_历练全部消耗清单'], '[]')
        self.assertIs(config.get(tr.ALLOW, False), False)  # 旧授权已退役，新周本方式默认未选择
        self.assertEqual(config['周本精力消耗'], '未选择')
        self.assertEqual(config[tr.RATE], '自动选择')
        for key in (tr.BUDGET, tr.RESERVE, tr.RUNS):
            self.assertNotIn(key, config)
        for key in (combat.OPTIONAL['parry'], '侦探行令', '邮件'):
            self.assertIs(config[key], False, key)  # 用户已关的开关保持关闭
        self.assertIs(config[combat.OPTIONAL['dodge']], True)  # 缺失字段补新默认
        self.assertTrue(getattr(task, 'migration_notes', None))
        on_disk = json.loads(self.path('DailyUnifiedTask').read_text(encoding='utf-8'))
        self.assertEqual(on_disk[tr.RATE], '自动选择')
        for key in (tr.BUDGET, tr.RESERVE, tr.RUNS):
            self.assertNotIn(key, on_disk)
        # 重启：已迁移的文件不再变化。
        before = self.path('DailyUnifiedTask').read_bytes()
        again = self.load('DailyUnifiedTask')
        self.assertEqual(dict(again.config), dict(config))
        self.assertFalse(getattr(again, 'migration_notes', None))
        self.assertEqual(self.path('DailyUnifiedTask').read_bytes(), before)
        plan = tr.estimate(dict(again.config), daily=True)
        self.assertEqual((plan.rate, plan.max_runs, plan.max_energy), (None, 0, 0))
        self.assertIn('未选择精力消耗方式', plan.reason)
        # 保存：改普通字段后重启仍是新值。
        again.config['总超时（秒）'] = 123
        self.assertEqual(self.load('DailyUnifiedTask').config['总超时（秒）'], 123)
        # 重置：回到卡片默认值。
        again.config.reset_to_default()
        reset = self.load('DailyUnifiedTask').config
        self.assertEqual(dict(reset), again.default_config)
        self.assertIs(reset.get(AUTO), False)

    def test_old_daily_off_choice_and_invalid_budget(self):
        self.write('DailyUnifiedTask', {tr.TARGET: tr.OFF, tr.ALLOW: True, tr.RUNS: 3, tr.BUDGET: 0})
        config = self.load('DailyUnifiedTask').config
        self.assertIs(config.get(AUTO), False)
        self.assertNotIn(tr.TARGET, config)
        self.assertNotIn('日常筹备', config)
        self.assertIs(config.get(tr.ALLOW, False), False)  # 旧版多场预算 0 不入场，迁移后需重新授权
        self.assertEqual(tr.estimate(dict(config, **{AUTO: True}), daily=True).max_energy, 0)

    def test_old_dodge_key_value_moves_to_new_key(self):
        for name in ('CombatTask', 'TrainingTask'):
            for saved in (False, True):
                with self.subTest(task=name, saved=saved):
                    self.write(name, {OLD_DODGE: saved, combat.OPTIONAL['parry']: False, combat.ATTACK: False})
                    config = self.load(name).config
                    self.assertIs(config[combat.OPTIONAL['dodge']], saved)
                    self.assertIs(config[combat.OPTIONAL['parry']], False)
                    self.assertIs(config[combat.ATTACK], False)
                    self.assertNotIn(OLD_DODGE, json.loads(self.path(name).read_text(encoding='utf-8')))

    def test_saved_expanded_state_is_collapsed_in_memory_on_restart(self):
        self.write('CoffeeTask', {ADVANCED: True, '领取次数': 2})
        task = self.load('CoffeeTask')
        self.assertIs(task.config.get(ADVANCED), False)
        self.assertEqual(task.config['领取次数'], 2)


@unittest.skipUnless(HAS_QT, '离屏界面测试需要 PySide6 与 ok-script')
class OffscreenFormTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])
        cls.installed = bool(task_settings and task_settings.install())

    def setUp(self):
        from ok.util.config import Config
        self.folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(Config, 'config_folder', self.folder))

    def form(self, name, saved=None):
        from ok.ui.qt.tasks.config_form import ConfigForm
        if saved is not None:
            Path(self.folder, f'{name}.json').write_text(json.dumps(saved, ensure_ascii=False), encoding='utf-8')
        task = make(name)
        task.load_config()
        form = ConfigForm(task, task.config, task.default_config, task.config_description, task.config_type)
        self.addCleanup(form.deleteLater)
        form.resize(900, 1400)
        form.show()
        self.app.processEvents()
        return task, form

    def visible(self, form):
        self.app.processEvents()
        return [key for key, widget in form.config_widget_by_key.items() if not widget.isHidden()]

    def test_installed_once(self):
        self.assertTrue(self.installed)
        self.assertTrue(settings().install())

    def test_collapsed_by_default_and_toggle_does_not_touch_saved_config(self):
        expected = first_screen()
        for name in ORDER:
            with self.subTest(task=name):
                task, form = self.form(name)
                shown = self.visible(form)
                nested = {k for spec in task.config_type.values() if isinstance(spec, dict)
                          for ks in (spec.get('sub_configs') or {}).values() for k in ks}
                self.assertEqual([k for k in shown if k not in expected[name] and k not in nested], [ADVANCED])
                self.assertFalse(set(getattr(task, 'advanced_keys', ())) & set(shown))
                row = form.config_widget_by_key[ADVANCED]
                self.assertTrue(row.title_label.text().endswith('▸'))
                self.assertIn('不改变', row.toolTip())
                path = Path(self.folder, f'{name}.json')
                before, values = path.read_bytes(), dict(task.config)
                row.switch_button.setChecked(True)
                opened = self.visible(form)
                self.assertEqual(path.read_bytes(), before)  # 展开不写文件
                for key in getattr(task, 'advanced_keys', ()):
                    self.assertIn(key, opened)
                self.assertTrue(row.title_label.text().endswith('▾'))
                row.switch_button.setChecked(False)
                self.assertEqual(self.visible(form), shown)
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual({k: v for k, v in task.config.items() if k != ADVANCED},
                                 {k: v for k, v in values.items() if k != ADVANCED})
                # 重置后仍是收起状态。
                row.switch_button.setChecked(True)
                task.config.reset_to_default()
                form.update_config()
                self.assertEqual(self.visible(form), shown)
                self.assertTrue(row.title_label.text().endswith('▸'))

    def test_hotel_offset_only_for_highest_minus(self):
        task, form = self.form('HotelTask')
        combo = form.config_widget_by_key['旅馆难度'].combo_box
        options = ['最低', '难度 I', '难度 II', '难度 III', '难度 IV', '难度 V', '最高', '最高-X']
        self.assertEqual(task.config_type['旅馆难度']['options'], options)
        for index in reversed(range(len(options))):
            combo.setCurrentIndex(index)
            self.assertEqual('X（降低档数）' in self.visible(form), options[index] == '最高-X')
            self.assertEqual(task.config['旅馆难度'], options[index])

    def test_tooltips_reach_rows(self):
        task, form = self.form('VineTask')
        row = form.config_widget_by_key['E_s 自动出售知情者换卡']
        self.assertIn('仅 E_s', row.toolTip())
        task, form = self.form('TrainingTask')
        self.assertIn('同一提示只响应一次', form.config_widget_by_key[combat.OPTIONAL['parry']].toolTip())

    def test_daily_switch_reveals_two_level_dropdowns(self):
        task, form = self.form('DailyUnifiedTask')
        hidden = {tr.TARGET, tr.ALLOW, *training_options.GROUPS}
        shown = self.visible(form)
        self.assertFalse(hidden & set(shown))
        # 「自动战斗」默认启用，所以它的分组项默认就可见。
        for key in (AUTO, '自动重案回顾', '战斗设置', combat.ATTACK, combat.OPTIONAL['parry'],
                    combat.OPTIONAL['dodge']):
            self.assertIn(key, shown)
        self.assertNotIn(tr.TARGET, shown)
        self.assertLess(shown.index('自动重案回顾'), shown.index('战斗设置'))
        self.assertLess(shown.index('自动重案回顾'), shown.index(AUTO))
        self.assertLess(shown.index(AUTO), shown.index('战斗设置'))
        self.assertLess(shown.index('战斗设置'), shown.index(combat.ATTACK))
        form.config_widget_by_key[AUTO].switch_button.setChecked(True)
        shown = self.visible(form)
        self.assertIn('历练精力消耗', shown)
        self.assertNotIn(tr.TARGET, shown)
        self.assertNotIn(tr.ALLOW, shown)
        mode = form.config_widget_by_key['历练精力消耗'].combo_box
        mode.setCurrentIndex(mode.findText('次数消耗'))
        shown = self.visible(form)
        self.assertIn('设置历练目标', shown)
        self.assertIn('领取倍率', shown)
        self.assertIn('查看历练试算', shown)
        self.assertNotIn(tr.TARGET, shown)
        self.assertFalse({tr.TARGET, tr.ALLOW, *training_options.GROUPS} & set(shown))
        mode.setCurrentIndex(mode.findText('全部消耗'))
        shown = self.visible(form)
        self.assertIn('设置历练目标', shown)
        self.assertIn('查看历练试算', shown)
        self.assertNotIn('领取倍率', shown)
        self.assertFalse({tr.TARGET, tr.ALLOW, *training_options.GROUPS} & set(shown))
        saved = json.loads(Path(self.folder, 'DailyUnifiedTask.json').read_text(encoding='utf-8'))
        self.assertEqual((saved[AUTO], saved['历练精力消耗']), (True, '全部消耗'))
        self.assertNotIn(tr.TARGET, saved)
        form.config_widget_by_key[AUTO].switch_button.setChecked(False)
        self.assertFalse(hidden & set(self.visible(form)))
        self.assertEqual(training_options.selected(task.config, daily=True), training_options.OFF)
        form.config_widget_by_key['自动战斗'].switch_button.setChecked(False)
        off = self.visible(form)
        self.assertFalse({AUTO, '自动重案回顾', '战斗设置', combat.ATTACK, combat.OPTIONAL['parry'],
                          combat.OPTIONAL['dodge']} & set(off))
        self.assertIn('城市地产', off)
        self.assertIn('高级设置', off)
        self.assertEqual(training_options.selected(task.config, daily=True), training_options.OFF)

    def test_standalone_training_shows_two_level_dropdowns_without_scrolling_past_combat(self):
        task, form = self.form('TrainingTask')
        shown = self.visible(form)
        self.assertEqual(shown[:8], [tr.TARGET, training_options.DEFAULT_GROUP, GOAL, ONLY, tr.ALLOW, tr.RATE,
                                     tr.energy_refill.LIMIT, ADVANCED])
        self.assertEqual((task.config[GOAL], task.config[ONLY]), (True, False))
        self.assertNotIn(combat.ATTACK, shown)

    def test_weekly_task_and_nested_rows_have_distinct_indentation(self):
        task, form = self.form('DailyUnifiedTask')
        form.config_widget_by_key['自动重案回顾'].switch_button.setChecked(True)
        self.app.processEvents()
        # 顶层分组、分组下的条目、条目的子项，三个层级逐级缩进，不是共用同一个缩进。
        self.assertEqual(settings().config_depth(task.config_type, '自动战斗'), 0)
        self.assertEqual(settings().config_depth(task.config_type, '自动重案回顾'), 1)
        self.assertEqual(settings().config_depth(task.config_type, '自动历练'), 1)
        self.assertEqual(settings().config_depth(task.config_type, '战斗设置'), 1)
        self.assertEqual(settings().config_depth(task.config_type, '设置历练目标'), 3)
        self.assertEqual(settings().config_depth(task.config_type, '周本精力消耗'), 2)
        self.assertEqual(settings().config_depth(task.config_type, combat.ATTACK), 2)
        margins = {key: form.config_widget_by_key[key]._row_layout.contentsMargins().left()
                   for key in ('自动战斗', '自动重案回顾', '自动历练', '战斗设置', '设置历练目标',
                               '周本精力消耗', combat.ATTACK)}
        self.assertLess(margins['自动战斗'], margins['自动重案回顾'])
        self.assertEqual(margins['自动重案回顾'], margins['自动历练'])
        self.assertEqual(margins['自动重案回顾'], margins['战斗设置'])
        self.assertLess(margins['自动重案回顾'], margins['周本精力消耗'])
        self.assertEqual(margins['周本精力消耗'], margins[combat.ATTACK])
        self.assertLess(margins['自动重案回顾'], margins[combat.ATTACK])
        self.assertLess(margins['战斗设置'], margins[combat.ATTACK])
        self.assertLess(shown_index(self.visible(form), '自动重案回顾'), shown_index(self.visible(form), AUTO))

    def test_weekly_standalone_task_shows_common_settings_before_advanced(self):
        task, form = self.form('WeeklyReviewTask')
        shown = self.visible(form)
        self.assertEqual(shown[:3], ['周本精力消耗', '重案回顾阶段', ADVANCED])
        self.assertNotIn('重案回顾副本', task.config_type)
        self.assertNotIn('重案回顾副本', task.default_config)
        self.assertNotIn(tr.ALLOW, shown)
        self.assertEqual(task.config_type['重案回顾阶段']['options'],
                         ['最高已解锁', '一阶', '二阶', '三阶', '四阶', '五阶', '六阶'])


def shown_index(values, key):
    return values.index(key)


if __name__ == '__main__':
    unittest.main()
