"""在内存中生成最小资料包，核对缺失、冲突和损坏。"""
import json
import sys
from contextlib import redirect_stderr
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from tools.grid_layout import inspect, main


def _zip(rows):
    stream = BytesIO()
    with ZipFile(stream, 'w') as archive:
        for name, body in rows:
            archive.writestr(name, body)
    return stream.getvalue()


def _pack(*, copies=1, damage=False, repeated=False, door_yaw=None):
    record = {'CollectUnlockType': 2, 'UnlockParam': ['401']}
    data = json.dumps({'Rows': {'1': record}})
    if repeated:
        data = data.replace('"Rows":', '"Rows": {}, "Rows":')
    chest = _zip([('12_宝箱与探索点/configs/p_worldcollectobjtable__a.json', data)])
    obj = {'Type': 'SPPuzzleContainer', 'Properties': {'InstanceID': 4, 'PuzzleObjects': [{'PuzzleObjectID': 1}]}}
    puzzle = _zip([('13_解谜与机关/json/puzzle_container/a.json', json.dumps({'Exports': [obj] * copies}))])
    rows = [('分包/12_a.zip', chest), ('分包/13_b.zip', puzzle)]
    if door_yaw is not None:
        header = ['虚拟路径', '组件类型', '网格引用'] + [
            'World_' + key + axis for key in ('Rot', 'Scale', 'Translate')
            for axis in ('XYZW' if key == 'Rot' else 'XYZ')]
        data = ["/SP_OW_Main/test", "StaticMeshComponent", "Mesh.SM_Int_Gen_Puzzle_PoweredDoor_A_Metal_01'",
                "0", "0", str(door_yaw), "0", "1", "1", "1", "12", "13", "14"]
        main = _zip([('01_大世界地图/全库场景组件_t.csv', ','.join(header)+'\n'+','.join(data))])
        rows.append(('分包/01_c.zip', main))
    manifest = '\n'.join(f'{sha256(data).hexdigest()}  {name}' for name, data in rows)
    if damage:
        rows[0] = rows[0][0], chest + b'?'
    return BytesIO(_zip(rows + [('SHA256SUMS.txt', manifest)]))


class ArchiveTest(TestCase):
    def test_other_types_have_no_coordinates(self):
        result = inspect(_pack())
        self.assertEqual(result['核对结果'], {'其他类型或几何待核实': 1})
        self.assertNotIn('本机候选坐标', result)

    def test_ambiguous_versions_are_not_ranked(self):
        result = inspect(_pack(copies=2), positions=True)
        self.assertEqual(result['核对结果'], {'容器有多个版本': 1})
        self.assertEqual(result['本机候选坐标'], {})

    def test_reject_corruption_and_duplicate_fields(self):
        for data in [_pack(damage=True), _pack(repeated=True)]:
            with self.assertRaises(ValueError):
                inspect(data)

    def test_corrupt_deflate_stream_reports_cli_error(self):
        stream = BytesIO()
        with ZipFile(stream, 'w', compression=ZIP_DEFLATED) as archive:
            archive.writestr('SHA256SUMS.txt', 'a'*64 + '  分包/12_a.zip')
            offset = archive.getinfo('SHA256SUMS.txt').header_offset
        # 首个 DEFLATE 块使用保留块类型，保留有效的 ZIP 索引和本地文件头。
        data = bytearray(stream.getvalue())
        data[offset + 30 + len('SHA256SUMS.txt')] = 0x07
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'private.zip'
            path.write_bytes(data)
            errors = StringIO()
            with patch.object(sys, 'argv', ['grid_layout', str(path)]), redirect_stderr(errors), \
                    self.assertRaises(SystemExit) as error:
                main()
            self.assertEqual(error.exception.code, 2)
            self.assertIn('无法核对本机资料', errors.getvalue())
            self.assertNotIn(str(path), errors.getvalue())

    def test_gate_scan_is_opt_in_and_validates_frame_rotation(self):
        self.assertNotIn('同款门框', inspect(_pack(door_yaw=0)))
        summary = inspect(_pack(door_yaw=1), gates=True)
        self.assertEqual(summary['同款门框'], 1)
        self.assertEqual(summary['电门布局候选'], 0)
        self.assertNotIn('本机电门坐标', summary)
        with self.assertRaises(ValueError):
            inspect(_pack(door_yaw=0), gates=True)
