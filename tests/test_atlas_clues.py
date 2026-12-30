"""地图线索测试只用合成坐标、许可和四位数字，不含真实答案。"""
import csv
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from src.daily_flow.modules import atlas_clues as clues
from src.daily_flow.modules.exploration.geo import MapGrid


def line(key, kind=5, *, x=80, y=50, status='verified', layer='surface', hint='', sources='tracker'):
    return (key, kind, x, y, status, layer, hint, sources, 'zone')


def make_csv(*rows):
    text = io.StringIO(newline='')
    out = csv.writer(text)
    out.writerow(['id', 'type_id', 'x', 'y', 'status', 'layer', 'hint', 'sources', 'zone'])
    out.writerows(rows)
    return text.getvalue().encode('utf8')


def grid():
    return MapGrid((1024, 1024), 4, 6, (0, 0), 2,
                   {(r, c): r * 6 + c for r in range(4) for c in range(6)})


class MapClueTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.pack = SimpleNamespace(root=root/'fixture', grid=grid())
        self.file = root/'markers_merged.csv'
        self.license = root/'LICENSE'
        self.license.write_bytes(b'test fixture')
        table = self.pack.root/'10_test'/'配置表'/'c_maplandmark__abc_1.csv'
        table.parent.mkdir(parents=True)
        anchors = []
        with table.open('w', encoding='utf8', newline='') as stream:
            out = csv.writer(stream)
            out.writerow(['Key', 'Position'])
            for i in range(1, 20):
                x, y = 20 + i * 50, 10 + i
                out.writerow([i, json.dumps(['FVector', *self.pack.grid.map_to_world(x, y), 0])])
                anchors.append(line(i, 124, x=x+.06, y=y, status='site', sources='wiki'))
        self.raw = make_csv(*anchors, line(31, hint='roof test 0021'), line(32, 59, x=81),
                            line(33, 2, x=88), line(34, 3, x=124))
        self.file.write_bytes(self.raw)
        self.enterContext(patch.multiple(clues, CSV_SHA=hashlib.sha256(self.raw).hexdigest(),
                                         LICENSE_SHA=hashlib.sha256(self.license.read_bytes()).hexdigest()))

    def read(self, image=b'fixture'):
        return clues.load(self.pack, image, self.file)

    def test_only_verified_surface_and_unambiguous_safe_hint(self):
        raw = make_csv(line(1, 1), line(2, status='site', sources='wiki'), line(3, layer='sewer'),
                       line(4, status='removed_on_tracker'), line(5, hint='10123'),
                       line(6, hint='0012 0034'), line(7, 2, hint='0012'), line(8, hint='stairs 0002'))
        markers, _, _ = clues._read(raw, grid())
        self.assertEqual(list(markers), ['SP5', 'SP6', 'SP7', 'SP8'])
        self.assertEqual([p.code for p in markers.values()], ['', '', '', '0002'])
        self.assertEqual(markers['SP8'].access, '楼梯附近')

    def test_reject_invalid_id_source_or_position(self):
        for bad in (line(1), line(2, sources='other'), line(2, x='nan'), line(2, y=4096)):
            self.assertRaises(ValueError, clues._read, make_csv(line(1), bad), grid())

    def test_reject_mismatch_without_writing(self):
        for path in (self.license, self.file):
            data = path.read_bytes()
            path.write_bytes(data+b'!')
            self.assertRaises(ValueError, self.read)
            path.write_bytes(data)
        _, anchors, _ = clues._read(self.raw, grid())
        for wrong in (anchors[:-1], [anchors[1], *anchors[1:]], [(70.11, 11), *anchors[1:]]):
            self.assertRaises(ValueError, clues._check_alignment, self.pack, wrong)
        self.assertFalse(list(self.file.parent.glob('*.json')))

    def test_filter_related_and_progress_are_independent(self):
        catalog = self.read()
        point, = catalog.search('0021', kind='有四位线索')
        self.assertEqual(point.access, '屋顶')
        self.assertEqual([p.key for p in catalog.related(point)], ['SP32', 'SP33'])
        self.assertEqual(catalog.search(pose=(126, 52, 0))[0].key, 'SP34')
        self.assertFalse(catalog.path.exists())
        catalog.mark(point.key, True, False)
        self.assertIn(point, self.read().search(unfinished=True))
        self.assertIn(point.key, self.read().arrived)
        catalog.mark(point.key, False, True)
        self.assertNotIn(point, self.read().search(unfinished=True))
        self.assertNotIn(point.key, self.read().arrived)
        self.assertNotIn(point.key, self.read(b'other map').completed)
        self.assertNotIn(point.code, catalog.path.read_text('utf8'))

    def collect_table(self, *rows):
        path = self.pack.root / '99_test' / '配置表' / 'p_worldcollectobjtable__local.csv'
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('w', encoding='utf8', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(['ID', 'TemplateID', 'CollectType', 'PosX', 'PosY', 'PosZ',
                             'CollectUnlockType', 'UnlockParam'])
            for i, (kind, x, z, flag, param) in enumerate(rows):
                writer.writerow([i, kind, 1, *self.pack.grid.map_to_world(x, 50), z, flag, param])
        self.enterContext(patch.object(clues, 'COLLECT_SHA', hashlib.sha256(path.read_bytes()).hexdigest()))
        return path

    def test_single_match_reports_height_and_independent_unlock_fields(self):
        before = self.read()
        before.mark('SP33', True, False)
        for flag, param in (('2', ''), ('', '[1]')):
            with self.subTest(flag=flag):
                self.collect_table((200, 88, 504, flag, param), (201, 124, 0, '', ''))
                catalog = self.read()
                point, = catalog.search(kind=clues.WITH_CONDITION)
                self.assertEqual((point.key, point.world_z), ('SP33', 504))
                self.assertIn('有解锁条件', point.hint)
                other = catalog.items['SP34']
                self.assertEqual(other.world_z, 0)
                self.assertIn('仍须现场核对', other.hint)
                self.assertNotIn('免费', other.hint)
                self.assertEqual(catalog.path, before.path)
                self.assertEqual(catalog.arrived, {'SP33'})

    def test_ambiguous_coordinates_wrong_type_and_out_of_range_stay_unknown(self):
        for rows in [[(200, 88), (201, 88)], [(200, 105)], [(201, 88)], [(200, 63)]]:
            with self.subTest(rows=rows):
                self.collect_table(*[(kind, x, 500*n, '2', '') for n, (kind, x) in enumerate(rows)])
                catalog = self.read()
                self.assertFalse(catalog.search(kind=clues.WITH_CONDITION))
                self.assertTrue(all(p.world_z is None and p.unlock_field is None for p in catalog.items.values()))
                self.assertFalse(catalog.path.exists())

    def test_hidden_chest_prevents_surface_enrichment_but_is_not_displayed(self):
        self.collect_table((200, 88, 504, '2', ''))
        for other in (line(35, 3, x=88.5, layer='sewer'), line(35, 2, x=88, status='site', sources='wiki')):
            with self.subTest(other=other):
                self.file.write_bytes(self.raw + make_csv(other).split(b'\n', 1)[1])
                digest = hashlib.sha256(self.file.read_bytes()).hexdigest()
                with patch.object(clues, 'CSV_SHA', digest):
                    catalog = self.read()
                self.assertNotIn('SP35', catalog.items)
                self.assertEqual(catalog.box_count, 2)
                self.assertIsNone(catalog.items['SP33'].world_z)
                self.assertIsNone(catalog.items['SP33'].unlock_field)
                self.assertFalse(catalog.search(kind=clues.WITH_CONDITION))

    def test_unavailable_or_changed_table_preserves_browsing(self):
        before = self.read()
        table = self.collect_table((200, 88, 15, '1', ''))
        table.write_bytes(table.read_bytes() + b'!')
        self.assertEqual(self.read().items, before.items)
        self.assertFalse(self.read().path.exists())

    def test_failed_update_and_external_changes_are_preserved(self):
        first = self.read()
        stale = self.read()
        with patch.object(clues, 'atomic_write_json', side_effect=OSError):
            self.assertRaises(OSError, first.mark, 'SP31', True, True)
        self.assertEqual(first.arrived, set())
        first.mark('SP32', True, False)
        self.assertRaises(ValueError, stale.mark, 'SP33', False, True)
        self.assertEqual(self.read().arrived, {'SP32'})
        first.path.write_text('{"unknown":false}', encoding='utf8')
        self.assertRaises(ValueError, self.read)
