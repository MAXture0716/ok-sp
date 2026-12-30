"""一键日常的卡片和总行共用同一轮结果。"""
from itertools import count
from datetime import datetime, timedelta
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src.daily_flow import consumption_plan as cp, daily_order, plain
from src.daily_flow.contracts import ModuleResult, ModuleStatus
from src.daily_flow.report import DailyReport

TRAIN, WEEK = cp.AUTO, '自动重案回顾'
FIRST, SECOND = cp.WEEK_COUNT_KEYS.values()


class Choices(unittest.TestCase):
    def test_native_config_can_refuse_a_write(self):
        class RefuseMode(dict):
            def __setitem__(self, key, value):
                if key != cp.TRAIN_MODE_KEY:
                    super().__setitem__(key, value)

        original = {FIRST: 1, cp.TRAIN_MODE_KEY: cp.MODE_ALL, cp.ALLOW: False}
        task = SimpleNamespace(config=RefuseMode(original))
        plain.answer(task, WEEK, None)
        self.assertEqual(task.config, original)
        plain.answer(task, TRAIN, 'own')
        self.assertEqual(task.config, original)

    def test_both_orders_even_before_ticking(self):
        for train in (False, True):
            for week in (False, True):
                for choice, mode in [('all', cp.MODE_ALL), ('own', cp.MODE_COUNT)]:
                    original = {TRAIN: train, WEEK: week, cp.GOAL: True, cp.ALLOW: False,
                                cp.TRAIN_MODE_KEY: cp.MODE_ALL, cp.WEEK_MODE_KEY: cp.MODE_NONE,
                                FIRST: 2, SECOND: 1, '邮件': True, cp.BUDGET: 90}
                    task = SimpleNamespace(config=original.copy())
                    self.assertEqual(plain.missing(task, WEEK), '选打几次')
                    plain.answer(task, WEEK, None)
                    weekly = {**original, cp.ALLOW: True, cp.TRAIN_MODE_KEY: cp.MODE_NONE,
                              cp.WEEK_MODE_KEY: cp.MODE_ALL}
                    self.assertEqual(task.config, weekly)
                    self.assertFalse(cp.training_plan(task.config).ok)
                    self.assertEqual(plain.missing(task, TRAIN), '选花多少精力')
                    self.assertEqual(plain.summary(task, WEEK), '一周打 3 次')
                    plain.answer(task, TRAIN, choice)
                    both = {**weekly, cp.TRAIN_MODE_KEY: mode}
                    self.assertEqual(task.config, both)
                    self.assertEqual(plain.missing(task, TRAIN), '' if choice == 'all' else '选打哪个副本')

                    task.config = original.copy()
                    plain.answer(task, TRAIN, choice)
                    self.assertEqual(task.config, {**original, cp.TRAIN_MODE_KEY: mode, cp.ALLOW: True})
                    self.assertFalse(cp.weekly_plan(task.config).ok)
                    plain.answer(task, WEEK, None)
                    self.assertEqual(task.config, both)

    def test_invalid_counts_and_unrelated_answers_do_nothing(self):
        for one, two in [(0, 0), (1, 3), (True, 0), (-1, 2), ('1', 0)]:
            original = {FIRST: one, SECOND: two, cp.ALLOW: False}
            task = SimpleNamespace(config=original.copy())
            for key, choice in [(WEEK, None), (TRAIN, None), ('邮件', 'all')]:
                plain.answer(task, key, choice)
                self.assertEqual(task.config, original)
            self.assertEqual(plain.missing(task, WEEK), '选打几次')

    def test_plans(self):
        a, b = cp.TRAIN_TARGETS[:2]
        c = {TRAIN: True, cp.GOAL: True, cp.TRAIN_MODE_KEY: cp.MODE_ALL}
        task = SimpleNamespace(config=c)
        self.assertEqual(plain.summary(task, TRAIN), '还差一步：选花多少精力')
        plain.answer(task, TRAIN, 'all')
        self.assertEqual(plain.summary(task, TRAIN), '全部花完，按培养目标打')
        c[cp.GOAL] = False
        self.assertEqual(plain.missing(task, TRAIN), '选打哪个副本')
        c[cp.TRAIN_ALL_PLAN_KEY] = cp.training_all_to_config([a, b])
        self.assertEqual(plain.summary(task, TRAIN), '全部花完，打 2 个副本')
        plain.answer(task, TRAIN, 'own')
        c[cp.TRAIN_COUNT_PLAN_KEY] = cp.training_count_to_config([(a, 120), (b, 60)])
        self.assertEqual(plain.summary(task, TRAIN), '2 个副本，共 180 精力')
        c[cp.GOAL] = True
        c[cp.TRAIN_COUNT_PLAN_KEY] = cp.training_count_to_config([(a, 120)])
        self.assertEqual(plain.summary(task, TRAIN), '按培养目标，花 120 精力')
        self.assertEqual(plain.summary(task, '邮件'), '')
        self.assertEqual(plain.missing(task, '邮件'), '')

    def test_legacy_and_damaged(self):
        group, names = cp.TRAINING_GROUPS[0]
        c = {TRAIN: True, cp.TARGET: group, group: names[0], cp.RATE: cp.SINGLE,
             cp.BUDGET: 90, cp.ALLOW: True}
        task = SimpleNamespace(config=c)
        for mode in (None, cp.MODE_LEGACY, cp.MODE_ALL):
            if mode:
                c[cp.TRAIN_MODE_KEY] = mode
            self.assertEqual(plain.summary(task, TRAIN), '最多 3 场，90 精力')
        for mode, key in [(cp.MODE_ALL, cp.TRAIN_ALL_PLAN_KEY), (cp.MODE_COUNT, cp.TRAIN_COUNT_PLAN_KEY)]:
            c.update({cp.TRAIN_MODE_KEY: mode, key: '[{'})
            self.assertEqual(plain.missing(task, TRAIN), '选打哪个副本')
        c.update({cp.WEEK_MODE_KEY: cp.MODE_COUNT, cp.WEEK_COUNT_PLAN_KEY: [None]})
        self.assertEqual(plain.summary(task, WEEK), '还差一步：选打几次')


def run_task(*results):
    report = DailyReport.create()
    report.modules.extend(results)
    report.finish('completed')
    return SimpleNamespace(daily_report=report, daily_now=None, daily_round=daily_order.Round(),
                           running=False, config={})


class Results(unittest.TestCase):
    def test_advice_only_on_gold(self):
        retry = '再按一次「运行」就行，做好的会自己跳过。'
        check = '去游戏里看一眼有没有到账。'
        for module, status, expected in [
            ('mail', 'failed', retry), ('gift', 'unconfirmed', retry),
            ('training', 'not_returned', retry), ('mail', 'uncertain', check),
            ('estate', 'skipped_pending', check), ('mail', 'completed', ''),
            ('training', 'not_authorized', ''), ('training', 'partial', ''),
            ('gift', 'skipped_no_work', ''),
            ('mail', 'pending', '前面有一项停住了，没轮到它。再按一次「运行」。'),
        ]:
            task = run_task(ModuleResult(module, ModuleStatus(status)))
            text = plain.advice(task, daily_order.KEYS[module])
            self.assertEqual(text, expected)
            self.assertLessEqual(len(text), 48)
            self.assertNotRegex(text, r'核验|授权|帧|页面|证据|模块|[./\\]')
        task = run_task(ModuleResult('roam', ModuleStatus.PARTIAL, note='足迹 40，距 100 档还差 60'))
        key = daily_order.KEYS['roam']
        self.assertEqual(plain.advice(task, key), '剩下的要自己在游戏里做，或者打开下面的自动补满。')
        task.config['足迹自动补满'] = True
        self.assertEqual(plain.advice(task, key), '剩下的要自己在游戏里做。')

    def test_notes(self):
        cases = [
            ('estate', 'completed', '普通收益已清零并进入冷却 04:56；未逐笔核对金额。', 'ok', '收好了'),
            ('estate_assist', 'completed', '协助领取：已领取滨河公园、仲夏夜宴会厅，原来的人接着去了；协助派遣：没有空着的协助位', 'ok', '领了 2 处，又派出去了'),
            ('mail', 'completed', '邮箱的「领取全部」已变灰，没有待领附件，按已领取处理', 'ok', '领好了'),
            ('achievement', 'completed', '成就奖励已领取', 'ok', '领好了'),
            ('reputation', 'completed', '声望奖励已领取 1 次，已回到主菜单，继续下一项', 'ok', '领了 1 次'),
            ('gift', 'completed', '已送库拉蒂 3 件；买了小型训练器械组 1 件、好运护符 2 件，花 14000 古董币；阿芙被任务占用，改送给库拉蒂；汀思黎今天已送过', 'ok', '送了库拉蒂 3 件'),
            ('gift', 'completed', '已送汀思黎 3 件、库拉蒂 3 件', 'ok', '送了 2 人，共 6 件'),
            ('roam', 'completed', '足迹 100，已达 100 档，礼盒已领 5/5', 'ok', '领满 100 了'),
            ('detective', 'completed', '纪事经验 +800，行录一键收取已核验，已回到主菜单，继续下一项', 'ok', '经验 +800'),
            ('training', 'completed', '第 1 组 · 实战锻炼 (2/2 场): 历练成功', 'ok', '打了 2 场'),
            ('training', 'completed', '本次历练未执行：精力不足', 'none', '精力不够，没打'),
            ('weekly_review', 'completed', '重案回顾（每周）：按计划最多 3 场，已核验领奖并回到大世界 2 场。', 'ok', '打了 2 次'),
            ('extra_idle', 'completed', '已核验领取 1/1，消耗 20 点空闲行程；剩余 20/300，已点击「退出」', 'ok', '做好了'),
            ('mail', 'partial', '没有可领的，补按一次返回后仍停在主菜单', 'look', '没有可领的，停在主菜单'),
            ('mail', 'partial', '邮件附件已领完（领取全部已变灰），补按一次返回后仍停在主菜单', 'look', '已领完，停在主菜单'),
            ('mail', 'skipped_no_work', '领取全部未亮，已回到主菜单，继续下一项', 'none', '没有可领的'),
            ('gift', 'skipped_no_work', '汀思黎今天已送过', 'none', '今天送过了'),
            ('estate_assist', 'skipped_no_work', '协助派遣：没有空着的协助位', 'none', '人都派出去了'),
            ('training', 'skipped_no_work', '精力不足', 'none', '精力不够，没打'),
            ('roam', 'skipped_no_work', '从历练切回城中漫游，初始 240，足迹 240，已达 100 档，礼盒已领 5/5', 'ok', '已经领满了'),
            ('roam', 'skipped_no_work', '「待办事项」未解锁，请先推进主线', 'none', '游戏里还没解锁'),
            ('estate', 'skipped_cooldown', '里程碑未亮，跳过。；普通收益冷却 03:47，直接跳过。', 'none', '还要等 3:47'),
            ('weekly_review', 'skipped_cooldown', '本周可收取次数已用尽', 'none', '还没到时间'),
            ('roam', 'partial', '还差 80 足迹，当前没有可核验的可领取项目或自动完成路线，初始 0，足迹 20，距 100 档还差 80，礼盒已领 1/5', 'look', '领到 20，离 100 还差 80'),
            ('training', 'partial', '已核验 1/3 场；第 1 场：历练成功，已显示双倍奖励并退出。未核对库存或剩余精力 预算或剩余精力不足以领取下一场，已停止', 'ok', '打了 1 场，精力用完了'),
            ('training', 'partial', '已核验 1/3 场；未确认返回主界面', 'look', '只做了一部分'),
            ('mail', 'pending', '前序步骤停止，未执行。', 'look', '前面停了，没轮到'),
            ('mail', 'failed', '模块返回了无效结果。', 'look', '没领成，可以再跑一次'),
            ('training', 'unconfirmed', '入页确认最后拒绝：暗场或收益动画，同类连续 1 帧', 'look', '没打完，可以再跑一次'),
            ('weekly_review', 'not_returned', '未确认返回主界面', 'look', '没打完，可以再跑一次'),
            ('extra_hotel', 'failed', '未确认返回主界面', 'look', '没打完，可以再跑一次'),
            ('gift', 'failed', '按下 F10，停止本次前台操作', 'look', '没送成，可以再跑一次'),
            ('mail', 'uncertain', '已发出领取，结果未核验', 'look', '可能领到了，去游戏里看一眼'),
            ('mail', 'skipped_pending', '邮件记录待核验（mail.json）。邮件', 'look', '可能领到了，去游戏里看一眼'),
            ('training', 'not_authorized', '未授权消耗精力（「允许消耗精力领奖」未开启）', 'look', '没做，还没选花多少精力'),
            ('weekly_review', 'not_authorized', '尚未选择重案回顾的消耗方式。', 'look', '没做，还没选花多少精力'),
        ]
        for module, status, note, kind, text in cases:
            with self.subTest(module=module, status=status):
                task = run_task(ModuleResult(module, ModuleStatus(status), note=note))
                say = plain.cards(task)[daily_order.KEYS[module]]
                self.assertEqual(say, plain.Say(kind, text))
                self.assertLessEqual(len(say.text), 17)
                self.assertNotRegex(say.text, r'核验|授权|帧|页面|证据|模块|[./\\]')

    def test_progress_and_interrupted(self):
        task = run_task(ModuleResult('mail', ModuleStatus.COMPLETED))
        task.daily_round.plan = ['邮件', TRAIN, '每日送礼']
        task.running = True
        task.daily_now = (TRAIN, 0)
        task._build_skips = [ModuleResult('weekly_review', ModuleStatus.NOT_AUTHORIZED)]
        self.assertEqual(list(plain.cards(task)), list(daily_order.progress(task)))
        self.assertEqual([s.kind for s in plain.cards(task).values()], ['ok', 'look', 'now', 'wait'])
        self.assertEqual(plain.headline(task), [('正在做第 3 项，共 4 项', 'now')])
        task.running = False
        self.assertEqual(plain.cards(task)[TRAIN], plain.Say('look', '没打完，可以再跑一次'))
        self.assertEqual(list(plain.cards(task)), list(daily_order.progress(task)))
        pieces = plain.headline(task)
        self.assertTrue(pieces[0][0].endswith('停下了。'))
        self.assertEqual(pieces[1:], [('做好 1 项，', 'ok'), ('2 项要你看一眼', 'look')])

    def test_totals_and_takeover(self):
        task = run_task(ModuleResult('mail', ModuleStatus.PENDING),
                        ModuleResult('mail', ModuleStatus.COMPLETED),
                        ModuleResult('gift', ModuleStatus.SKIPPED_NO_WORK),
                        ModuleResult('estate', ModuleStatus.FAILED))
        task.daily_report.notes.append('「城市地产」：按下 F10，停止本次前台操作，停止整轮自动输入。')
        task.daily_report.finished_at = datetime.now().replace(hour=7, minute=43).isoformat()
        self.assertEqual(plain.headline(task), [('今早 7:43 停下了。', ''), ('做好 1 项，', 'ok'),
                                               ('1 项没有可领的，', 'none'), ('1 项要你看一眼', 'look')])
        task.daily_report.notes.clear()
        for hour, word in [(0, '凌晨'), (5, '今早'), (11, '中午'), (13, '下午'), (18, '今晚')]:
            task.daily_report.finished_at = datetime.now().replace(hour=hour, minute=3).isoformat()
            self.assertEqual(plain.headline(task)[0], (f'{word} {hour}:03 跑完。', ''))
        yesterday = datetime.now() - timedelta(days=1)
        task.daily_report.finished_at = yesterday.replace(hour=7, minute=43).isoformat()
        self.assertEqual(plain.headline(task)[0], ('昨天 7:43 跑完。', ''))


class Recent(unittest.TestCase):
    def save(self, task):
        """每个情形用自己的文件夹。同一刻连存几份时，时间戳分不出先后。"""
        plain._REPORTS = self.folder.with_name(f'daily-{next(self.numbers)}')
        task.daily_report.save(plain._REPORTS)

    def test_action_evidence_live_and_saved(self):
        for module, status, actions, verified, note, expected in [
            ('weekly_review', 'unconfirmed', 1, 0, '领奖面板已确认，但未点击确认', '已开战，先去游戏里看一眼'),
            ('weekly_review', 'unconfirmed', 0, 0, '已按画面特征确认领奖面板', '先去游戏里看一眼'),
            ('training', 'unconfirmed', 2, 1, '', '结果还不清楚，先看游戏'),
            ('training', 'not_returned', 1, 1, '', '已结算，没看到返回'),
            ('training', 'not_returned', 0, 0, '已核对结算，未确认回到大世界', '已结算，没看到返回'),
            ('estate', 'not_returned', 4, 1, '', '已领取，没看到返回'),
        ]:
            row = ModuleResult(module, ModuleStatus(status), actions=actions, verified_actions=verified, note=note)
            live = run_task(row)
            self.save(live)
            key = daily_order.KEYS[module]
            for task in (live, self.task):
                with self.subTest(module=module, note=note, saved=task is self.task):
                    done = '没看到返回' in expected
                    self.assertEqual(plain.cards(task)[key], plain.Say('ok' if done else 'look', expected))
                    self.assertEqual(plain.advice(task, key), '' if done else '先去游戏里确认结果。')

    def test_previous_record_live_and_saved(self):
        for note, name in [('存在未核验的日常操作记录，操作=mail:mail_all；待核文件=daily-pending.json', '邮件'),
                           ('存在旧的 estate-pending.txt，禁止新的自动输入；请先人工核对并归档。', '城市地产')]:
            live = run_task(*(ModuleResult(m, ModuleStatus.UNCERTAIN, note=note) for m in ('estate', 'mail')))
            live.daily_report.pending = True
            live.daily_report.notes.append(note)
            self.save(live)
            for task in (live, self.task):
                with self.subTest(name=name, saved=task is self.task):
                    self.assertEqual([s.text for s in plain.cards(task).values()], ['未开始'] * 2)
                    self.assertEqual(plain.advice(task, '邮件'), '')
                    self.assertEqual(plain.headline(task)[1:], [(f'请先去游戏里查看上次的{name}', 'look')])

    def test_cards_clear_on_day_change(self):
        live = run_task(ModuleResult('mail', ModuleStatus.COMPLETED))
        yesterday = datetime.now().replace(hour=23, minute=59) - timedelta(days=1)
        live.daily_report.finished_at = yesterday.isoformat()
        self.assertEqual(plain.cards(live), {})

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder, self.numbers = Path(directory.name) / 'daily', count()
        setting = patch.object(plain, '_REPORTS', self.folder)
        setting.start()
        self.addCleanup(setting.stop)
        self.task = SimpleNamespace(config={})
        self.report = run_task(ModuleResult('mail', ModuleStatus.COMPLETED)).daily_report

    def empty(self):
        self.assertEqual(plain.cards(self.task), {})
        self.assertEqual(plain.headline(self.task), [])

    def test_bad_or_expired(self):
        self.empty()
        path = self.report.save(self.folder)
        for data in [b'', b'{', b'{}', b'[]', b'\xff', b'{"modules":[null]}']:
            path.write_bytes(data)
            self.empty()
        for hours in (1, -20, -21):
            self.report.finished_at = (datetime.now().astimezone() + timedelta(hours=hours)).isoformat()
            self.report.save(self.folder)
            self.empty()

    def test_random_run_ids_do_not_order_same_day_and_bad_latest_does_not_fall_back(self):
        self.report.run_id = 'ffff'
        old = self.report.save(self.folder)
        os.utime(old, (1600000000, 1600000000))
        self.report.run_id = 'aaaa'
        self.report.modules[0].status = ModuleStatus.UNCERTAIN
        newest = self.report.save(self.folder)
        self.assertEqual(plain.cards(self.task)['邮件'].kind, 'look')
        self.assertEqual(plain.advice(self.task, '邮件'), '去游戏里看一眼有没有到账。')
        newest.write_bytes(b'{')
        with patch.object(plain.json, 'loads', wraps=plain.json.loads) as loads:
            self.empty()
            self.assertEqual(loads.call_count, 1)

    def test_latest_only(self):
        self.folder.mkdir()
        for i in range(299):
            (self.folder / f'2000-01-01-{i}.json').write_bytes(b'{')
        self.report.save(self.folder)
        with patch.object(plain.os, 'scandir', wraps=plain.os.scandir) as scan:
            self.assertEqual(plain.cards(self.task), {'邮件': plain.Say('ok', '领好了')})
            self.assertEqual(plain.headline(self.task)[1:], [('做好 1 项', 'ok')])
            self.assertEqual(scan.call_count, 1)
        self.report.modules[0].status = ModuleStatus.FAILED
        self.report.save(self.folder)
        self.assertEqual(plain.cards(self.task)['邮件'].kind, 'look')
        self.task.running = True
        self.task.config = {TRAIN: True}
        self.assertEqual(plain.cards(self.task), {TRAIN: plain.Say('wait', '等待中')})
