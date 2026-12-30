"""隔离便携目录中的合成资料：不含真实游戏地图、坐标、点位或名字。"""
import csv
import json
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import TestCase
from unittest.mock import Mock, patch

import cv2
import numpy as np

from src.daily_flow.modules import atlas_icons as icons, atlas_points, harvest_materials
from src.daily_flow.modules.exploration import pack
from tests.test_explore_map import write_pack
from tools import gather_resource as resources


def fixture(base, name='fixture_' + pack.SUPPORTED_VERSION):
    root = write_pack(base, name)

    def table(section, stem, fields, rows):
        folder = root / (section + '_测试') / '配置表'
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / (stem + '__aaaa_0.csv')).open('w', encoding='utf-8-sig', newline='') as out:
            writer = csv.writer(out)
            writer.writerow(fields.split())
            writer.writerows(rows)

    position = json.dumps(['FVector', 705, -567.5, 0])
    table('10','c_mapregioninfo_sp','Key TileIDList',[('region','[11]')])
    table('99','c_subregiondata','Key NameID',[('region','area-name')])
    table('10','c_maplandmark','Key MapID Position TextID',[('landmark','region',position,'landmark-name')])
    table('10','c_mapicontable','Key IconPath',[('8','fixture.icon')])
    table('13','p_functionalnpctable_main','Key MapID Type Position TemplateID NPCInfoID',
          [('port','region','106',position,'241406001','13')])
    table('13','c_functionalnpcinfo','Key TransmitID NameID IconID',[('13','port','port-name','8')])
    table('05','c_worlddungeonnpctable','Key TeleportPointID UnLockInfoID',[])
    table('02','c_horseracetrack','Key TeleportPointID TrackName',[])
    table('99','p_ductinstanceobject','Key TeleportPointID SubRegionID Location',[])
    table('20','p_collectiontable','Key UUID DropID LiquidValue',[('1','entry','["1"]','')])
    table('16','c_interactingobjectentrytable','Key InteractingActorTypeID StateLoaderTypeID',
          [('entry','actor','state')])
    table('16','c_interactingactortypetable','Key TargetActorPath',
          [('actor','/Synthetic/BP_InteractableActorCollectableNormal_Fixture01')])
    table('16','c_interactingobjecttypetable','Key StateLoaderPath',[('state','fixture.state')])
    table('99','p_droptable_system','Key SubDrops FixedDrop',[('1','','["41030001=1"]')])
    table('09','c_itemuitable','Key Name',[('41030001','material-name')])
    table('99','p_worldcollectobjtable','Key BlockID TemplateID PosX PosY PosZ',
          [('point','region','1','705','-567.5','0')])
    table('92','c_zh','Key TransInfo',[
        ('area-name','合成区'),('port-name','合成入口'),('landmark-name','合成标记'),('material-name','合成素材')])
    return root


class GatherResourceTests(TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.base = Path(td.name)
        self.source = fixture(self.base)
        self.store = self.base / 'portable' / 'data' / 'apps' / 'ok-sp' / 'working' / 'configs' / 'gather_resources'
        self.target = self.store / atlas_points.ROOT.name

    def install(self, **kw):
        return resources.install(self.source, self.store, local_only=True, **kw)

    def table(self, stem):
        return next(self.source.glob('*/配置表/' + stem + '__aaaa_0.csv'))

    def test_only_equivalent_variants_are_collapsed_during_import(self):
        npc = self.table('p_functionalnpctable_main')
        item = self.table('c_itemuitable')
        labels = self.table('c_zh')
        with npc.open('a', newline='', encoding='utf8') as stream:
            csv.writer(stream).writerow(('other', 'region', '101', json.dumps(['FVector', 707, 0, 0]), '1', '0'))
        with item.open('a', newline='', encoding='utf8') as stream:
            csv.writer(stream).writerow(('999', 'unused'))
        for i in range(3):
            npc.with_name(f'p_functionalnpctable_main__bbbb_{i}.csv').write_bytes(
                npc.read_bytes().replace(b'707', b'709'))
        item.with_name('c_itemuitable__bbbb_0.csv').write_bytes(item.read_bytes().replace(b'unused', b'other'))
        labels.with_name('c_zh__bbbb_0.csv').write_bytes(labels.read_bytes())
        before = {p: p.read_bytes() for p in self.source.rglob('*.csv')}
        self.icon()
        result = self.install()
        self.assertEqual((result['ports_with_icon_template'], result['materials']), (1, 1))
        self.assertEqual(before, {p: p.read_bytes() for p in self.source.rglob('*.csv')})
        for stem in ('p_functionalnpctable_main', 'c_itemuitable', 'c_zh'):
            self.assertEqual(len(list(self.target.glob('*/配置表/' + stem + '__*.csv'))), 1)
        self.assertTrue(resources.status(self.store)['catalog_ready'])
        installed = self.target / item.relative_to(self.source)
        installed.with_name('c_itemuitable__cccc_0.csv').write_bytes(installed.read_bytes())
        with self.assertRaises(resources.GatherResourceError):
            resources.status(self.store)
        with self.assertRaises(ValueError):
            atlas_points.table_path(self.target, '09', 'c_itemuitable')

    def test_only_teleport_extra_info_affects_duplicate_table_equivalence(self):
        npc = self.table('p_functionalnpctable_main')
        variant = npc.with_name('p_functionalnpctable_main__bbbb_0.csv')
        with npc.open(encoding='utf-8-sig', newline='') as stream:
            header, pin = csv.reader(stream)

        def write(path, offset, other):
            with path.open('w', encoding='utf-8-sig', newline='') as stream:
                csv.writer(stream).writerows([
                    [*header, 'ExtraInfo'], [*pin, offset],
                    ['other', 'region', '101', pin[3], '1', '0', other],
                ])

        offset = 'Pos=(X=100,Y=20,Z=3);Rot=(Pitch=0,Yaw=30,Roll=0)'
        write(npc, offset, 'one')
        write(variant, offset, 'two')
        self.assertTrue(self.install()['catalog_ready'])
        installed = self.target / npc.relative_to(self.source)
        before = installed.read_bytes()
        for changed in (offset.replace('X=100', 'X=101'), ''):
            with self.subTest(extra=changed):
                write(variant, changed, 'two')
                with self.assertRaisesRegex(resources.GatherResourceError, '内容冲突'):
                    self.install(replace=True)
                self.assertEqual(installed.read_bytes(), before)

    def test_conflicting_or_broken_variants_never_replace_installed_catalog(self):
        self.install()
        for stem, old, new in (
            ('p_functionalnpctable_main', b'705', b'706'),
            ('p_functionalnpctable_main', b'106', b'101'),
            ('p_functionalnpctable_main', b'241406001', b'241406002'),
            ('c_itemuitable', b'material-name', b'changed-name'),
            ('c_itemuitable', b'41030001', b'41030002'),
            ('c_itemuitable', b'Name', b'Key'),
            ('c_itemuitable', b'material-name', b'material-name,extra'),
            ('c_itemuitable', b'material-name', b'material-name\n41030001,material-name'),
            ('c_zh', '合成素材'.encode(), '合成物品'.encode()),
            ('p_droptable_system', b'', b''),
        ):
            with self.subTest(stem=stem, old=old, new=new):
                source = self.table(stem)
                variant = source.with_name(stem + '__bbbb_0.csv')
                content = source.read_bytes()
                self.assertIn(old, content)
                variant.write_bytes(content.replace(old, new))
                with self.assertRaises(resources.GatherResourceError):
                    self.install(replace=True)
                variant.unlink()
                self.assertTrue(resources.status(self.store)['catalog_ready'])

    def test_extra_candidates_count_towards_budget_and_cannot_cross_folders(self):
        original = self.table('c_itemuitable')
        variant = original.with_name('c_itemuitable__bbbb_0.csv')
        _, _, _, total = resources._input_files(self.source)
        variant.write_bytes(original.read_bytes())
        with patch.object(resources, 'TOTAL_LIMIT', total):
            with self.assertRaisesRegex(resources.GatherResourceError, '总大小'):
                self.install()
        other = self.source / '09_另一个目录' / '配置表'
        other.mkdir(parents=True)
        variant.rename(other / variant.name)
        with self.assertRaises(resources.GatherResourceError):
            self.install()
        self.assertFalse(self.target.exists())

    def test_unselected_candidate_with_windows_reparse_flag_is_rejected(self):
        original = self.table('c_itemuitable')
        # 导入会规范化源目录。用另一种路径写法覆盖 Windows 临时目录短名与长名不一致的情况。
        variant = original.parent / '..' / original.parent.name / 'c_itemuitable__bbbb_0.csv'
        variant.write_bytes(original.read_bytes())
        lstat = Path.lstat
        flagged_files = []

        def flagged(path):
            info = lstat(path)
            if path.name == variant.name and path.samefile(variant):
                flagged_files.append(path)
                return Mock(st_mode=info.st_mode, st_file_attributes=resources.stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return info

        with patch.object(Path, 'lstat', flagged), self.assertRaises(resources.GatherResourceError) as caught:
            self.install()
        self.assertTrue(flagged_files, '必须实际检查未选中的重复候选')
        self.assertEqual(caught.exception.code, 'unsafe')
        self.assertFalse(self.store.exists())

    def icon(self, name=icons.PIN):
        path = self.source / '10_地图与探索' / '图片' / (name + '__aaaa_0.png')
        picture = np.zeros((64, 64, 4), dtype=np.uint8)
        cv2.line(picture, (6, 51), (30, 8), (250, 180, 65, 255), 7)
        cv2.line(picture, (30, 8), (56, 48), (200, 140, 45, 255), 5)
        cv2.circle(picture, (35, 37), 6, (238, 220, 70, 255), -1)
        ok, data = cv2.imencode('.png', picture)
        self.assertTrue(ok)
        path.write_bytes(data.tobytes())
        return path, picture

    def test_only_referenced_icon_reaches_actual_recognizer(self):
        expected, picture = self.icon()
        unrelated, _ = self.icon('T_Navigation_Unused')
        result = self.install()
        self.assertTrue((self.target / expected.relative_to(self.source)).is_file())
        self.assertFalse((self.target / unrelated.relative_to(self.source)).exists())
        self.source.rename(self.source.with_name('removed_source'))
        port = next(iter(atlas_points.selectable(self.target).values()))
        self.assertEqual((result['ports_with_icon_template'], result['ports_without_icon_template']), (1, 0))
        self.assertEqual(resources.status(self.store)['ports_with_icon_template'], 1)
        # Feed an independently composed synthetic screen to the production matcher.
        frame = np.full((240, 320, 3), 105, dtype=np.uint8)
        a = picture[..., 3:4].astype(float) / 255
        frame[88:152, 128:192] = picture[..., :3] * a + 105 * (1-a)
        state, point = icons.recognize(self.target, frame, port, (160, 120))
        self.assertEqual(state, icons.OPEN)
        self.assertLessEqual(max(abs(point[0]-160), abs(point[1]-120)), 2)

    def test_partial_coverage_uses_actual_facility_reference(self):
        def append(stem, row):
            path = next(self.source.glob('*/配置表/' + stem + '__*.csv'))
            with path.open('a', newline='', encoding='utf8') as writer:
                csv.writer(writer).writerow(row)
        append('p_functionalnpctable_main', ('facility','region','106',json.dumps(['FVector',705,-567.5,0]),
                                            '241406002','14'))
        append('c_functionalnpcinfo', ('14','facility','port-name','9'))
        append('c_mapicontable', ('9','Fixture.T_Navigation_Fixture_Facility'))
        self.icon('T_Navigation_Fixture_Facility')
        absent, _ = self.icon('T_Navigation_NotReferenced')
        result = self.install()
        self.assertEqual((result['ports'], result['ports_with_icon_template'], result['ports_without_icon_template']),
                         (2, 1, 1))
        self.assertFalse((self.target / absent.relative_to(self.source)).exists())
        targets = {port['kind']: port for port in atlas_points.selectable(self.target).values()}
        self.assertTrue(icons.has_template(self.target, targets['facility']))
        self.assertFalse(icons.has_template(self.target, targets['pin']))

    def test_missing_template_keeps_catalog_but_never_selects_or_drags(self):
        from src.daily_flow.modules import atlas_travel
        result = self.install()
        self.assertTrue(result['catalog_ready'])
        self.assertEqual((result['ports_with_icon_template'], result['ports_without_icon_template']), (0, 1))
        self.assertIn('缺少图标', result['icon_hint'])
        port = next(iter(atlas_points.selectable(self.target).values()))
        atlas = object.__new__(atlas_travel.Atlas)
        atlas.view, atlas.seek, atlas.page = Mock(), Mock(), Mock()
        with patch.object(atlas_points, 'ROOT', self.target):
            self.assertEqual(atlas.try_direct(port), icons.NO_TEMPLATE)
            with self.assertRaisesRegex(RuntimeError,'入口图标模板'):
                atlas.travel(port)
        atlas.view.assert_not_called()
        atlas.seek.assert_not_called()
        self.assertFalse(atlas.page.mock_calls)

    def test_bad_or_ambiguous_requested_template_preserves_previous_install(self):
        icon, _ = self.icon()
        self.install()
        before = icon.read_bytes()
        installed = self.target / icon.relative_to(self.source)
        icon.write_bytes(b'not a png')
        with self.assertRaisesRegex(resources.GatherResourceError, '入口图标'):
            self.install(replace=True)
        self.assertEqual(installed.read_bytes(), before)
        icon.write_bytes(before)
        icon.with_name(icons.PIN + '__bbbb_1.png').write_bytes(before)
        with self.assertRaisesRegex(resources.GatherResourceError, '入口图标重复'):
            self.install(replace=True)
        self.assertEqual(installed.read_bytes(), before)

    def test_cli_reads_installed_catalog_without_original_directory(self):
        (self.source / 'private.txt').write_text('not imported')
        script = Path(__file__).resolve().parents[1] / 'tools' / 'map_resource.py'
        def call(*args):
            return subprocess.run([sys.executable, '-X', 'utf8', str(script), '--store', str(self.store), *args],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding='utf8', check=False)
        missing = call('gather-status')
        self.assertEqual(missing.returncode, 2, missing.stderr)
        result = call('import-gather', str(self.source), '--local-only')
        self.assertEqual(result.returncode, 0, result.stderr)
        parsed = json.loads(result.stdout)
        self.assertEqual((parsed['materials'], parsed['ports']), (1, 1))
        self.assertFalse(parsed['navigation_included'])
        self.assertNotIn(str(self.base), result.stdout + result.stderr)
        self.assertFalse((self.target / 'private.txt').exists())
        self.source.rename(self.source.with_name('offline'))
        result = call('gather-status')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)['catalog_ready'])
        self.assertIn('合成素材', harvest_materials.breakthrough_materials(self.target))
        self.assertEqual(len(atlas_points.selectable(self.target)), 1)

    def test_portable_layout_default_cli_does_not_use_source_checkout(self):
        # 实际发行流程也用包内 python.exe 执行测试，覆盖源码工作目录之外的缺省安装路径。
        self.icon()
        repo = Path(__file__).resolve().parents[1]
        working = self.store.parents[1]
        files = ('tools/map_resource.py','tools/gather_resource.py','src/__init__.py',
                 'src/daily_flow/__init__.py','src/daily_flow/contracts.py','src/daily.py','src/daily_observation.py',
                 'src/daily_flow/modules/__init__.py','src/daily_flow/modules/atlas_points.py',
                 'src/daily_flow/modules/harvest_materials.py','src/daily_flow/modules/atlas_icons.py',
                 *('src/daily_flow/modules/exploration/'+name+'.py'
                   for name in ('__init__','geo','pack','resources','resource_compat','resource_export','resource_schema','route')))
        for rel in files:
            target = working / rel
            target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(repo/rel,target)

        def run(*args):
            # -I 阻止由外部 PYTHONPATH/源码 checkout 补缺漏文件；使用 CLI 本身定位安装目录。
            return subprocess.run([sys.executable,'-I','-B','-X','utf8',
                                   'tools/map_resource.py',*args],cwd=working,
                                  stdout=subprocess.PIPE,stderr=subprocess.PIPE,encoding='utf8',check=False)
        result = run('import-gather',str(self.source),'--local-only')
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertTrue(self.target.is_dir())
        result = run('gather-status')
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertTrue(json.loads(result.stdout)['catalog_ready'])
        self.assertFalse(json.loads(result.stdout)['navigation_included'])
        self.assertEqual(json.loads(result.stdout)['ports_with_icon_template'], 1)

    def test_no_authorization_no_copy_and_no_config(self):
        with self.assertRaisesRegex(resources.GatherResourceError, 'local-only'):
            resources.install(self.source, self.store)
        self.assertFalse(self.store.exists())

    def test_missing_and_wrong_version_no_target(self):
        (self.source / '20_测试' / '配置表' / 'p_collectiontable__aaaa_0.csv').unlink()
        with self.assertRaises(resources.GatherResourceError):
            self.install()
        self.assertFalse(self.target.exists())
        wrong = fixture(self.base, 'fixture_20000101_000000')
        with self.assertRaises(resources.GatherResourceError) as caught:
            resources.install(wrong,self.store,local_only=True)
        self.assertEqual(caught.exception.code, 'version')

    def test_bad_png_or_csv_keeps_old_import(self):
        self.install()
        original = (self.target / '09_测试' / '配置表' / 'c_itemuitable__aaaa_0.csv').read_bytes()
        image = next((self.source / '10_地图与探索' / '图片').glob('*.png'))
        data = image.read_bytes()
        image.write_bytes(data[:24])  # 通过首部但无法解码
        with self.assertRaises(resources.GatherResourceError):
            self.install(replace=True)
        image.write_bytes(data)
        bad = self.source / '09_测试' / '配置表' / 'c_itemuitable__aaaa_0.csv'
        bad.write_text('bad,header\nwrong,data\n', encoding='utf8')
        with self.assertRaises(resources.GatherResourceError):
            self.install(replace=True)
        self.assertEqual((self.target / '09_测试' / '配置表' / bad.name).read_bytes(),original)
        self.assertTrue(resources.status(self.store)['catalog_ready'])

    def test_existing_requires_explicit_replace_and_commit_failure_restores(self):
        self.install()
        with self.assertRaises(resources.GatherResourceError) as caught:
            self.install()
        self.assertEqual(caught.exception.code,'exists')
        replace = resources.os.replace
        def fail_commit(src, dst):
            if Path(src).name == self.target.name and Path(dst) == self.target:
                raise OSError('private error')
            return replace(src, dst)
        with patch.object(resources.os,'replace',side_effect=fail_commit):
            with self.assertRaises(resources.GatherResourceError) as caught:
                self.install(replace=True)
        self.assertNotIn('private error',str(caught.exception))
        self.assertTrue(resources.status(self.store)['catalog_ready'])
        self.assertTrue(self.install(replace=True)['imported'])

    def test_symlink_outside_is_rejected(self):
        victim = self.source / '09_测试' / '配置表' / 'c_itemuitable__aaaa_0.csv'
        outside = self.base / 'outside.csv'
        victim.rename(outside)
        try:
            victim.symlink_to(outside)
        except OSError:
            self.skipTest('平台未允许创建合成符号链接')
        with self.assertRaises(resources.GatherResourceError) as caught:
            self.install()
        self.assertEqual(caught.exception.code,'unsafe')
        self.assertFalse(self.target.exists())
        self.assertTrue(outside.exists())

    def test_source_nested_in_installed_directory_does_not_replace_parent(self):
        self.install()
        nested = fixture(self.target, 'nested_' + pack.SUPPORTED_VERSION)
        with self.assertRaises(resources.GatherResourceError) as caught:
            resources.install(nested,self.store,local_only=True,replace=True)
        self.assertEqual(caught.exception.code,'unsafe')
        self.assertTrue(nested.exists())
        self.assertTrue(resources.status(self.store)['catalog_ready'])

    def test_installed_csv_replaced_with_link_is_not_read(self):
        self.install()
        victim = self.target / '09_测试' / '配置表' / 'c_itemuitable__aaaa_0.csv'
        outside = self.base / 'external.csv'
        victim.rename(outside)
        try:
            victim.symlink_to(outside)
        except OSError:
            self.skipTest('平台未允许创建合成符号链接')
        harvest_materials.materials.cache_clear()
        with self.assertRaises(ValueError):
            harvest_materials.materials(self.target)
        with self.assertRaises(resources.GatherResourceError):
            resources.status(self.store)

    def test_total_limit_and_duplicate_tables(self):
        with patch.object(resources,'TOTAL_LIMIT',1):
            with self.assertRaises(resources.GatherResourceError):
                self.install()
        bad = self.source / '09_测试' / '配置表' / 'c_itemuitable__bbbb_0.csv'
        bad.write_text('no',encoding='utf8')
        with self.assertRaises(resources.GatherResourceError):
            self.install()
        self.assertFalse(self.target.exists())

    def test_default_target_is_in_protected_configs(self):
        self.assertEqual(atlas_points.ROOT.relative_to(Path(__file__).resolve().parents[1]).parts,
                         ('configs','gather_resources','版本_' + pack.SUPPORTED_VERSION))
