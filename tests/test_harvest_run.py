"""只读实机帧、解包地形和虚拟移动驱动。无游戏输入。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
from math import dist

import cv2
import numpy as np

from src.daily_flow.modules import harvest_run as hr, harvest_locate as loc, harvest_walk as hw
from src.resolution import normalize_frame
from tests.test_harvest_walk import City


@skipUnless(hr.atlas_points.ROOT.is_dir(), '未安装本地资料')
class AutoTests(TestCase):
    def setUp(self):
        self.city = w = City(yaw=37)
        w.executor.can_capture = lambda: True
        w.info_set, w.note = Mock(), w.say
        w.is_background = w.is_child_session = False
        self.run = hr.Run(w, w, SimpleNamespace(assert_valid=Mock()))
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.enterContext(patch.object(hr.gather_route, 'ROOT', Path(self.temp.name)))

    def test_real_stills(self):
        from tools.offline_replay import _features
        from src.daily_flow.modules import pc_ui
        features = _features()
        self.city.in_world = lambda frame, mode: pc_ui.read_pc(frame,None,features,mode).page == 'reward_home'
        count = 0
        for folder, stamp, expected in [
            ('screenshots/error','2026-12-25_09-34', (4194,967)),
            ('../../ok-sp-http-update/data/apps/ok-sp/working/screenshots/error','2026-12-25_21-50',(4046,1009)),
            ('../../ok-sp-http-update/data/apps/ok-sp/working/screenshots/error','2026-12-25_21-03',None)]:
            for f in Path(folder).glob(stamp+'*original.png'):
                count += 1
                frame = normalize_frame(cv2.imdecode(np.fromfile(f,np.uint8),1))
                self.city.get_frame = lambda **kw:frame.copy()
                self.run.locator = loc.Locator(self.run.ground)
                self.assertIsNone(self.run.sample())
                actual = self.run.sample()
                if expected:
                    self.assertLess(dist(expected,self.run.pose[:2]),2)
                    self.assertIsNotNone(actual)
                else:
                    self.assertIsNone(actual)
        if not count:
            self.skipTest('此机没有存档截图')

    def test_end_to_end(self):
        run, w = self.run, self.city
        name = '金枝槲寄生'
        item, ranked = hr.choose(hr.harvest_materials.materials()[name], run.ports, None)
        entry, start = ranked[0]
        w.point = (start[0]*run.unit,-start[1]*run.unit)
        run.open_map = Mock()
        run.atlas = Mock()
        run.atlas.try_direct.return_value = None
        run.world = lambda frame: True
        def frame(**kw):
            view = np.full((1080,1920,3), 60, np.uint8)
            tile = loc._projection(run.ground, (w.point[0]/run.unit,-w.point[1]/run.unit),w.heading,0)
            view[75:208,124:257] = (tile*.65+24).astype(np.uint8)[:,:,None]
            return view
        w.get_frame = frame
        with patch.object(hw,'PlayerInput') as person,patch.object(hw,'monotonic',lambda:w.now):
            person.return_value.__enter__.return_value.acting.return_value=False
            run.collect(name,1,2)
        run.atlas.try_direct.assert_called_once_with(entry)
        self.assertLessEqual(dist(w.point,(item['u']*run.unit,-item['v']*run.unit)),2.7)
        self.assertEqual(run.visits[0][-1],'已靠近')
        self.assertFalse(w.held)
        self.assertTrue((Path(self.temp.name)/'最近一次材料采集.csv').exists())

    def test_no_direct_fallback(self):
        r = self.run
        r.open_map, r.locate, r.atlas = Mock(), Mock(), Mock()
        r.atlas.try_direct.side_effect = ['图钉未开启','只显示前往',None]
        item, ordered = hr.choose(hr.harvest_materials.materials()['小罐螺'], r.ports,None)
        self.assertEqual(r.jump(item,ordered,None),ordered[2][0]['title'])
        r.locate.assert_called_once_with(ordered[2][1])
        self.assertEqual(len(r.excluded),2)

    def test_height_and_distance(self):
        p = dict(x=0.,y=0.,z=0.,u=0.,v=0.)
        near = dict(x=0.,y=0.,z=4000.)
        level = dict(x=500.,y=0.,z=0.)
        _, ordered = hr.choose([p],[(near,(0.,0.)),(level,(12.8,0.))],None)
        self.assertEqual(ordered[0][0],level)

    def test_old_food_selection_cannot_move(self):
        self.run.open_map = Mock()
        with self.assertRaisesRegex(RuntimeError,'突破素材'):
            self.run.collect('强身健体鲜奶',3,2)
        self.run.open_map.assert_not_called()

    def test_bad_selection_no_movement(self):
        self.run.open_map = Mock()
        with self.assertRaises(RuntimeError):
            self.run.collect('未选择',1,2)
        self.run.open_map.assert_not_called()

    def test_reject_wrong_landing(self):
        tracker = loc.Locator(self.run.ground,(1300.,1500.))
        f = np.full((1080,1920,3),60,np.uint8)
        tile = loc._projection(self.run.ground,(4194,967),90,0)
        f[75:208,124:257] = (tile*.65+24).astype(np.uint8)[:,:,None]
        for _ in range(3):
            self.assertIsNone(tracker.sample(f.copy()))

    def test_auto_map_key_once(self):
        run = self.run
        run.atlas = Mock()
        run.atlas.page.ready.side_effect = [False,False,True]
        run.world = Mock(return_value=True)
        self.city.open_harvest_map = Mock(side_effect=lambda check,guard:(check(),guard()))
        run.open_map()
        self.city.open_harvest_map.assert_called_once()

    def test_locked_without_click(self):
        atlas = hr.atlas_travel.Atlas(self.city,self.city,self.run.lease,Mock(),Mock())
        atlas.view,atlas.seek = Mock(),Mock()
        atlas.page = Mock()
        atlas.icon = Mock(return_value=(hr.atlas_travel.icons.CLOSED,(640,480),Mock()))
        self.assertEqual(atlas.try_direct(self.run.ports[0][0]),hr.atlas_travel.icons.CLOSED)
        atlas.page.select.assert_not_called()

    def test_three_blocks_stop_and_no_retry_loop(self):
        run = self.run
        item, ranked = hr.choose(hr.harvest_materials.materials()['金枝槲寄生'], run.ports, None)
        run.pose = (*ranked[0][1], 0)
        run.last_port = ranked[0][0]['code']
        run.jump = Mock(return_value='模拟传送')
        with patch.object(hw,'Walker') as walker:
            walker.return_value.go.return_value = False
            with self.assertRaisesRegex(RuntimeError,'连续三个点'):
                run.collect('金枝槲寄生',5,2)
            self.assertEqual(len({r[1] for r in run.visits}),3)
            self.assertEqual(walker.return_value.go.call_count,3)

    def test_each_material_uses_nearest_start(self):
        for targets in hr.harvest_materials.materials().values():
            first, ordered = hr.choose(targets,self.run.ports,None)
            self.assertEqual(hr.separation(first,ordered[0][0]),
                             min(hr.separation(p,r) for p in targets for r,_ in self.run.ports))

    def test_manual_markers_follow_player_and_ignore_missing_plant(self):
        from src.harvest_overlay import nearby_markers
        item = dict(reach=50,markers=((0,0),(90,0),(101,0)))
        self.assertEqual(nearby_markers(item,(0,0),.5),[(0,(0,0)),(45,(90,0))])
        self.assertEqual(nearby_markers(item,(101,0),.5),[(0,(101,0)),(5.5,(90,0))])
        self.assertEqual(nearby_markers(item,(300,0),.5),[])
        name='金枝槲寄生'
        points=hr.visible_materials(name,hr.harvest_materials.breakthrough_materials()[name])
        self.assertNotIn('1104002',{p['id'] for p in points})
        item['markers']=tuple(map(hr.uv,points))
        here=self.run.grid.world_to_map(112372,114029)
        shown=nearby_markers(item,here,self.run.unit)
        self.assertEqual(len(shown),3)
        self.assertAlmostEqual(shown[0][0],19.96,places=1)

    def test_near_only_and_roof_filter(self):
        ports = [(dict(x=0,y=0,z=0), (0,0))]
        normal = dict(x=0,y=0,z=0,u=0,v=0)
        high = dict(normal,z=1800)
        far = dict(normal,x=5100)
        with patch.object(hr.harvest_materials,'materials',return_value={'其他':[normal]*5}):
            self.assertEqual(hr.near_targets('可回收白砂',[normal,high,far],ports,50), [normal])
            self.assertEqual(hr.near_targets('金枝槲寄生',[normal,high,far],ports,50),[normal,high])

    def test_unavailable_ports_never_walk_far(self):
        run = self.run
        run.open_map = Mock()
        run.atlas = Mock()
        run.atlas.try_direct.return_value='图钉未开启'
        with patch.object(hw,'Walker') as walker:
            with self.assertRaisesRegex(RuntimeError,'没有识别到'):
                run.collect('金枝槲寄生',2,2,30)
            walker.return_value.go.assert_not_called()
            self.assertLessEqual(run.atlas.try_direct.call_count,64)

    def test_hard_floor_mismatch_never_becomes_candidate_or_straight_trial(self):
        run = self.run
        target = next(p for p in hr.harvest_materials.materials()['金枝槲寄生'] if p['id']=='1104006')
        entry = next(r for r in hr.atlas_points.selectable().values()
                     if r['code']=='1112462' and r['kind']=='dungeon')
        if not (hr.harvest_nav.ROOT / '采集物楼层分类.csv').exists():
            # 本机导入不包含额外楼层表。仅合成这一条分类，仍按材料、编号和坐标核验。
            floors = {(target['name'], target['id']): (tuple(target[k] for k in 'xyz'), 'roof')}
            self.enterContext(patch.object(hr.harvest_nav, 'floors', return_value=floors))
        self.assertEqual(hr.harvest_nav.floor(target), 'roof')
        self.assertIsNone(hr.harvest_nav.floor(dict(target, z=target['z'] + 1)))
        self.assertGreater(abs(target['z']-entry['z']), 600)
        self.assertLessEqual(hr.separation(target, entry), 50)
        run.ports = [(entry, run.grid.world_to_map(entry['x'],entry['y']))]
        run.cost = None
        run.jump = Mock()
        run.open_map = Mock()
        run.atlas = Mock()
        route = self.enterContext(patch.object(hr.harvest_nav, 'route',
                                             side_effect=AssertionError('硬拒绝后不应调用平面路由')))
        self.assertEqual(run.approaches([target], 50), [])
        route.assert_not_called()
        with patch.object(hr.harvest_materials, 'breakthrough_materials',
                          return_value={'金枝槲寄生':[target]}), \
                patch.object(hw, 'Walker') as walker:
            with self.assertRaisesRegex(RuntimeError, '附近候选'):
                run.collect('金枝槲寄生', 1, 2, reach=50, avoid=0)
            run.jump.assert_not_called()
            run.open_map.assert_not_called()
            run.atlas.try_direct.assert_not_called()
            walker.return_value.go.assert_not_called()
        route.assert_not_called()

    def test_recording_start_skips_none_route_without_crashing(self):
        r = self.run
        target = dict(id='hard-target', name='金枝槲寄生', u=120, v=90,
                      x=47061.05, y=26345.85, z=38145.1)
        entry = dict(id='hard-entry', code='1112462', title='测试入口',
                     x=47061.05, y=26345.85, z=30200.0)
        pos = (100., 100.)
        pair = ((False, 1., 1.), target, entry, pos)
        r.candidates = Mock(return_value=([target], [pair]))
        r.route_from = Mock(return_value=None)
        r.pose = (*pos, 0.)
        r.current_landing = Mock(return_value=entry['title'])
        r.jump = Mock(return_value=entry['title'])
        with self.assertRaisesRegex(hr.RecordingDone, '没有可用于录制'):
            r.recording_start('金枝槲寄生', 50, 1, hr.atlas_points.NO_TARGET, avoid=0)
        self.assertEqual(r.route_from.call_count, 2)
        r.jump.assert_called_once_with(target, [(entry, pos)])

    def test_collect_skips_none_routes_without_straight_walk(self):
        r = self.run
        target = dict(id='hard-target', name='金枝槲寄生', u=120, v=90,
                      x=12000., y=0., z=1500.)
        entry = dict(id='hard-entry', code='1112462', title='测试入口',
                     x=0., y=0., z=0.)
        pos = (100., 100.)
        pair = ((False, 1., 1.), target, entry, pos)
        r.candidates = Mock(return_value=([target], [pair]))
        r.ports = [(entry, pos)]
        r.pose = (*pos, 0.)
        r.last_port = entry['code']
        r.route_from = Mock(return_value=None)
        r.jump = Mock(return_value=entry['title'])
        with patch.object(hw, 'Walker') as walker:
            with self.assertRaisesRegex(RuntimeError, '没有识别到'):
                r.collect('金枝槲寄生', 1, 2, reach=50, avoid=0)
        self.assertEqual(r.route_from.call_count, 2)
        r.jump.assert_called_once()
        walker.return_value.go.assert_not_called()

    def test_track_does_not_connect_teleports(self):
        from src import harvest_overlay as overlay
        feed=overlay.Feed(0,None)
        feed.update((1,2,3),('goal',))
        feed.update((9,8,7),('goal',))
        self.assertEqual(len(feed.snapshot[-1]),2)
        feed.update(None,None)
        self.assertIsNone(feed.snapshot)
        self.assertFalse(feed.track)

    def test_map_plan_inverts_vertical_axis(self):
        r = self.run
        r.pose, r.unit = (1,2,90), .5
        r.goal = ('goal',)
        r.display = Mock()
        r.show_plan(((.5,-1),(4,-6)),(2,-3),False)
        r.display.assert_called_once_with(r.pose,r.goal,(((1,2),(8,12)),(4,6),False))

    def test_only_elevated_sand_does_not_open_map(self):
        r = self.run
        r.open_map = Mock()
        e = r.ports[0][0]
        p = dict(x=e['x'],y=e['y'],z=e['z'],u=1,v=1,item='41030002')
        data = {'其他':[p]*5,'可回收白砂':[dict(p,z=p['z']+1000)]}
        with patch.object(hr.harvest_materials,'materials',return_value=data):
            with self.assertRaisesRegex(RuntimeError,'均疑似在高处'):
                r.collect('可回收白砂',1,2)
        r.open_map.assert_not_called()

    def test_wait_port_ignores_initial_location_and_missing_capture(self):
        r=self.run
        from src.daily_flow.modules.gather_click import TravelClick
        frames=iter(['world','missing','menu','world','map','world','click','loading','world','world'])
        mouse=TravelClick(0)
        def sample(*,locate):
            self.assertFalse(locate)
            frame=next(frames)
            r.map_seen=frame in ('map','click')
            r.travel_button=(1610,980) if r.map_seen else None
            if frame=='click':
                mouse.last=(hr.monotonic(),1610,980)
            r.record_frame=object() if frame=='world' else None
        r.sample=Mock(side_effect=sample)
        r.current_landing=Mock(side_effect=[None,'入口乙'])
        with patch.object(hr,'sleep'), patch.object(TravelClick,'__enter__',return_value=mouse), patch.object(TravelClick,'__exit__',return_value=False):
            self.assertEqual(r.wait_for_landing(Mock()),'入口乙')
        self.assertEqual(r.sample.call_count,10)
        self.assertEqual(r.current_landing.call_count,2)
        with self.assertRaisesRegex(RuntimeError,'F10'):
            r.wait_for_landing(Mock(side_effect=RuntimeError('F10')))

    def test_manual_park_selection(self):
        r=self.run
        entry,pos=next((p,q) for p,q in r.ports if p['code']=='11132401')
        r.clicked_detail=object()
        r.click_matcher=Mock()
        r.click_matcher.locate.return_value=(1,960-entry['u'],540-entry['v'])
        r.clicked_port=r.selected_port((object(),(960,540)))
        self.assertEqual(r.clicked_port['id'],entry['id'])
        r.pose=(pos[0]+4/r.unit,pos[1],0)
        r.sample=Mock(return_value=r.pose)
        self.assertEqual(r.current_landing(),entry['title'])
        r.pose=(pos[0]+50/r.unit,pos[1],0)
        self.assertIsNone(r.current_landing())

    def test_record_from_recognized_landing(self):
        r=self.run
        name='金枝槲寄生'
        _,pairs=r.candidates(name,50)
        _,target,entry,pos=pairs[0]
        r.ports=[(entry,pos)]
        r.pose=(*pos,0.)
        r.sample=Mock(return_value=r.pose)
        r.jump=Mock()
        slot,via,chosen,_=r.recording_start(name,50,1,hr.atlas_points.NO_TARGET)
        self.assertEqual((slot,via,chosen),(1,entry['title'],target))
        r.jump.assert_not_called()
        r.ports.append((dict(entry,title='同位置'),pos))
        self.assertIsNone(r.current_landing())
        r.pose=(pos[0]+100,pos[1],0.)
        self.assertIsNone(r.current_landing())

    def test_guided_prefers_blocked_then_unused(self):
        r=self.run
        name='金枝槲寄生'
        p=next(x for x in hr.harvest_materials.materials()[name] if x['id']=='1108006')
        r.record(p,'步行',False)
        def jump(target,options):
            entry,pos=options[0]
            r.pose=(*pos,0.)
            return entry['title']
        r.jump=jump
        r.current_landing=Mock(return_value=None)
        slot,via,target,path=r.recording_start(name,50,1,hr.atlas_points.NO_TARGET)
        self.assertEqual(slot,1)
        self.assertEqual(target,p)
        hr.gather_route.store(1,'轨迹',dict(version=1,points=[[0,0],[1,1],[2,2]],origin={},checks=[],material=name,target_id=p['id']))
        slot,_,target,_=r.recording_start(name,50,1,via)
        self.assertEqual(slot,2)
        self.assertNotEqual(target,p)

    def test_skip_both_recorded_clusters_and_reset(self):
        r=self.run
        name='金枝槲寄生'
        for i,point in enumerate(('1108006','1108008'),1):
            hr.gather_route.store(i,'轨迹',dict(version=1,points=[[0,0],[1,1],[2,2]],origin={},checks=[],material=name,target_id=point))
        _,pairs=r.candidates(name,50)
        original={p['id'] for _,p,_,_ in pairs}
        remaining={p['id'] for _,p,_,_ in r.unrecorded(name,pairs,12)}
        centers=[p for p in hr.harvest_materials.breakthrough_materials()[name]
                 if p['id'] in ('1108006','1108008')]
        expected_skipped={p['id'] for _,p,_,_ in pairs
                          if p['id'] in ('1108006','1108008')
                          or any(hr.separation(p,c)<=12 for c in centers)}
        self.assertEqual(original-remaining,expected_skipped)
        self.assertEqual(r.unrecorded(name,pairs,0),pairs)
        self.assertEqual(len({p['id'] for _,p,_,_ in r.unrecorded(name,pairs,0,recording=True)}),len(original)-2)
        r.jump=Mock()
        via=next(e['title'] for _,p,e,_ in pairs if p['id']=='1108008')
        with self.assertRaisesRegex(RuntimeError,'没有待录目标'):
            r.recording_start(name,50,1,via)
        r.jump.assert_not_called()
