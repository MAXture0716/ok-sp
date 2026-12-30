"""本地任务入口联调，模拟输入与界面状态，不连接游戏。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from src.daily_flow.modules import gather_route as routes, material_walk as gather_walk
from src.tasks import GatherTask as ui
from tests.test_gather_track import shot
from tests.test_gather_walk import World


class EntryTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(routes, 'ROOT', Path(tmp.name)))
        self.enterContext(patch.object(ui, 'f10_down', return_value=False))
        self.enterContext(patch.object(ui, 'stopped_by_f10', return_value=False))
        self.enterContext(patch.object(ui, 'sleep', return_value=None))
        self.enterContext(patch.object(ui, 'check_key_runtime'))
        self.enterContext(patch('src.daily_flow.modules.fight_icon.visible', return_value=False))
        # 任务入口模拟不依赖玩家私有地图包。缺资料行为另有负对照。
        self.enterContext(patch('src.daily_flow.modules.harvest_materials.require_catalog',
                                return_value=('金枝槲寄生','小罐螺','短效电激核心','可回收白砂')))
        w = self.world = World(heading=36)
        w.executor.scene = None
        w.executor.interaction = SimpleNamespace(foreground_input=lambda: w)
        w.hwnd_window.visible_monitors = [w]
        task = self.task = ui.GatherTask(w.executor, None)
        task.config = dict(task.default_config)
        task.note = Mock()
        task.info_set = Mock()
        task.in_world = Mock(return_value=True)

    def test_fast_travel_suspended_only_while_gathering(self):
        from src.tasks.AssistTask import TravelAssist
        from src.daily_flow.modules import gather_travel, map_travel
        t=self.task
        self.world.is_background=False
        assist=TravelAssist(t.executor,None)
        t.executor.trigger_tasks=[assist]
        t.config[ui.MATERIAL]='金枝槲寄生'
        for mode,enabled,error in [(ui.AUTO,True,None),(ui.GUIDE,True,'F10'),
                                   (ui.AUTO,True,'定位失败'),(ui.GUIDE,False,None)]:
            t.config[ui.MODE]=mode
            assist._enabled=enabled
            assist.config={'_enabled':enabled}
            assist._target=('前往',(1,1))
            def during(current,native,lease,**options):
                if current == ui.GUIDE:
                    self.assertEqual(options['recording'], (routes.GENERIC, False))
                self.assertFalse(assist.enabled)
                self.assertFalse(assist.seen(None))
                self.assertIsNone(assist._target)
                self.assertEqual(assist.config,{'_enabled':enabled})
                with patch.object(gather_travel,'check_key_runtime'):
                    gather_travel._Map(t,native,lease).guard()
                if error:
                    raise RuntimeError(error)
            with patch.object(t,'_run',side_effect=during):
                if error:
                    with self.assertRaisesRegex(RuntimeError,error):
                        t.run()
                else:
                    t.run()
            self.assertEqual(assist.enabled,enabled)
            self.assertEqual(assist.config,{'_enabled':enabled})
            with patch.object(map_travel,'panel_open',side_effect=[True,False,False,True]), \
                 patch.object(map_travel,'confirm_button',side_effect=[True,None]), \
                 patch.object(assist._travel,'look',side_effect=[None,('快速移动',(1,1))]) as look:
                self.assertFalse(assist.seen(None))
                self.assertFalse(assist.seen(None))
                look.assert_not_called()
                self.assertFalse(assist.seen(None))
                self.assertTrue(assist.seen(None))

    def test_missing_map_blocks_material_modes_before_lease_or_input(self):
        from src.daily_flow.modules import harvest_materials
        t = self.task
        t.config[ui.MATERIAL] = '金枝槲寄生'  # 已保存的旧设置也不能绕过前置检查。
        with patch.object(harvest_materials, 'require_catalog', side_effect=ValueError('采集地图资料不可用')), \
                patch.object(ui, 'acquire_window_lease') as lease, \
                patch.object(self.world.executor.interaction, 'foreground_input') as native:
            for mode in (ui.AUTO, ui.JSON_MODE, ui.GUIDE):
                t.config[ui.MODE] = mode
                with self.assertRaisesRegex(ValueError, '采集地图资料不可用'):
                    t.run()
                t.note.assert_called_with('采集地图资料不可用')
            lease.assert_not_called()
            native.assert_not_called()

    def test_material_modes_refuse_child_and_background_before_execution(self):
        t,w = self.task,self.world
        t.config[ui.MATERIAL] = '金枝槲寄生'
        with patch.object(t, '_run', side_effect=AssertionError('禁止开始材料流程')) as execute:
            for child,background in ((True,False),(False,True)):
                w.is_child_session,w.is_background = child,background
                for mode in (ui.AUTO, ui.JSON_MODE, ui.GUIDE):
                    w.hwnd_window.visible_monitors = [w]
                    t.config[ui.MODE] = mode
                    with self.assertRaisesRegex(RuntimeError, '只支持前台游戏'):
                        t.run()
                    self.assertNotIn(w,w.hwnd_window.visible_monitors)
            execute.assert_not_called()
        self.assertFalse(w.keys)
        self.assertFalse(w.held)

    def test_trial_missing_map_keeps_patrol_available(self):
        from src.daily_flow.modules import harvest_materials
        with patch.object(harvest_materials, 'require_catalog', side_effect=ValueError('采集地图资料不可用')):
            t = ui.GatherTask(self.world.executor, None)
            self.assertEqual(t.config_type[ui.MATERIAL]['options'], ['请选择材料'])
            self.assertIn('采集地图资料不可用', t.instructions)
            self.assertIn(ui.PATROL, t.config_type[ui.MODE]['options'])
            t.config = dict(t.default_config)
            t.config[ui.MODE] = ui.PATROL
            with patch.object(ui.CombatTask, 'run') as patrol:
                t.run()
            patrol.assert_called_once_with()

    def test_map_without_material_catalog_still_offers_generic_recording(self):
        from src.daily_flow.modules import harvest_materials
        def require(*, map_only=False):
            if not map_only:
                raise ValueError('材料目录不可用')
            return ()
        with patch.object(harvest_materials,'require_catalog',side_effect=require):
            t = ui.GatherTask(self.world.executor,None)
            self.assertIn('仍可录制通用路线', t.instructions)
            self.assertEqual(t.config_type[ui.RECORD_CATEGORY]['options'], [routes.GENERIC])
            self.assertEqual(t.config_type[ui.MATERIAL]['options'], ['请选择材料'])
            t.config = dict(t.default_config)
            t.config[ui.MODE] = ui.GUIDE
            with patch('src.harvest_map_view.open_map') as open_map:
                t.material_map()
                open_map.assert_called_once_with(t,routes.GENERIC,t.config[ui.REACH])

    def test_trial_defaults(self):
        self.assertEqual(self.task.config[ui.MODE],ui.AUTO)
        self.assertEqual(self.task.config[ui.LIMIT],3)
        choices = self.task.config_type[ui.MATERIAL]['options']
        self.assertEqual(self.task.config[ui.RECORD_CATEGORY], routes.GENERIC)
        self.assertEqual(self.task.config_type[ui.RECORD_CATEGORY]['options'], [routes.GENERIC, *choices[1:]])
        self.assertNotIn(routes.GENERIC, choices)
        self.assertNotIn(ui.MATERIAL, ui.FIELDS[ui.GUIDE])
        if len(choices)>1:
            self.assertEqual(choices,['请选择材料','金枝槲寄生','小罐螺','短效电激核心','可回收白砂'])

    def test_auto_cluster_checks_minimap_before_walking(self):
        from src import harvest_overlay, workshop_routes
        from src.daily_flow.modules import harvest_run
        t = self.task
        t.config.update({ui.MODE: ui.AUTO, ui.MATERIAL: '金枝槲寄生'})
        with patch.object(harvest_run, 'Run') as factory, \
                patch.object(workshop_routes, 'selected', return_value=None):
            factory.return_value.navigation_available.return_value = True
            t.run()
        session = factory.return_value
        session.prepare_minimap.assert_called_once_with()
        session.collect_cluster.assert_called_once_with(
            '金枝槲寄生', t.config[ui.LIMIT], t.config[ui.RADIUS], t.config[ui.REACH], avoid=0,
            display_factory=harvest_overlay.displaying)

    def test_auto_cluster_refuses_to_walk_when_minimap_guard_rejects(self):
        from src import workshop_routes
        from src.daily_flow.modules import harvest_run
        t = self.task
        t.config.update({ui.MODE: ui.AUTO, ui.MATERIAL: '金枝槲寄生'})
        with patch.object(harvest_run, 'Run') as factory, patch.object(workshop_routes, 'selected') as selected:
            session = factory.return_value
            session.prepare_minimap.side_effect = RuntimeError('未确认小地图锁定')
            with self.assertRaisesRegex(RuntimeError,'未确认小地图锁定'):
                t.run()
        session.prepare_minimap.assert_called_once_with()
        # 只读选用的路线用于先判断是否需要路网；锁失败仍不能开始路线或输入。
        selected.assert_called_once_with('金枝槲寄生')
        session.collect_cluster.assert_not_called()
        session.open_map.assert_not_called()
        self.assertFalse(self.world.keys)
        self.assertFalse(self.world.held)

    def test_missing_navigation_stops_auto_before_minimap_or_movement(self):
        from src import workshop_routes
        from src.daily_flow.modules import harvest_run
        t = self.task
        t.config.update({ui.MODE: ui.AUTO, ui.MATERIAL: '金枝槲寄生'})
        with patch.object(harvest_run, 'Run') as factory, \
                patch.object(workshop_routes, 'selected', return_value=None):
            factory.return_value.navigation_available.return_value = False
            with self.assertRaisesRegex(ValueError, '自动规划未启动'):
                t.run()
        session = factory.return_value
        session.prepare_minimap.assert_not_called()
        session.collect_cluster.assert_not_called()
        session.open_map.assert_not_called()
        self.assertFalse(self.world.keys)
        self.assertFalse(self.world.held)

    def test_local_planned_mode_missing_file_or_changed_saved_selection_is_inert(self):
        from src.daily_flow.modules import harvest_lines
        task=self.task
        task.config.update({ui.MODE:ui.PRESET,ui.LINES:['甲']})
        with patch.object(harvest_lines,'catalog',side_effect=ValueError('缺少本机地图路线')), \
                patch.object(ui,'acquire_window_lease') as lease:
            with self.assertRaisesRegex(ValueError,'缺少本机地图路线'):
                task.run()
            lease.assert_not_called()
        task._line_digest='new'
        raw={ui.MODE:ui.PRESET,ui.LINES:['甲'],ui.LINE_DIGEST:'old'}
        config=dict(task.default_config,**raw)
        task.migrate_config(raw,config)
        self.assertEqual(config[ui.MODE],ui.PRESET)
        self.assertEqual(config[ui.LINES],[])
        self.assertEqual(config[ui.LINE_DIGEST],'new')

    def test_local_planned_mode_validates_all_before_minimap_and_walk(self):
        from src import harvest_overlay
        from src.daily_flow.modules import harvest_lines, harvest_run
        task=self.task
        data=harvest_lines.Catalog({'甲':{}},{'组合':['甲']},'digest')
        task._line_digest='digest'
        task.config.update({ui.MODE:ui.PRESET,ui.LINES:['组合','甲'],ui.LINE_DIGEST:'digest'})
        with patch.object(harvest_lines,'catalog',return_value=data), \
                patch.object(harvest_run,'Run') as factory:
            run=factory.return_value
            task.run()
            run.line_plans.assert_called_once_with(data,['甲'])
            run.collect_lines.assert_called_once_with(run.line_plans.return_value,
                                                      display_factory=harvest_overlay.displaying)
            calls=[c[0] for c in run.method_calls]
            self.assertLess(calls.index('line_plans'),calls.index('prepare_minimap'))
            self.assertLess(calls.index('prepare_minimap'),calls.index('collect_lines'))
            run.reset_mock()
            run.line_plans.side_effect=ValueError('地图路线失配')
            with self.assertRaisesRegex(ValueError,'地图路线失配'):
                task.run()
            run.prepare_minimap.assert_not_called()
            run.collect_lines.assert_not_called()
            run.open_map.assert_not_called()
        with patch.object(harvest_lines,'catalog',return_value=data), \
                patch.object(ui,'acquire_window_lease') as lease:
            for loaded, saved in (('old','digest'), ('digest','old')):
                task._line_digest=loaded
                task.config[ui.LINE_DIGEST]=saved
                with self.assertRaisesRegex(ValueError,'已更新'):
                    task.run()
                lease.assert_not_called()

    def test_compact_modes(self):
        from src.look.desk import shown, common
        task = self.task
        self.assertEqual(common(task), [ui.MODE])
        self.assertEqual(task.config_type[ui.MODE]['options'],[ui.AUTO,ui.JSON_MODE,ui.GUIDE,ui.PATROL,ui.PRESET])
        for mode in ui.OPTIONS:
            task.config[ui.MODE]=mode
            self.assertEqual(shown(task,common(task)),[ui.MODE,*ui.FIELDS[mode]])
        self.assertNotIn('路线编号',task.default_config)

    def test_click_matches_only_current_button(self):
        from src.daily_flow.modules.gather_click import TravelClick
        m=TravelClick(0)
        self.assertFalse(m.observe((1600,985),1.))
        m.last=(1.03,800,700)
        self.assertFalse(m.observe((1600,985),1.08))
        m.last=(1.6,1600,985)
        self.assertFalse(m.observe(None,1.7))
        self.assertTrue(m.observe((1600,985),1.71))
        self.assertFalse(m.observe((1600,985),1.72))

    def record(self):
        from src.daily_flow.modules import gather_track
        tracker=gather_track.Tracker()
        record=routes.Recorder(tracker)
        for y in range(9):
            record.add(tracker.sample(shot(0,y)),final=y==8)
        data=dict(record.finish(),material='金枝槲寄生',destination='测试传送点')
        routes.store(1,'轨迹',data)
        self.task.config[ui.MATERIAL]=data['material']
        return data

    def test_record_and_replay(self):
        from src import workshop_routes as lib
        from src.daily_flow.modules import atlas_points, harvest_run
        data=self.record()
        w=self.world
        w.executor.next_frame=lambda **kw: shot(*w.point,w.heading)
        with patch.object(lib,'catalog',return_value=({data['material']},{data['destination']})), \
             patch.object(atlas_points,'selectable',return_value={'测试传送点':{'id':1}}), \
             patch.object(harvest_run,'Run') as run, patch.object(gather_walk,'PlayerInput') as person, \
             patch.object(gather_walk,'monotonic',lambda:w.now):
            key,_,d=next(lib.library())
            self.assertEqual(lib.title(d),'金枝槲寄生 · 第1号线')
            lib.select(data['material'],key)
            person.return_value.__enter__.return_value.acting.return_value=False
            self.task.run()
            run.return_value.atlas.travel.assert_called_once_with({'id':1})
            run.return_value.collect.assert_not_called()
        self.assertAlmostEqual(w.point[1],8,delta=1.2)
        self.assertFalse(w.held)

    def test_route_download_and_raw_import(self):
        from src import workshop_routes as lib
        from src.workshop_cloud import Client
        from hashlib import sha256
        data=self.record()
        with patch.object(lib,'catalog',return_value=({data['material']},{data['destination']})):
            raw=lib.read(routes.folder(1)/'轨迹.json')
            blob=lib.package(raw)
            item=SimpleNamespace(kind=lib.KIND,schema=1,status='published',compatible=True,
                                 revision=42,size=len(blob),sha256=sha256(blob).hexdigest())
            client=Client(folder=routes.ROOT,previews={(lib.KIND,1):lib.preview})
            client.listing=Mock(return_value=([item,SimpleNamespace(kind='plugin',schema=1)],''))
            client.request=Mock(return_value=blob)
            self.assertEqual(lib.online(client),[item])
            self.assertEqual(lib.download(client,item),raw)
            client.request.return_value=blob[:-1]+b'!'
            with self.assertRaises(ValueError):
                lib.download(client,item)
            self.assertEqual(lib.choices(),{})

    def test_community_import_is_opt_in(self):
        from src import workshop_routes as lib
        data=dict(self.record(),line_number=5)
        name=data['material']
        with patch.object(lib,'catalog',return_value=({name},{data['destination']})):
            path=routes.ROOT/'payload.json'
            path.write_bytes(lib.package(data))
            lib.save(lib.read(path))
            lib.save(data)
            self.assertIsNone(lib.selected(name))
            self.assertEqual(len(list(lib.library())),2)
            key,source,d=list(lib.library())[1]
            self.assertEqual(source,'社区')
            lib.select(name,key)
            self.assertEqual(lib.selected(name),d)
            self.assertEqual(lib.next_number(name),2)
            self.assertEqual(lib.next_number('小罐螺'),1)
            with self.assertRaises(ValueError):
                lib.save(dict(data,destination='未知入口'))
            with self.assertRaises(ValueError):
                lib.save(dict(data,origin={}))
            lib.select(name,None)
            self.assertIsNone(lib.selected(name))
            self.assertEqual(routes.load(1,'轨迹')['points'],data['points'])

    def test_cancel_preserves_previous(self):
        data=self.record()
        self.task.config[ui.MODE]=ui.GUIDE
        with patch('src.daily_flow.modules.harvest_run.Run'),patch.object(ui,'f10_down',return_value=True):
            with self.assertRaisesRegex(RuntimeError,'F10'):
                self.task.run()
        self.assertEqual(data,routes.load(1,'轨迹'))
        self.assertFalse(self.world.keys)

    def test_upgraded_patrol_then_json_with_fixed_north_and_last_jump(self):
        import json
        from ok.util.config import Config
        from src import workshop_routes as lib
        from src.daily_flow import minimap_lock
        from src.daily_flow.modules import atlas_points, gather_motion, gather_track, harvest_run
        t, w = self.task, self.world
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(Config, 'config_folder', str(folder)))
        legacy = {ui.gather.ROADS:['旧路线'], ui.gather.ROUNDS:2}
        (folder/'GatherTask.json').write_text(json.dumps(legacy), encoding='utf-8')
        t.load_config()
        with patch.object(ui.CombatTask, 'run') as patrol:
            t.run()
        patrol.assert_called_once_with()
        self.assertEqual((t.config[ui.MODE], t.config[ui.gather.ROADS], t.config[ui.gather.ROUNDS]),
                         (ui.PATROL, ['旧路线'], 2))

        base = self.record()
        pts = [(0,0), (0,2), (0,4)]
        c = gather_motion.Capture(w, 1, base['destination'], {'manual':True, 'name':base['material']})
        with patch.object(gather_motion, 'read_buttons', side_effect=[(), (), ('jump',), ()]):
            for i in (0,1,2,2):
                c.feed((*pts[i],0), i)
        data = c.finish(dict(base, points=[list(p) for p in pts], checks=[], line_number=1))
        routes.store(1, '轨迹', data)
        self.enterContext(patch.object(lib, 'catalog', return_value=({data['material']}, {data['destination']})))
        key = next(lib.library())[0]
        t.config.update({ui.MODE:ui.JSON_MODE, ui.JSON_ROUTES:[key], ui.MATERIAL:data['material']})
        self.enterContext(patch.object(atlas_points, 'selectable', return_value={data['destination']:{'id':1}}))
        run = self.enterContext(patch.object(harvest_run, 'Run')).return_value
        run.prepare_minimap.side_effect = RuntimeError(minimap_lock.MANUAL)
        with self.assertRaisesRegex(RuntimeError, minimap_lock.FIXED):
            t.run()
        run.open_map.assert_not_called()
        run.atlas.travel.assert_not_called()
        self.assertFalse(w.keys)
        # 模拟玩家已处理朝向，复用真实路线库、动作队列与跟随器，只替换画面与键盘。
        run.prepare_minimap.side_effect = None
        w.executor.next_frame = lambda **_: shot(0,0,w.heading)
        self.enterContext(patch.object(gather_track.Tracker, 'sample', side_effect=lambda _:w.sample()))
        person = self.enterContext(patch.object(gather_walk, 'PlayerInput'))
        person.return_value.__enter__.return_value.acting.return_value = False
        self.enterContext(patch.object(gather_walk, 'monotonic', lambda:w.now))
        def simulate(direction, extra, guard, next_keys):
            while True:
                guard()
                w.keys.append((direction, extra))
                w.now += .2
                if direction:
                    w.point = (0, w.point[1]+2)
                step = next_keys(direction)
                if step is None:
                    return
                direction, extra = step
        w.run_route_action = simulate
        t.run()
        run.atlas.travel.assert_called_once_with({'id':1})
        self.assertEqual(run.prepare_minimap.call_count, 2)
        self.assertIn(('', ('space',)), w.keys)
        self.assertEqual(w.point, pts[-1])

    def test_json_mode_runs_checked_routes_in_order(self):
        from src import workshop_routes as lib
        from src.daily_flow.modules import atlas_points, harvest_run, material_walk
        first=self.record()
        routes.store(2,'轨迹',dict(first, destination='测试传送点2'))
        routes.store(3,'轨迹',dict(first, material='小罐螺', destination='测试传送点'))
        catalog=({'金枝槲寄生','小罐螺'},{'测试传送点','测试传送点2'})
        with patch.object(lib,'catalog',return_value=catalog):
            keys={data['line_number']:digest for digest,_,data in lib.for_material('金枝槲寄生')}
            self.assertEqual(sorted(keys),[1,2])
            self.task.config[ui.JSON_ROUTES]=[keys[2],keys[1]]
            self.task.config.update({ui.MODE:ui.JSON_MODE,ui.MATERIAL:'金枝槲寄生'})
            with patch.object(lib,'catalog',return_value=catalog), \
                 patch.object(atlas_points,'selectable',return_value={'测试传送点':{'id':1},'测试传送点2':{'id':2}}), \
                 patch.object(harvest_run,'Run') as run, patch.object(self.task,'_start'), \
                 patch.object(material_walk,'walk') as walk, patch.object(ui.routes,'Follow'):
                self.task.run()
            self.assertEqual([call.args[0] for call in run.return_value.atlas.travel.call_args_list],
                             [{'id':2},{'id':1}])
            run.return_value.collect.assert_not_called()
            self.assertEqual(walk.call_count,2)
            calls = run.return_value.method_calls
            self.assertLess([c[0] for c in calls].index('prepare_minimap'), [c[0] for c in calls].index('open_map'))

            with patch.object(harvest_run, 'Run') as locked, patch.object(material_walk, 'walk') as blocked:
                locked.return_value.prepare_minimap.side_effect = RuntimeError('未确认小地图锁定')
                with self.assertRaisesRegex(RuntimeError, '未确认小地图锁定'):
                    self.task.run()
                locked.return_value.open_map.assert_not_called()
                locked.return_value.atlas.travel.assert_not_called()
                blocked.assert_not_called()

    def test_json_mode_requires_route_for_selected_material(self):
        from src import workshop_routes as lib
        from src.daily_flow.modules import harvest_run
        data=self.record()
        routes.store(2,'轨迹',dict(data, material='小罐螺', destination='测试传送点'))
        with patch.object(lib,'catalog',return_value=({'金枝槲寄生','小罐螺'},{'测试传送点'})):
            other=next(digest for digest,_,d in lib.library() if d['material']=='小罐螺')
            self.task.config.update({ui.MODE:ui.JSON_MODE,ui.MATERIAL:data['material'],ui.JSON_ROUTES:[other]})
            with patch.object(harvest_run,'Run') as run:
                with self.assertRaisesRegex(ValueError,'请先点'):
                    self.task.run()
                run.return_value.open_map.assert_not_called()

    def test_json_selection_keeps_other_materials(self):
        from src import workshop_routes as lib
        with patch.object(lib,'for_material',return_value=[('a'*64,'本地',{})]):
            self.assertEqual(lib.replace_selection('金枝槲寄生',['b'*64,'b'*64],['a'*64,'c'*64]),
                             ['c'*64,'b'*64])

    def test_guided_recovery(self):
        from src.daily_flow.modules.gather_track import GuidedTracker, MAP_METRES
        from src.daily_flow.modules.harvest_locate import SCALE
        tr=GuidedTracker()
        session=Mock(frame=shot(0,0),pose=(10,20,90))
        self.assertEqual(tr.read(session),(0.,0.,0.))
        origin=tr.anchor()
        with patch.object(tr,'sample',return_value=None):
            session.pose=(10+SCALE/MAP_METRES,20,110)
            x,y,yaw=tr.read(session)
            self.assertAlmostEqual(x,0.)
            self.assertAlmostEqual(y,1.)
            self.assertAlmostEqual(yaw,20.)
            self.assertEqual(tr.anchor(),origin)
            self.assertIsNotNone(tr.snapshot())
            session.pose=(60,20,110)
            self.assertIsNone(tr.read(session))
        session.sample.return_value=None
        session.record_frame=None
        self.assertIsNone(tr.read(session))
        self.assertIsNone(tr.atlas)

    def test_recording_waits_for_first_global_anchor(self):
        from src.daily_flow.modules import gather_motion
        tracker = Mock(atlas=None)
        session = Mock(goal=({}, 1, 1, .39))
        session.grid.map_to_world.return_value = (100., 200.)
        capture = gather_motion.Capture(self.world, 1, '测试', {'manual':True})
        def frames():
            for atlas, pose in [(None, (0,0,5)), ((1,2,50), (0,0,5)), (None, (0,2,5)),
                                ((1,5,50), (0,4,5))]:
                tracker.atlas = atlas
                yield pose
        stream = frames()
        tracker.anchor.return_value = tracker.snapshot.return_value = {'test': True}
        with patch.object(ui, 'f7', side_effect=[False, False, False, True]), \
             patch.object(gather_motion, 'read_buttons', return_value=()), \
             patch.object(routes, 'store') as save:
            self.task._trace(tracker, lambda:next(stream), 1, lambda:None, '测试',
                             {'name':'金枝槲寄生', 'line_number':1, 'manual':True}, capture, session)
        data = save.call_args.args[2]
        self.assertEqual(data['atlas_heading'], 45)
        self.assertEqual(data['start_world_xyz'], [100., 200., None])
        self.assertEqual(data['points'], [[0,0],[0,2],[0,4]])

    def test_guided_timeout(self):
        tracker=Mock(reason='未取得有效大世界画面')
        with patch.object(ui,'monotonic',side_effect=range(12)), patch.object(ui,'f7',return_value=False):
            with self.assertRaisesRegex(RuntimeError,'未取得有效大世界画面'):
                self.task._trace(tracker,lambda:None,1,Mock(),None,None,None,Mock())
        self.assertFalse((routes.folder(1)/'轨迹.json').exists())

    def test_short_recording_is_opt_in_and_finishes_after_one_slot(self):
        from src.daily_flow.modules import gather_short_route, harvest_run
        task = self.task
        self.assertFalse(task.config.get(ui.SHORT))
        task.config.update({ui.MODE:ui.GUIDE, ui.SHORT:True, ui.RECORD_CATEGORY:'金枝槲寄生'})
        with (patch.object(harvest_run, 'Run') as make, patch.object(task, '_continuous') as manual,
              patch.object(gather_short_route, 'record_nearby', return_value=1) as record):
            task.run()
        make.return_value.prepare_minimap.assert_called_once()
        record.assert_called_once_with(make.return_value, '金枝槲寄生', 1)
        manual.assert_not_called()

    def test_short_recording_cannot_reuse_auto_material_without_explicit_category(self):
        self.task.config.update({ui.MODE:ui.GUIDE, ui.SHORT:True, ui.MATERIAL:'金枝槲寄生'})
        with patch.object(ui, 'route_input') as lease:
            with self.assertRaisesRegex(ValueError, '短程试录.*录制分类'):
                self.task.run()
            lease.assert_not_called()

    def test_manual_generic_recording_uses_no_material_or_automatic_navigation(self):
        from src.daily_flow.modules import harvest_materials
        from src import workshop_route_data
        self.task.config.update({ui.MANUAL:False, ui.MATERIAL:'请选择材料'})
        with patch.object(harvest_materials,'require_catalog',return_value=()) as catalog:
            data = self.record_manual(routes.GENERIC)
            catalog.assert_called_once_with(map_only=True)
        self.assertIsNone(data.get('material_id'))
        self.assertEqual(workshop_route_data.portable(data)['material'], routes.GENERIC)
        self.assertEqual(self.task.config[ui.MATERIAL], '请选择材料')

    def record_manual(self, material):
        from src.daily_flow.modules import harvest_run as hr, gather_motion
        t,w=self.task,self.world
        t.config.update({ui.MODE:ui.GUIDE,ui.RECORD_CATEGORY:material})
        w.target=11
        frames=iter(shot(0,y) for y in [0,0,1,2,3,4,5,6,7,8])
        with patch.object(hr,'Run') as factory, patch.object(ui,'f7',side_effect=[False]*7+[True]+[False]*10), \
             patch.object(hr.harvest_materials,'breakthrough_materials',
                          return_value={'金枝槲寄生':[dict(u=2.,v=3.)]}) as markers, \
             patch.object(ui,'monotonic',side_effect=(i/2 for i in range(100))), \
             patch.object(gather_motion,'read_buttons',side_effect=lambda *_:('move_forward',)):
            session=factory.return_value
            session.free_slot.side_effect=[1,2]
            session.pose=(2,3,0)
            session.unit=.390625
            session.wait_for_landing.side_effect=['入口甲',RuntimeError('F10')]
            session.grid.map_to_world.return_value=(123.,456.)
            def sample():
                session.frame=next(frames)
                return session.pose
            session.sample.side_effect=sample
            with self.assertRaisesRegex(RuntimeError,'F10'):
                t.run()
            session.recording_start.assert_not_called()
            session.jump.assert_not_called()
            session.prepare_minimap.assert_called_once()
            if material == routes.GENERIC:
                markers.assert_not_called()
            else:
                markers.assert_called_once_with()
            self.assertEqual(session.wait_for_landing.call_count,2)
        d=routes.load(1,'轨迹')
        self.assertEqual(d['material'],material)
        self.assertEqual(d['destination'],'入口甲')
        self.assertIsNone(d['target_id'])
        self.assertNotIn('markers',d)
        self.assertIsNone(d['target_xyz'])
        self.assertEqual(d['start_world_xyz'],[123.,456.,None])
        self.assertTrue(any(e['action']=='move_forward' and e['duration_ms']>0 for e in d['events'] if e['type']=='press'))
        return d

    def test_manual_port_recording(self):
        from src import workshop_routes as lib
        self.assertTrue(self.task.config[ui.MANUAL])
        d=self.record_manual('金枝槲寄生')
        with patch.object(lib,'catalog',return_value=({d['material']},{d['destination']})):
            self.assertEqual(lib.read(routes.folder(1)/'轨迹.json')['events'],d['events'])

    def test_route_page_keeps_both_old_keys_for_one_manual_recording(self):
        from src import workshop_routes as lib
        from src.daily_flow.modules import atlas_points, atlas_icons
        t = self.task
        t.route_file = routes.ROOT/'gather-routes.json'
        data = self.record_manual('金枝槲寄生')
        file = routes.folder(1)/'轨迹.json'
        original = file.read_bytes()
        ports = {data['destination']: dict(x=123., y=456.)}
        with (patch.object(lib, 'catalog', return_value=({data['material']}, set(ports))),
              patch.object(atlas_points, 'selectable', return_value=ports),
              patch.object(atlas_icons, 'has_template', return_value=True)):
            local = next(lib.library())[0]
            portable = lib.shared.portable(data)
            lib.save_shared(portable)
            order = SimpleNamespace(selected_route_keys=lambda: [lib.identity(portable)])
            row, = t.route_rows(order)
            self.assertTrue(row.checked)
            t.config[ui.JSON_ROUTES] = [local]
            same, = t.route_rows()
            self.assertTrue(same.checked)
            self.assertEqual(same.key, row.key)
            self.assertEqual(file.read_bytes(), original)

    def test_manual_route_is_available_locally_as_portable_data_and_deduplicates_download(self):
        from src import workshop_routes as lib
        from src.tasks import WorkshopRouteTask as run
        from src.daily_flow.modules import atlas_points, atlas_icons
        d=self.record_manual('金枝槲寄生')
        recorded = routes.folder(1)/'轨迹.json'
        original = recorded.read_bytes()
        ports = {d['destination']:dict(x=123.,y=456.)}
        with (patch.object(lib,'catalog',return_value=({d['material']},set(ports))),
              patch.object(atlas_points,'selectable',return_value=ports),
              patch.object(atlas_icons,'has_template',return_value=True) as icons):
            pure=lib.shared.portable(d)
            expected={lib.identity(pure):pure}
            self.assertEqual(run.downloaded(),expected)
            self.assertNotIn('origin',pure)
            self.assertNotIn('events',pure)
            lib.save_shared(pure)
            self.assertEqual(run.downloaded(),expected)
            icons.return_value=False
            self.assertEqual(run.downloaded(),{})
        self.assertEqual(recorded.read_bytes(),original)

    def test_guided_continuous_save(self):
        from src.daily_flow.modules import harvest_run as hr
        from src import harvest_overlay
        t,w = self.task,self.world
        t.config.update({ui.MODE:ui.GUIDE,ui.MANUAL:False,ui.RECORD_CATEGORY:'金枝槲寄生'})
        target=dict(name='金枝槲寄生',id='1108006',x=1,y=2,z=3,u=4,v=5)
        w.target=11
        keys = ([False]*7+[True,True,True,False,False,False])*2
        with patch.object(hr,'Run') as factory, patch.object(ui,'f7',side_effect=keys), patch.object(ui,'monotonic',side_effect=(i/2 for i in range(1000))):
            session=factory.return_value
            session.grid.map_to_world.return_value=(123.,456.)
            session.recording_start.side_effect=[(2,'桥前街西北',target,()),
                (3,'桥前街东北',dict(target,id='1108001'),()),hr.RecordingDone('没有待录目标')]
            frames=iter(shot(0,y) for y in [0,0,1,2,3,4,5,6,7,8]*2)
            ticks=iter(range(20))
            def sample():
                session.record_frame=next(frames)
                if next(ticks) in (4,5,6,7,8,9):
                    session.locator.reason='等待第二帧确认'
                    return None
                session.frame=session.record_frame
                session.pose=(2,3,0)
                return session.pose
            session.sample.side_effect=sample
            t.run()
        self.assertIsNone(harvest_overlay._live)
        self.assertEqual(routes.load(3,'轨迹')['target_id'],'1108001')
        self.assertEqual(routes.load(3,'轨迹')['destination'],'桥前街东北')
        calls=session.recording_start.call_args_list
        self.assertEqual([c.args[2] for c in calls],[1,3,4])
        self.assertEqual(routes.load(3,'轨迹')['line_number'],2)
        self.assertEqual(routes.load(2,'轨迹')['line_number'],1)
        route=routes.load(2,'轨迹')
        self.assertEqual(route['version'],2)
        self.assertEqual(route['start_world_xyz'],[123.,456.,None])
        self.assertIsNone(route['end_world_xyz'])
        self.assertEqual(route['end_world_xyz_source'],'unavailable')
        self.assertEqual(route['target_id'],'1108006')
        self.assertEqual(route['destination'],'桥前街西北')
        self.assertEqual(route['target_xyz'],[1,2,3])
        self.assertFalse(w.keys)
        self.assertFalse((routes.folder(1)/'轨迹.json').exists())

    def test_f10_between_segments_never_teleports_again(self):
        from src.daily_flow.modules import harvest_run as hr
        t = self.task
        t.config.update({ui.MODE:ui.GUIDE,ui.MANUAL:False,ui.RECORD_CATEGORY:'金枝槲寄生'})
        target = dict(name='金枝槲寄生',id='1108006',u=4,v=5)
        with patch.object(hr,'Run') as factory, patch.object(t,'_start'), patch.object(t,'_record') as save:
            session = factory.return_value
            session.recording_start.return_value=(1,'桥前街西北',target,())
            with patch.object(ui,'f10_down',side_effect=lambda:save.called):
                with self.assertRaisesRegex(RuntimeError,'F10'):
                    t.run()
            session.recording_start.assert_called_once()


class JsonRouteDialogTests(TestCase):
    def test_dialog_lists_material_routes_and_saves_checked(self):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QDialog, QListWidget, QPushButton
        from src import workshop_routes as lib
        from src.workshop_route_dialog import json_route_dialog
        QApplication.instance() or QApplication([])
        items=[('a'*64,'本地',{'material':'金枝槲寄生','line_number':1}),
               ('b'*64,'社区',{'material':'金枝槲寄生','line_number':2})]

        def click_save(dialog):
            listing=dialog.findChild(QListWidget)
            self.assertEqual([listing.item(i).text() for i in range(listing.count())],
                             ['金枝槲寄生 · 第1号线 · 本地','金枝槲寄生 · 第2号线 · 社区'])
            self.assertEqual(listing.item(1).checkState(),Qt.CheckState.Checked)
            listing.item(0).setCheckState(Qt.CheckState.Checked)
            next(b for b in dialog.findChildren(QPushButton) if b.text()=='保存选择').click()
            return 1

        with patch.object(lib,'for_material',return_value=items), \
             patch.object(lib,'title',lambda d:f"金枝槲寄生 · 第{d['line_number']}号线"), \
             patch.object(lib,'preview',lambda d:'preview'), \
             patch.object(QDialog,'exec',click_save):
            result=json_route_dialog(None,'金枝槲寄生',['b'*64])
        self.assertEqual(result,['a'*64,'b'*64])
