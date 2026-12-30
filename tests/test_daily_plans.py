"""使用旧方案窗口的配置结构和临时目录，不启动助手。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from src.daily_flow import daily_order as order, daily_presets as presets, roam_topup
from src.daily_flow.daily_plans import BASE, Plans
from tests.test_daily_presets import settings, BUDGET


class Config(dict):
    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        presets.write_json(self.config_file, self)


class PlanTests(TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.legacy = self.folder / 'daily_presets.json'
        self.file = self.folder / 'DailyUnifiedTask.json'
        self.config = Config(settings(), **roam_topup.DEFAULTS)
        self.config.config_file = self.file
        self.config[order.KEY] = order.grouped(reversed(order.DEFAULT))
        self.task = SimpleNamespace(config=self.config)

    def reopen(self):
        self.config = Config(json.loads(self.file.read_text(encoding='utf-8')))
        self.config.config_file = self.file
        self.task = SimpleNamespace(config=self.config)
        return Plans(self.task)

    def test_upgrade(self):
        before = self.file.read_bytes()
        data = presets.capture(self.config)
        for kind in ('empty', 'two', 'broken'):
            with self.subTest(kind=kind):
                if kind == 'two':
                    store = presets.Store(self.legacy)
                    store.save_copy(BASE, dict(data, enabled=[]))
                    store.save_copy('周末', data)
                elif kind == 'broken':
                    self.legacy.write_bytes(b'{"bad":')
                raw = self.legacy.read_bytes() if self.legacy.exists() else None
                path = self.folder / kind
                if kind == 'broken':
                    with self.assertRaisesRegex(ValueError, '已保留原文件'):
                        Plans(self.task, path)
                    self.assertFalse(path.exists())
                else:
                    plans = Plans(self.task, path)
                    self.assertEqual(plans.names, [BASE] if not raw else [BASE, '日常（旧1）', '周末'])
                    self.assertEqual(plans.count(BASE), 3)
                    if raw:
                        self.assertEqual(plans.count('日常（旧1）'), 0)
                        self.assertEqual(plans.count('周末'), 3)
                    self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['plans'][BASE], data)
                self.assertEqual(self.file.read_bytes(), before)
                self.assertEqual(presets.capture(self.config), data)
                if raw:
                    self.assertEqual(self.legacy.read_bytes(), raw)

    def test_switch(self):
        plans = Plans(self.task)
        plans.add('周末')
        saved = dict.fromkeys(plans.names, presets.capture(self.config))
        for i in range(20):
            name = plans.names[i % 2]
            plans.switch(name)
            self.assertEqual(presets.capture(self.config), saved[name])
            self.config['邮件'] = not self.config['邮件']
            keys = order.stored_order(self.config)
            keys.insert(0, keys.pop(1 + i % 6))
            self.config[order.KEY] = keys
            self.config[BUDGET] = 60 + i
            plans.touched()
            saved[name] = presets.capture(self.config)
        plans = self.reopen()
        for name, expected in saved.items():
            plans.switch(name)
            self.assertEqual(presets.capture(self.config), expected)

    def test_clear_and_restart(self):
        plans = Plans(self.task)
        initial = dict(self.config)
        plans.clear()
        self.assertFalse(any(self.config[k] for k in order.DEFAULT))
        self.config['声望奖励'] = True
        plans.touched()
        self.assertTrue(plans.cleared)
        plans.restore()
        self.assertEqual(self.config, initial)
        plans.clear()
        self.config['成就奖励'] = True
        plans.touched()
        plans = self.reopen()
        self.assertFalse(plans.cleared)
        self.assertEqual(self.config, initial)

    def test_single_selection_returns_only_checkmarks_even_after_restart(self):
        from src.daily_flow import extras
        from tests.test_daily_order import run, steps
        plans = Plans(self.task)
        before = dict(self.config)
        saved = self.file.read_bytes()
        active = plans.active
        entries = json.loads(plans.path.read_bytes())['plans']
        restore = plans.borrow_selection('邮件')
        self.assertEqual([k for k in order.DEFAULT if self.config[k]], ['邮件'])
        self.assertEqual(self.file.read_bytes(), saved)
        self.assertEqual(plans.active, active)
        self.assertEqual(json.loads(plans.path.read_bytes())['plans'], entries)
        self.config[BUDGET] = before[BUDGET] + 30
        restore()
        self.assertEqual(self.config, {**before, BUDGET: before[BUDGET] + 30})
        before = dict(self.config)
        plans.borrow_selection('成就奖励')
        log = []
        task = SimpleNamespace(config={**self.config, '自动执行授权': True})
        run(task, steps(log))
        self.assertEqual([module for module, _ in log], ['achievement'])
        self.assertFalse(extras.chosen(task.config))
        self.assertFalse(self.reopen().cleared)
        self.assertEqual(self.config, before)

    def test_restart_after_cleared_single_without_writing_config(self):
        plans = Plans(self.task)
        before = dict(self.config)
        plans.clear()
        cleared = self.file.read_bytes()
        plans.borrow_selection('邮件')
        self.assertEqual(self.file.read_bytes(), cleared)
        self.reopen()
        self.assertEqual(self.config, before)
        self.reopen().switch(BASE)
        self.assertEqual(self.config, before)

    def test_single_keeps_edited_budget_when_switching_plans(self):
        plans = Plans(self.task)
        plans.add('平时')
        before = dict(self.config)
        restore = plans.borrow_selection('邮件')
        self.config[BUDGET] = 60
        restore()
        plans.switch(BASE)
        self.assertEqual(self.config[BUDGET], before[BUDGET])
        plans.switch('平时')
        self.assertEqual(self.config, {**before, BUDGET: 60})

    def test_single_restore_retries_both_writes_without_losing_edits(self):
        plans = Plans(self.task)
        for target in (plans.path, self.file):
            with self.subTest(target=target.name):
                before = dict(self.config)
                restore = plans.borrow_selection('邮件')
                self.config[BUDGET] -= 30
                expected = {**before, BUDGET: before[BUDGET] - 30}
                write = presets.write_json

                def fail(path, *args):
                    if path == target:
                        raise OSError('临时无法写入')
                    write(path, *args)

                with patch.object(presets, 'write_json', fail), self.assertRaises((OSError, ValueError)):
                    restore()
                self.assertTrue(json.loads(plans.path.read_bytes())['temporary'])
                restore()
                self.assertFalse(self.task._single_daily_card)
                self.assertFalse(json.loads(plans.path.read_bytes())['temporary'])
                self.assertEqual(json.loads(self.file.read_bytes()), expected)
                plans.switch(BASE)
                self.assertEqual(self.config, expected)

    def test_interrupted_return_does_not_restore_stale_budget(self):
        restore = Plans(self.task).borrow_selection('邮件')
        self.config[BUDGET] += 30
        budget = self.config[BUDGET]
        write = presets.write_json

        def interrupt(path, *args):
            if path == self.file:
                raise KeyboardInterrupt
            write(path, *args)

        with patch.object(presets, 'write_json', interrupt), self.assertRaises(KeyboardInterrupt):
            restore()
        self.reopen()
        self.assertEqual(self.config[BUDGET], budget)

    def test_interrupt(self):
        plans = Plans(self.task)
        before = plans.path.read_bytes()

        def interrupt(temp, dest):
            self.assertEqual(dest, plans.path)
            self.assertIn('周末', json.loads(temp.read_bytes())['plans'])
            raise OSError

        with patch.object(Path, 'replace', interrupt), self.assertRaises(ValueError):
            plans.add('周末')
        self.assertEqual(plans.path.read_bytes(), before)
        self.assertEqual(self.reopen().names, [BASE])
        plans.path.write_bytes(b'{')
        with self.assertRaisesRegex(ValueError, '已保留原文件'):
            self.reopen()
        self.assertEqual(plans.path.read_bytes(), b'{')

    def test_permissions(self):
        plans = Plans(self.task)
        permissions = ('允许消耗精力领奖', '礼物不够就去买', roam_topup.ENERGY, roam_topup.IDLE)
        for key in (*permissions, '自动历练', '每日送礼', roam_topup.ENABLED_KEY):
            self.config[key] = True
        plans.add('历练送礼')
        for key in permissions:
            self.config[key] = False
        plans.switch(BASE)
        plans.switch('历练送礼')
        self.assertTrue(self.config['每日送礼'] and self.config['自动历练'])
        self.assertFalse(any(self.config[key] for key in permissions))
        self.assertNotIn('private-', plans.path.read_text(encoding='utf-8'))

    def test_timer_follows(self):
        plans = Plans(self.task)
        plans.rename(BASE, '平时')
        plans = self.reopen()
        self.assertEqual((plans.base, plans.names, plans.active, plans.timer),
                         ('平时', ['平时'], '平时', '平时'))
        with self.assertRaises(ValueError):
            plans.delete('平时')
        plans.add('第一套')
        plans.set_timer('第一套')
        plans.rename('第一套', '第二套')
        plans = self.reopen()
        self.assertEqual((plans.active, plans.timer), ('第二套', '第二套'))
        plans.delete('第二套')
        plans = self.reopen()
        self.assertEqual((plans.active, plans.timer), ('平时', '平时'))
        plans.add(BASE)
        plans.delete(BASE)
        self.assertEqual(plans.names, ['平时'])

    def test_external_change_without_marker(self):
        plans = Plans(self.task)
        state = json.loads(plans.path.read_bytes())
        state.pop('temporary', None)
        state.pop('base', None)
        presets.write_json(plans.path, state)
        self.config[BUDGET] = 99
        self.config['邮件'] = False
        before = self.file.read_bytes()
        wanted = presets.capture(self.config)
        plans = self.reopen()
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(json.loads(plans.path.read_bytes())['plans'][BASE], wanted)
        self.config[BUDGET] = 120
        self.assertEqual(self.reopen().base, BASE)
        self.assertEqual(self.config[BUDGET], 120)
        self.assertEqual(json.loads(plans.path.read_bytes())['plans'][BASE]['options']['budget'], 120)

    def test_killed_during_switch(self):
        plans = Plans(self.task)
        plans.add('晚间')
        self.config['邮件'] = False
        self.config[BUDGET] = 90
        plans.touched()
        wanted = dict(self.config)
        plans.switch(BASE)
        write = presets.write_json

        def stop(path, *args):
            if path == self.file:
                raise SystemExit
            write(path, *args)

        with patch.object(presets, 'write_json', stop), self.assertRaises(SystemExit):
            plans.switch('晚间')
        self.assertTrue(json.loads(plans.path.read_bytes())['temporary'])
        self.assertEqual(self.reopen().active, '晚间')
        self.assertEqual(self.config, wanted)
        self.assertFalse(json.loads(plans.path.read_bytes())['temporary'])

    def test_timer_writes_and_restart(self):
        from src import daily_timer_start as start
        plans = Plans(self.task)
        plans.add('晚间')
        self.config['邮件'] = False
        plans.touched()
        plans.set_timer('晚间')
        plans.switch(BASE)
        initial = dict(self.config)
        raw = self.file.read_bytes()
        self.timer_runtime()
        for killed in (False, True):
            self.assertTrue(start.request_start(self.runtime))
            self.config[BUDGET] = self.config[BUDGET]      # OK 存任何一项，都会把整份临时配置落盘
            self.assertFalse(json.loads(self.file.read_bytes())['邮件'])
            if killed:
                self.assertTrue(json.loads(plans.path.read_bytes())['temporary'])
                self.reopen()
            else:
                self.calls.pop()()
                self.assertEqual(self.file.read_bytes(), raw)
            self.assertEqual(self.config, initial)
            self.assertFalse(json.loads(plans.path.read_bytes())['temporary'])

    def timer_runtime(self):
        from src import daily_timer
        from unittest.mock import Mock
        self.enterContext(patch.object(daily_timer, 'LOG', self.folder / 'timer.log'))
        self.task.enabled = self.task.running = False
        self.controller = SimpleNamespace(start=Mock(), starting=False, is_task_pending=lambda t: False)
        self.runtime = SimpleNamespace(get_onetime_task=lambda name: self.task,
                                       app=SimpleNamespace(start_controller=self.controller),
                                       task_executor=SimpleNamespace(current_task=None))
        self.calls = []
        qt = SimpleNamespace(QTimer=SimpleNamespace(singleShot=lambda ms, fn: self.calls.append(fn)))
        self.enterContext(patch.dict('sys.modules', {'PySide6.QtCore': qt}))

    def test_timer_during_clear(self):
        from src import daily_timer_start as start
        plans = Plans(self.task)
        initial = dict(self.config)
        plans.add('只收邮件')
        for key in order.DEFAULT:
            self.config[key] = key == '邮件'
        plans.touched()
        plans.set_timer('只收邮件')
        plans.switch(BASE)
        plans.clear()
        self.config['成就奖励'] = True
        plans.touched()
        temporary = dict(self.config)
        self.timer_runtime()
        runs = []

        def run(task):
            runs.append([k for k in order.DEFAULT if task.config[k]])
            task.running = True

        run(self.task)
        self.task.running = False
        self.controller.start.side_effect = run
        self.assertTrue(start.request_start(self.runtime))
        self.assertEqual(runs, [['成就奖励'], ['邮件']])
        self.calls.pop()()
        self.assertTrue(self.config['邮件'])
        self.assertEqual(json.loads(self.file.read_bytes()), temporary)
        self.config[BUDGET] = self.config[BUDGET]      # OK 存任何一项，都会把整份临时配置落盘
        self.task.running = False
        self.calls.pop()()
        self.assertEqual(self.config, temporary)
        self.assertEqual(json.loads(self.file.read_bytes()), temporary)
        self.assertTrue(json.loads(plans.path.read_bytes())['temporary'])
        self.assertTrue(plans.cleared)
        self.assertEqual(self.reopen().active, BASE)
        self.assertEqual(self.config, initial)

    def test_timer_cold_and_missing(self):
        from src import daily_timer as timer, daily_timer_start as start
        from unittest.mock import Mock
        plans = Plans(self.task)
        plans.add('晚间')
        self.config['邮件'] = False
        plans.touched()
        plans.set_timer('晚间')
        plans.switch(BASE)
        plans.clear()
        self.task = SimpleNamespace(config=self.config)
        self.timer_runtime()
        signal = Mock()
        with patch.dict('sys.modules', {'ok.core.events': SimpleNamespace(
                communicate=SimpleNamespace(start_success=signal))}):
            self.assertTrue(start.request_start(self.runtime, cold=True))
        plans = Plans(self.task)  # 定时唤起后，页面才加载
        self.assertFalse(plans.cleared)
        self.controller.start.assert_not_called()
        self.assertFalse(self.config['邮件'])
        self.assertEqual(self.calls, [])
        signal.connect.call_args.args[0]()
        self.controller.starting = True
        self.calls.pop()()
        self.assertFalse(self.config['邮件'])
        self.controller.starting = False
        self.calls.pop()()
        self.assertTrue(self.config['邮件'])
        plans.rename(BASE, '平时')
        plans.delete('晚间')
        plans.clear()
        self.assertTrue(start.request_start(self.runtime))
        self.assertTrue(self.config['邮件'])
        self.assertIn('改用「平时」', timer.last_message())
        self.calls.pop()()
        self.assertFalse(self.config['邮件'])

    def test_timer_rejected(self):
        from src import daily_timer_start as start
        plans = Plans(self.task)
        plans.clear()
        self.timer_runtime()
        self.controller.start.side_effect = RuntimeError
        self.assertFalse(start.request_start(self.runtime))
        self.assertFalse(self.config['邮件'])
        self.assertFalse(self.task._timed_plan)
        plans.path.write_bytes(b'{')
        self.assertFalse(start.request_start(self.runtime))
        self.controller.start.assert_called_once()
        self.assertEqual(plans.path.read_bytes(), b'{')
