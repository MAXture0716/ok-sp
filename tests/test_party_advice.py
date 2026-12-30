"""验证本地配队、真实任务设置注册、离屏推荐界面，未向游戏发输入。"""
from itertools import product
import os
import unittest
from unittest.mock import patch
from importlib.util import find_spec

from src.daily_flow.char_catalog import BY_SLUG, CHARACTERS
from src.daily_flow.party_advice import ROLES, recommend


class Advice(unittest.TestCase):
    def setUp(self):
        self.levels = {c.slug: 20 for c in CHARACTERS}

    def test_ui_entry_and_algorithm_import_without_qt(self):
        import subprocess
        import sys
        from pathlib import Path
        probe = (
            "import sys\n"
            "sys.modules['PySide6'] = None\n"
            "from src.party_advice_ui import show_advice, create_advice_dialog\n"
            "from src.daily_flow.party_advice import recommend\n"
            "assert all(map(callable, (show_advice, create_advice_dialog, recommend)))"
        )
        subprocess.run([sys.executable, '-B', '-c', probe], check=True, cwd=Path(__file__).resolve().parents[1])

    def test_level_and_style(self):
        self.levels['cinderella'] = 41
        single, = recommend(self.levels)
        self.assertEqual(single.members[0], 'cinderella')
        self.assertEqual(BY_SLUG[single.members[1]].combat_style, '战技压制')
        support, = recommend(self.levels, core='morgane')
        self.assertEqual(support.members[2], 'morgane')
        pair = recommend(self.levels, mode='谐振输出', teams=2, core='rex')
        self.assertEqual(pair[0].members[0], 'rex')
        for party in pair:
            self.assertEqual(BY_SLUG[party.members[0]].combat_style, '谐振输出')

    def test_no_reuse(self):
        for c in CHARACTERS:
            first, second = recommend(self.levels, core=c.slug, teams=2)
            self.assertIn(c.slug, first.members)
            self.assertEqual(len(set(first.members + second.members)), 8)
            for group in first, second:
                self.assertEqual([BY_SLUG[s].role for s in group.members], list(ROLES))
        self.assertEqual(recommend(dict(reversed(self.levels.items())), teams=2),
                         recommend(self.levels, teams=2))

    def test_balance(self):
        # 对一个只有八人的队伍穷举一队和二队，确保没有贪心用光高练度角色。
        levels = dict(cinderella=41, rex=19, cordelia=41, lorin=12,
                      morgane=34, argos=14, firtho=31, feys=15)
        def rank(pair):
            scores = [p.score for p in pair]
            return min(scores), sum(scores)

        choices = [[s for s in levels if BY_SLUG[s].role == role] for role in ROLES]
        splits = []
        for slugs in product(*choices):
            left = {s: n for s, n in levels.items() if s in slugs}
            right = {s: n for s, n in levels.items() if s not in slugs}
            splits.append(rank(recommend(left) + recommend(right)))
        pair = recommend(levels, teams=2)
        self.assertEqual(rank(pair), max(splits))
        self.assertNotEqual(pair[0].members, recommend(levels)[0].members)

    def test_refuse_incomplete_or_inconsistent(self):
        for levels in ({'huginn': 40}, {'rex': True}, {'rex': -1}, {'rex': 100}, {'rex': 1.5}):
            with self.assertRaises(ValueError):
                recommend(levels)
        for params in (dict(mode='未知'), dict(core='unknown'), dict(teams=True),
                       dict(teams=3), dict(mode='谐振输出', core='cinderella')):
            with self.assertRaises(ValueError):
                recommend(self.levels, **params)
        with self.assertRaises(ValueError):
            recommend(dict(self.levels, rex=0), core='rex')
        with self.assertRaisesRegex(ValueError, '生存'):
            recommend(dict(self.levels, firtho=0, feys=0), teams=2)


@unittest.skipUnless(all(find_spec(k) for k in ('PySide6', 'ok', 'numpy')), '需要 OK 和 Qt')
class Interface(unittest.TestCase):
    def test_read_only_button_and_refresh(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        from src.party_advice_ui import create_advice_dialog
        from src.daily_flow.modules.hotel_roster import parse_lineup_spec
        from src.look.desk_meta import groups
        from tests.test_task_settings import make
        app = QApplication.instance() or QApplication([])
        task = make('HotelTask')
        task.config = dict(task.default_config)
        task.config['旅馆目标阵容'] = '侦探,考狄莱,红蔷薇,法索'
        original = task.config.copy()
        keys = [k for label, _, ks, _ in groups(task) if label == '选人和选卡' for k in ks]
        self.assertIn('配队推荐', keys)
        with patch('src.party_advice_ui.show_advice') as show:
            task.config_type['配队推荐']['buttons'][0]['callback']()
            show.assert_called_once_with()
        view = create_advice_dialog()
        self.addCleanup(view.close)
        self.assertTrue(all(not entry.text() and entry.isReadOnly() for entry in view.lines))
        for level in view.levels.values():
            level.setValue(20)
        view.core.setCurrentIndex(view.core.findData('cinderella'))
        view.dual.setChecked(True)
        app.processEvents()
        rows = [parse_lineup_spec(line.text()) for line in view.lines]
        self.assertEqual(rows[0][0], '灰姑娘')
        self.assertEqual(len(set(rows[0]+rows[1])), 8)
        view.levels['cinderella'].setValue(0)
        self.assertTrue(all(not entry.text() and not entry.toolTip() for entry in view.lines))
        self.assertIn('核心', view.note.text())
        self.assertEqual(task.config, original)
