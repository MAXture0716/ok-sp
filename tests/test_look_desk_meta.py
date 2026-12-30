"""任务页纯元信息模块与控件公共辅助去重测试。

上半部分完全不依赖 Qt/OK/Windows，在屏蔽平台依赖的子进程中验证 `src.look.desk_meta`
导入与所有函数运行期零 Qt 泄漏；下半部分在离屏 Qt 环境下核对 `font`/`short`/`blend`/`Roll`
与 `desk`/`tasklist` 重导出的行为等价性。
"""
import ast
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src import task_registry as registry
from src.look import desk_meta
from tests.test_look import QT
from tests.test_platform_imports import BLOCKED

ROOT = Path(__file__).resolve().parents[1]

HEADLESS_PROBE = r'''
import json, sys
from types import SimpleNamespace

root, blocked = sys.argv[1], tuple(json.loads(sys.argv[2]))
sys.path.insert(0, root)

class Block:
    def find_spec(self, name, path=None, target=None):
        if name.split('.')[0] in blocked:
            raise ModuleNotFoundError(f'blocked {name}', name=name)
        return None

sys.meta_path.insert(0, Block())

from src.look import desk_meta
from src.daily_flow import consumption_plan as cp, roam_topup
from src.daily_flow.modules import gift_plan as gift, training_run as run

assert desk_meta.short('总超时（秒）') == '总超时'
assert desk_meta.short('自动战斗（实验）（旧）') == '自动战斗'

class CoffeeTask:
    pass

coffee = CoffeeTask()
coffee.default_config = {'领取次数': 2, '通关后进入下一关': True, '总超时（秒）': 300}
coffee.config = dict(coffee.default_config)
coffee.config_type = {}
coffee.advanced_keys = ('总超时（秒）',)

daily = SimpleNamespace(
    default_config={
        '自动历练': False, '自动重案回顾': False, '总超时（秒）': 600,
        gift.PEOPLE: 1, gift.EACH: 3, cp.GOAL: True, cp.TRAIN_MODE_KEY: cp.MODE_NONE,
        cp.WEEK_MODE_KEY: cp.MODE_NONE, roam_topup.ENABLED_KEY: False,
    },
    config={
        '自动历练': False, '自动重案回顾': False, '总超时（秒）': 600,
        gift.PEOPLE: 1, gift.EACH: 3, cp.GOAL: True, cp.TRAIN_MODE_KEY: cp.MODE_NONE,
        cp.WEEK_MODE_KEY: cp.MODE_NONE, roam_topup.ENABLED_KEY: False,
    },
    config_type={'列表项': {'sub_configs': {'a': ['b']}}, '按钮项': {'type': 'button', 'buttons': []}},
    advanced_keys=('总超时（秒）', '按钮项'),
    executor=SimpleNamespace(onetime_tasks=[coffee]),
    description='原始说明',
)
daily.config['列表项'] = ['unhashable']

assert desk_meta.shown(daily, ['列表项', '按钮项']) == ['列表项', '按钮项']
assert '总超时（秒）' not in desk_meta.common(daily)
assert desk_meta.symbol_of(coffee) == 'cup'
assert desk_meta.symbol_of(daily) == 'dots'
assert desk_meta.summary(daily) == '原始说明'
assert desk_meta.summary(daily, lambda s: f'TR:{s}') == 'TR:原始说明'
assert desk_meta.summary(coffee) != ''
assert desk_meta.fighting()
assert desk_meta.fight_text(SimpleNamespace(config={'左键长按普攻': True, '大招 Q': False}), ['左键长按普攻', '大招 Q']) == '普攻'
assert desk_meta.fight_text(SimpleNamespace(config={}), ['大招 Q']) == '全部关闭'
assert desk_meta.minutes(daily, ['总超时（秒）']) == '最长 10 分钟'
assert desk_meta.times(coffee, ['领取次数']) == '领 2 次'
assert desk_meta.times(SimpleNamespace(config={'领取次数': 0}), ['领取次数']) == '不领奖'
assert desk_meta.setting_keys(coffee, ['领取次数'], coffee.default_config) == ['领取次数']
assert [g[0] for g in desk_meta.groups(daily)] == ['其他']
after = desk_meta.after_items(daily)
assert len(after) == 1 and after[0][0] == '咖啡工坊' and after[0][2] == 'cup'
items = desk_meta.daily_items(daily)
assert [group for group, _ in items] == ['每日领取', '消耗精力', '其他玩法', '更多设置']
print('OK')
'''


class DeskMetaPureTests(unittest.TestCase):
    def test_desk_meta_has_no_qt_ok_or_look_imports(self):
        source = (ROOT / 'src/look/desk_meta.py').read_text(encoding='utf-8')
        tree = ast.parse(source, filename='src/look/desk_meta.py')
        forbidden = set(BLOCKED) | {'src.look'}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name.split('.')[0], forbidden, alias.name)
                    self.assertFalse(alias.name.startswith('src.look'), alias.name)
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ''
                self.assertEqual(node.level, 0, 'desk_meta 应保持纯叶子模块，不相对导入 look 兄弟模块')
                self.assertNotIn(module.split('.')[0], forbidden, module)
                self.assertFalse(module.startswith('src.look'), module)

    def test_desk_meta_imports_and_runs_every_helper_without_qt_ok_or_windows(self):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
        proc = subprocess.run(
            [sys.executable, '-B', '-c', HEADLESS_PROBE, str(ROOT), json.dumps(BLOCKED)],
            cwd=ROOT, env=env, capture_output=True, text=True, encoding='utf-8', timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip().splitlines()[-1], 'OK')

    def test_short_strips_first_fullwidth_paren_even_when_nested_or_repeated(self):
        self.assertEqual(desk_meta.short('总超时（秒）'), '总超时')
        self.assertEqual(desk_meta.short('自动战斗（实验）（旧）'), '自动战斗')
        self.assertEqual(desk_meta.short('  主 C （优先）  '), '主 C')

    def test_shown_handles_unhashable_values_buttons_and_advanced_exclusion(self):
        task = SimpleNamespace(
            config={'开关': True, '多选': ['甲', '乙'], '子项': 1, registry.ADVANCED: True},
            config_type={
                '开关': {'sub_configs': {True: ['子项', '重复']}},
                '多选': {'sub_configs': {'甲': ['不会展开']}},
                '按钮': {'type': 'button', 'buttons': [{'text': '查看', 'callback': lambda *_: None}]},
            },
        )
        self.assertEqual(desk_meta.shown(task, [registry.ADVANCED, '开关', '多选', '按钮', '缺省']),
                         ['开关', '子项', '多选', '按钮'])

    def test_common_excludes_advanced_nested_private_hidden_and_buttons(self):
        task = SimpleNamespace(
            default_config={
                '首屏': 1, '高级': 2, '子项': 3, '_内部': 4, '隐藏': 5, registry.ADVANCED: False,
            },
            config_type={
                '首屏': {'sub_configs': {1: ['子项']}},
                '隐藏': {'hidden': True},
                '按钮': {'type': 'button', 'buttons': []},
            },
            advanced_keys=('高级', '按钮'),
        )
        self.assertEqual(desk_meta.common(task), ['首屏'])

    def test_summary_and_symbol_of_reflect_registry_and_optional_translator(self):
        class DemoTask:
            description = '原始描述'

        task = DemoTask()
        item = registry.Task('DemoTask', registry.MANUAL)
        with patch.dict(registry.TASKS, registry.index([item])):
            self.assertEqual(desk_meta.symbol_of(task), 'dots')
            self.assertEqual(desk_meta.summary(task), '原始描述')
            self.assertEqual(desk_meta.summary(task, lambda s: f'[{s}]'), '[原始描述]')
        with patch.dict(registry.TASKS, registry.index([item._replace(icon='star', summary='简述')])):
            self.assertEqual(desk_meta.symbol_of(task), 'star')
            self.assertEqual(desk_meta.summary(task, lambda s: f'[{s}]'), '简述')

    def test_setting_keys_rejects_missing_ambiguous_or_duplicate(self):
        class SampleTask:
            pass

        for names, keys in [(['次数'], []), (['次数'], ['次数（场）', '次数（轮）']), (['次数', '次数'], ['次数'])]:
            with self.assertRaisesRegex(ValueError, 'SampleTask.*次数'):
                desk_meta.setting_keys(SampleTask(), names, keys)


@unittest.skipUnless(QT, '需要 OK 和 Qt')
class DeskControlsDedupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_shared_identity_and_non_colliding_short(self):
        from src.look import controls, desk, tasklist
        self.assertIs(desk.font, controls.font)
        self.assertIs(desk.blend, controls.blend)
        self.assertIs(desk.Roll, controls.Roll)
        self.assertIs(desk.elide, controls.short)
        self.assertIs(desk.short, desk_meta.short)
        self.assertIs(desk.shown, desk_meta.shown)
        self.assertIs(desk.common, desk_meta.common)
        self.assertIs(desk.groups, desk_meta.groups)
        self.assertIs(desk.setting_keys, desk_meta.setting_keys)
        self.assertIs(desk.after_items, desk_meta.after_items)
        self.assertIs(desk.daily_items, desk_meta.daily_items)
        self.assertIs(tasklist.symbol_of, desk_meta.symbol_of)
        self.assertEqual(desk.short('总超时（秒）'), '总超时')
        self.assertIsInstance(controls.short('很长的设置名称需要省略', 13, 400, 40), str)

    def test_font_supports_fractional_px_and_title_serif_families(self):
        from src.look import controls
        body_frac = controls.font(14.5, 600)
        body_int = controls.font(32, 900, False)
        title_font = controls.font(32, 900, True)
        self.assertGreater(body_frac.pointSizeF(), 0)
        self.assertEqual(list(body_int.families()), list(controls.TEXT))
        self.assertEqual(list(title_font.families()), list(controls.TITLE))
        self.assertIn('Noto Serif SC', title_font.families())
        self.assertIsNot(body_int, title_font)

    def test_blend_preserves_alpha_and_clamps_t(self):
        from PySide6.QtGui import QColor
        from src.look import controls
        a = QColor(0, 0, 0, 0)
        b = QColor(200, 100, 50, 100)
        mid = controls.blend(a, b, .5)
        self.assertAlmostEqual(mid.alphaF(), b.alphaF() * .5, places=2)
        self.assertEqual(controls.blend(a, b, -1.), a)
        self.assertEqual(controls.blend(a, b, 2.), b)

    def test_roll_supports_widget_and_callable_hosts_start_and_opacity_restore(self):
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QColor, QImage, QPainter
        from PySide6.QtWidgets import QWidget
        from src.look import controls, motion
        from src.look.motion import clock

        with (patch.object(clock, 'manual', True),
              patch.object(motion, 'animations', lambda: True),
              patch.object(controls, 'animations', lambda: True)):
            host = QWidget()
            self.addCleanup(host.deleteLater)
            widget_roll = controls.Roll(host, '初始')
            self.assertEqual(widget_roll.text, '初始')
            self.assertEqual(widget_roll.now, '初始')
            self.assertIs(widget_roll.move, widget_roll.s)
            self.assertFalse(widget_roll.put('初始'))
            self.assertTrue(widget_roll.put('更新', way=-1, animate=True))
            self.assertEqual(widget_roll.old, '初始')
            self.assertEqual(widget_roll.s.x, 0.)

            calls = []
            cb_roll = controls.Roll(lambda: calls.append(1), shift=26, eps=.004)
            cb_roll.put('首项', animate=False)
            self.assertEqual((cb_roll.now, cb_roll.old, cb_roll.move.x), ('首项', '', 1.))
            cb_roll.put('次项', animate=True, start=.6)
            self.assertEqual((cb_roll.old, cb_roll.now, cb_roll.move.x), ('首项', '次项', .6))
            self.assertTrue(calls)

            image = QImage(160, 48, QImage.Format_ARGB32_Premultiplied)
            image.fill(0)
            with QPainter(image) as p:
                p.setOpacity(.75)
                cb_roll.draw(p, QRectF(0, 0, 80, 24), controls.LEFT, QColor('#ffffff'),
                             face=controls.font(13), elide=True)
                self.assertAlmostEqual(p.opacity(), .75, places=5)
                cb_roll.s.jump(1)
                cb_roll.draw(p, QRectF(0, 0, 80, 24), controls.LEFT, QColor('#ffffff'),
                             face=controls.font(13), elide=True)
                self.assertAlmostEqual(p.opacity(), .75, places=5)
            clock.settle()

    def test_desk_summary_uses_base_app_tr_for_unregistered_description(self):
        from src.look import desk

        class LocalTask:
            description = '待翻译描述'

        with patch.object(desk.base, '_app_tr', side_effect=lambda s: f'TR:{s}') as tr:
            self.assertEqual(desk.summary(LocalTask()), 'TR:待翻译描述')
            tr.assert_called_once_with('待翻译描述')


if __name__ == '__main__':
    unittest.main()
