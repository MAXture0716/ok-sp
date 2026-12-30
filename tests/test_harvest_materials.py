"""采集物固定掉落映射与本机地图数据的离线校验，无游戏输入。"""
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from src.daily_flow.modules import atlas_points, harvest_materials as hm
from src.daily_flow.modules.exploration import pack

BREAKTHROUGH_COUNTS = {'金枝槲寄生': 89, '小罐螺': 77, '短效电激核心': 74, '可回收白砂': 81}


class DropTests(TestCase):
    def test_only_direct_fixed_drop(self):
        template = {'DropID': '[123]'}
        for fixed in ('', '[]', '["4=0"]', '["4=-2"]', '["4=1","7=1"]', '["4=abc"]'):
            self.assertIsNone(hm._fixed(template, {'123': dict(SubDrops='', FixedDrop=fixed)}))
        self.assertIsNone(hm._fixed(template, {'123': dict(SubDrops='[9]', FixedDrop='["4=2"]')}))
        self.assertIsNone(hm._fixed({'DropID':'[3,4]'}, {}))
        self.assertEqual(hm._fixed(template, {'123': dict(SubDrops='', FixedDrop='["4=2"]')}), ('4', 2))

    def test_missing_pack_does_not_create_data(self):
        with TemporaryDirectory() as root:
            with self.assertRaises(pack.PackError):
                hm.materials(Path(root))
            self.assertFalse(list(Path(root).iterdir()))


class CatalogTests(TestCase):
    def test_breakthrough_selection_excludes_food_mixed_names_and_unverified_drops(self):
        items = {f'材料{i}': [{'item': f'4103000{i}'}] for i in range(1, 5)}
        catalog = {**items, '食品': [{'item': '900'}], '未核实': [{'item': None}],
                   '同名掉落': [{'item': '41030001'}, {'item': '900'}], '空分组': []}
        with patch.object(hm, 'materials', return_value=catalog):
            self.assertEqual(hm.breakthrough_materials(), items)

    def test_missing_map_refused_without_private_path_or_new_data(self):
        with TemporaryDirectory() as folder:
            root = Path(folder) / 'missing'
            with patch.object(atlas_points, 'ROOT', root), \
                    patch.object(hm, 'breakthrough_materials') as materials, \
                    patch.object(atlas_points, 'selectable') as ports:
                with self.assertRaisesRegex(ValueError, '采集地图资料不可用') as caught:
                    hm.require_catalog()
            self.assertNotIn(str(root), str(caught.exception))
            materials.assert_not_called()
            ports.assert_not_called()
            self.assertFalse(root.exists())

    def test_empty_or_malformed_catalog_does_not_enable_material_gather(self):
        with patch.object(pack, 'load_pack'), \
                patch.object(hm, 'breakthrough_materials', return_value={'fixture':[{'id':'one'}]}) as materials, \
                patch.object(atlas_points, 'selectable', return_value={}):
            with self.assertRaisesRegex(ValueError, '采集地图资料不完整'):
                hm.require_catalog()
            materials.side_effect = OSError('private-local-path')
            with self.assertRaisesRegex(ValueError, '采集地图资料不完整') as caught:
                hm.require_catalog()
            self.assertNotIn('private-local-path',str(caught.exception))

    def test_synthetic_catalog_availability(self):
        with patch.object(pack, 'load_pack'), \
                patch.object(hm, 'breakthrough_materials', return_value={'fixture':[{'id':'one'}]}), \
                patch.object(atlas_points, 'selectable', return_value={'fixture-entry':{'id':'entry'}}):
            self.assertEqual(hm.require_catalog(), ('fixture',))

    def test_map_only_still_requires_pack_and_usable_ports_without_opening_materials(self):
        with (patch.object(pack,'load_pack') as load,
              patch.object(hm,'breakthrough_materials',side_effect=AssertionError('不应读取材料表')),
              patch.object(atlas_points,'selectable',return_value={'入口':{}}) as ports):
            self.assertEqual(hm.require_catalog(map_only=True), ())
            load.assert_called_once_with(atlas_points.ROOT)
            ports.return_value={}
            with self.assertRaisesRegex(ValueError, '采集地图资料不完整'):
                hm.require_catalog(map_only=True)


@skipUnless(atlas_points.ROOT.is_dir(), '缺少本地解包表')
class LocalMaterialsTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = hm.materials()
        cls.points = [r for items in cls.catalog.values() for r in items]
        cls.grid = pack.load_pack(atlas_points.ROOT).grid

    def test_breakthrough_only_matches_recipes(self):
        import json
        selected = hm.breakthrough_materials()
        self.assertEqual({name: len(group) for name, group in selected.items()}, BREAKTHROUGH_COUNTS)
        self.assertEqual(sum(map(len,selected.values())),321)
        # 导入包只含采集所需表。若另有突破配方表，再独立核对实际消耗物品。
        if any(atlas_points.ROOT.glob('99_*/配置表/p_breaktemplatetable__*.csv')):
            recipes = hm._table(atlas_points.ROOT, '99', 'p_breaktemplatetable')
            costs = {str(k) for r in recipes.values() for k in json.loads(r['CostItemID'] or '[]')}
            expected = {k for k, group in self.catalog.items() if group[0]['item'] in costs}
            self.assertEqual(set(selected), expected)

    def test_outdoor_materials_first_and_merged(self):
        self.assertEqual({k:len(self.catalog[k]) for k in list(self.catalog)[:4]}, BREAKTHROUGH_COUNTS)
        self.assertEqual({r['model'] for r in self.catalog['金枝槲寄生']},
                         {'Mistletoe01', 'Mistletoe02', 'Mistletoe03'})
        self.assertEqual({r['item'] for r in self.catalog['可回收白砂']}, {'41030002'})

    def test_real_drop_names_not_icon_guesses(self):
        self.assertEqual(len(self.catalog['强身健体鲜奶']), 122)
        self.assertEqual({r['item'] for r in self.catalog['葡萄干']}, {'14200027'})
        self.assertEqual({r['model'] for r in self.catalog['葡萄干']}, {'apple'})
        liquids = [r for r in self.points if r['item'] is None]
        self.assertEqual(len(liquids), 166)
        self.assertTrue(all('未核实' in r['name'] and r['amount'] is None for r in liquids))

    def test_unique_points_and_coordinates(self):
        self.assertEqual(len(self.points), 1651)
        self.assertEqual(len({p['id'] for p in self.points}), len(self.points))
        self.assertEqual(len({p['region'] for p in self.points}), 12)
        for point in self.points:
            self.assertRegex(point['region'], r'^100001\d{6}$')
            self.assertTrue(math.isfinite(point['z']))
            self.assertLess(math.dist(self.grid.map_to_world(point['u'],point['v']),
                                      (point['x'], point['y'])), .001)
        one = next(p for p in self.points if p['id']=='200203006')
        self.assertEqual((one['region'],one['z']), ('100001002002',33839.0))

    def test_bad_region_is_rejected(self):
        grid = self.grid
        with patch.object(hm, '_table', side_effect=[{'a':{'TileIDList':'[1]'}},
                                                     {'k':{'Key':'k', 'BlockID':'a', 'TemplateID':'5',
                                                           'PosX':'0','PosY':'0','PosZ':'0'}}]), \
                patch.object(hm, '_sources', return_value={'5':{'name':'x'}}):
            with self.assertRaisesRegex(ValueError, '超出分区'):
                hm.materials(str(atlas_points.ROOT))

    def test_second_load_uses_cache(self):
        with patch.object(hm, '_table', side_effect=AssertionError('重复读取')):
            self.assertIs(hm.materials(), self.catalog)


class WorkshopCatalogRefreshTests(TestCase):
    """地图资料重新导入后，工坊路线校验依赖的 (材料, 入口) 集合必须跟着刷新。"""

    def test_catalog_tracks_refreshed_lower_caches(self):
        from src import workshop_routes
        with patch.object(hm, 'breakthrough_materials', return_value=['旧材料']), \
             patch.object(atlas_points, 'selectable', return_value=['旧入口']):
            self.assertEqual(workshop_routes.catalog(), ({'旧材料'}, {'旧入口'}))
        with patch.object(hm, 'breakthrough_materials', return_value=['新材料']), \
             patch.object(atlas_points, 'selectable', return_value=['新入口']):
            self.assertEqual(workshop_routes.catalog(), ({'新材料'}, {'新入口'}))
