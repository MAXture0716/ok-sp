"""本地资源离线联调。仅操作模拟地图，不连接游戏，也不发出键鼠。"""
import csv
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch
from math import dist

import cv2
import numpy as np

from src.daily_flow.modules import atlas_travel as travel, atlas_icons as icons, atlas_points as db, atlas_drag
from src.daily_flow.modules.exploration import pack


def stamp(frame, center, name, size):
    img = icons._picture(db.ROOT, name)
    resized = cv2.resize(img, (size, size))
    x, y = (round(q)-size//2 for q in center)
    patch_ = frame[y:y+size, x:x+size]
    alpha = resized[:, :, 3:]/255
    patch_[:] = patch_*(1-alpha)+resized[:, :, :3]*alpha


@unittest.skipUnless(db.ROOT.is_dir(), '没有本地地图资源')
class AtlasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ground = pack.load_ground(pack.load_pack(db.ROOT))
        cls.match = travel.AtlasMatcher(cls.ground)
        cls.items = list(db.selectable().values())

    def setUp(self):
        self.task, self.native, self.lease = MagicMock(), MagicMock(), MagicMock()
        self.atlas = travel.Atlas(self.task, self.native, self.lease, self.task.note, self.match)
        self.page = self.atlas.page = MagicMock()
        self.page.ready.return_value = True
        self.page.frame.side_effect = lambda: self.frame.copy()
        self.scale = 1.
        self.center = np.array([3000., 1800.])
        self.render()

    def render(self):
        s = self.scale
        x, y = np.array(travel.CENTER)-self.center*s
        g = cv2.warpAffine(self.ground, np.float64([[s, 0, x], [0, s, y]]), (1920, 1080))
        f = cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)
        for i, r in enumerate(self.items):
            point = travel.project((s, x, y), r)
            if r['id'].endswith('-shop'):
                continue  # 共用一个落点，只显示资金筹集图标，酒馆应报告未确认
            if 80 < point[0] < 1840 and 80 < point[1] < 1000:
                stamp(f, point, r['icon'], 64)
        self.frame = f

    def pan(self, task, native, lease, delta, guard):
        guard()
        a, b = atlas_drag._stroke(delta)
        self.center -= (np.array(b)-a)/self.scale
        self.render()

    def test_all_sources(self):
        self.assertEqual(len({p['code'] for p in db.load_points()}), 71)
        self.assertEqual(len(self.items), 64)
        self.assertEqual(len(set(p['id'] for p in self.items)), 64)
        self.assertEqual(sum(p['kind']=='pin' for p in self.items), 20)
        for p in self.items:
            self.assertIsNotNone(icons._picture(db.ROOT, p['icon']))

    def test_scan(self):
        with TemporaryDirectory() as tmp, patch.object(travel.gather_route, 'ROOT', Path(tmp)), \
                patch.object(atlas_drag, 'drag', side_effect=self.pan) as move:
            seen = self.atlas.scan(self.items)
            self.assertGreater(move.call_count, 1)
            self.assertEqual(len(seen), 64)
            with (Path(tmp)/travel.REPORT).open(encoding='utf-8-sig') as f:
                self.assertEqual(len(list(csv.DictReader(f))), 64)
            self.assertFalse(self.page.open.called)
            self.native.click_client.assert_not_called()
            missing = [k for k,(s,t) in seen.items() if s==icons.UNKNOWN]
            self.assertEqual(missing, ['1412461-shop'])

    def test_pan_across_city_and_depart(self):
        item = self.items[0]
        self.center = np.array([1610., 2640.])
        self.render()
        def open_panel(point, check):
            self.assertTrue(check(self.frame))
            self.assertLess(dist(point, np.array(travel.CENTER)+np.array([item['u'],item['v']])-self.center), 3)
            return '思维图钉'+item['area'], (1620, 991)
        self.page.open.side_effect = open_panel
        with patch.object(atlas_drag, 'drag', side_effect=self.pan) as motion, \
                patch.object(travel.gather_travel, 'depart') as depart:
            self.atlas.travel(item)
            self.assertGreaterEqual(motion.call_count, 2)
            depart.assert_called_once()

    def test_locked_absent_and_wrong_title(self):
        item = self.items[0]
        self.center = np.array([item['u'],item['v']])
        self.render()
        original = self.frame.copy()
        with patch.object(travel.gather_travel, 'depart') as depart:
            self.frame[480:600,900:1020] = 121
            with self.assertRaisesRegex(RuntimeError, '无法确认'):
                self.atlas.travel(item)
            # 导入目录仅含已开启图钉。保留轮廓，合成中性色画面，走真实形状和色差判断。
            self.assertEqual(icons.recognize(db.ROOT, original, item, travel.CENTER)[0], icons.OPEN)
            gray = cv2.cvtColor(original, cv2.COLOR_BGR2GRAY)
            self.frame = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
            with self.assertRaisesRegex(RuntimeError, '未开启'):
                self.atlas.travel(item)
            if icons.template_paths(db.ROOT, icons.LOCK):
                self.frame[480:600,900:1020] = 121
                stamp(self.frame, travel.CENTER, icons.LOCK, 64)
                with self.assertRaisesRegex(RuntimeError, '未开启'):
                    self.atlas.travel(item)
            self.page.open.assert_not_called()
            self.frame = original
            for title in ('咖啡工坊','思维图钉 · 教堂南区'):
                self.page.open.return_value = title,(1620,991)
                with self.assertRaisesRegex(RuntimeError, '不匹配|不一致'):
                    self.atlas.travel(item)
            depart.assert_not_called()

    def test_no_progress(self):
        item = self.items[0]
        with patch.object(atlas_drag, 'drag') as drag:
            with self.assertRaisesRegex(RuntimeError, '未接近'):
                self.atlas.travel(item)
            drag.assert_called_once()
            self.page.open.assert_not_called()

    def test_no_input_if_projection_uncertain(self):
        self.frame[:] = 15
        with patch.object(atlas_drag, 'drag') as drag:
            with self.assertRaisesRegex(RuntimeError, '大地图定位失败'):
                self.atlas.travel(self.items[0])
            drag.assert_not_called()
            self.page.open.assert_not_called()

    def test_audit_checks_button_and_closes_without_travel(self):
        item = self.items[0]
        self.center = np.array([item['u'], item['v']])
        self.render()
        picture = self.frame.copy()
        def open_panel(point, check):
            self.assertTrue(check(self.frame))
            self.frame[:, 1322:] = 15
            self.frame[:, 1322:1324] = (70,130,160)
            template = travel.map_travel._mark(travel.map_travel.TRAVEL)
            h, w = template.shape
            self.frame[968:968+h,1575:1575+w] = template[...,None]
        def close(guard):
            guard()
            self.frame = picture
        self.page.select.side_effect = open_panel
        self.native.send_reward_esc.side_effect = close
        with TemporaryDirectory() as tmp, patch.object(travel.gather_route, 'ROOT', Path(tmp)), \
                patch.object(travel.gather_travel, 'read', return_value=[('思维图钉', (1,2))]):
            result = self.atlas.audit([item])
            self.assertEqual(result[item['id']][0], '可直接快速移动')
            self.native.send_reward_esc.assert_called_once()
            self.native.click_client.assert_not_called()

    def test_goto_not_direct(self):
        item = self.items[0]
        self.frame[:, 1322:] = 15
        self.frame[:, 1322:1324] = (70,130,160)
        template = travel.map_travel._mark(travel.map_travel.GOTO)
        h, w = template.shape
        self.frame[970:970+h,1463:1463+w] = template[...,None]
        with patch.object(travel.gather_travel,'read',return_value=[('思维图钉',(1,2))]):
            self.assertEqual(self.atlas.inspect_detail(item)[0], '只显示前往')
        self.native.click_client.assert_not_called()
