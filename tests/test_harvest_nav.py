from math import dist
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

import numpy as np
from src.daily_flow.modules import harvest_nav as nav, harvest_run as hr


class NavigationTest(TestCase):
    def test_wall_and_waypoints(self):
        grid = np.ones((90,90), np.float32)
        grid[20:70,45] = np.inf
        path = nav.route(grid,(60,90),(120,90))
        self.assertGreater(nav.length(path),30)
        self.assertTrue(all(np.isfinite(grid[y//2,x//2]) for x,y in path))
        self.assertTrue(nav.bends(path))
        run = hr.Run.__new__(hr.Run)
        run.unit,run.note = nav.UNIT,Mock()
        mover = Mock()
        mover.go.return_value = True
        self.assertTrue(run.walk_target(mover,dict(u=120,v=90),2,path))
        self.assertGreater(mover.go.call_count,1)
        mover.go.assert_called_with((120*nav.UNIT,-90*nav.UNIT),2)
        mover.go.return_value = False
        self.assertFalse(run.walk_target(mover,dict(u=120,v=90),2,path))

    def test_v3_snap_rejects_blocked_cells_and_other_floors(self):
        from src.daily_flow.modules.harvest_nav_v3 import SilverMapNavV3, NavV3Config
        engine = SilverMapNavV3.__new__(SilverMapNavV3)
        engine.grid_w = engine.grid_h = 9
        engine.mpp = 1.
        engine.world_to_grid = lambda x,y: (1,1)
        engine.default_config = NavV3Config()
        engine.height_m = np.zeros((9,9))
        engine.obstacle_type = np.zeros((9,9), np.uint8)
        for tier in (0,1,2,3):
            with self.subTest(tier=tier):
                engine.walkable_tier = np.full((9,9), tier, np.uint8)
                self.assertIsNone(engine._snap_to_walkable_safe(0, 0, 1500))
                snapped = engine._snap_to_walkable_safe(0, 0, 0)
                self.assertEqual(snapped[:2] if snapped else None, (1,1) if tier else None)

    def test_no_route_on_disconnected_streets(self):
        grid = np.ones((90,90),np.float32)
        grid[:,45] = np.inf
        self.assertFalse(nav.route(grid,(60,90),(120,90)))
        self.assertFalse(nav.route(None,(60,90),(120,90)))

    def test_no_stale_floor_by_id(self):
        p = dict(name='可回收白砂',id='1',x=0,y=0,z=0)
        with patch.object(nav,'floors',return_value={(p['name'],'1'):((0,0,0),'ground')}):
            self.assertEqual(nav.floor(p),'ground')
            self.assertIsNone(nav.floor(dict(p,z=15)))

    def test_route_priority_and_limit(self):
        run=hr.Run.__new__(hr.Run)
        run.check=Mock()
        run.ports=[(dict(x=0,y=0,z=0),(0,0))]
        pts=[dict(x=x,y=0,z=0) for x in (100,200,300)]
        run.route_from=Mock(side_effect=[(),((0,0),(12,0)),((0,0),(200,0))])
        self.assertEqual([p for _,p,_,_ in run.approaches(pts,50)], [pts[1],pts[0]])

    def test_route_from_distinguishes_hard_floor_from_unknown(self):
        run = hr.Run.__new__(hr.Run)
        run.cost = None
        target = dict(x=100, y=0, z=1000, u=10, v=20)
        entrance = dict(x=0, y=0, z=0)
        for label in ('roof', 'underground'):
            with self.subTest(label=label), \
                    patch.object(nav, 'plan_v3', return_value=None), \
                    patch.object(nav, 'floor', return_value=label), \
                    patch.object(nav, 'route', side_effect=AssertionError('硬拒绝不应调用平面路由')):
                self.assertIsNone(run.route_from((0, 0), target, entrance))
        with patch.object(nav, 'floor', return_value='ground'), \
                patch.object(nav, 'plan_v3', return_value=None), \
                patch.object(nav, 'route', return_value=()) as route:
            self.assertEqual(run.route_from((0, 0), target, entrance), ())
            route.assert_called_once()

    def test_approaches_skips_hard_reject_but_keeps_unknown_fallback(self):
        run = hr.Run.__new__(hr.Run)
        run.check = Mock()
        run.ports = [(dict(x=0, y=0, z=0), (0, 0))]
        hard = dict(x=1200, y=0, z=1500, u=15, v=20)
        unknown = dict(x=1500, y=0, z=0, u=20, v=25)
        run.route_from = Mock(side_effect=[None, ()])
        pairs = run.approaches([hard, unknown], 50)
        self.assertEqual(len(pairs), 1)
        self.assertIs(pairs[0][1], unknown)
        self.assertTrue(pairs[0][0][0])

    def test_walk_target_does_not_bends_none_and_keeps_unknown_trial(self):
        run = hr.Run.__new__(hr.Run)
        run.unit, run.note = nav.UNIT, Mock()
        mover = Mock()
        mover.go.return_value = True
        target = dict(u=120, v=90)
        self.assertFalse(run.walk_target(mover, target, 2, None))
        mover.go.assert_not_called()
        self.assertTrue(run.walk_target(mover, target, 2, ()))
        mover.go.assert_called_once_with((120*nav.UNIT, -90*nav.UNIT), 2)
        run.note.assert_any_call('底图未确认通路，按小地图实时试走')

    @skipUnless(nav.ROOT.is_dir() and hr.atlas_points.ROOT.is_dir(),'无离线数据')
    def test_local_sand_and_grid(self):
        self.assertEqual(nav.load().shape,(2048,3072))
        name='可回收白砂'
        pts=hr.harvest_materials.materials()[name]
        self.assertEqual(len(pts),81)
        self.assertTrue(all(nav.floor(p)=='roof' for p in pts))
        self.assertFalse(hr.near_targets(name,pts,[(p,None) for p in pts],100))
        self.assertEqual(hr.near_targets('其他',pts,[(p,None) for p in pts],100),pts)

    @skipUnless(nav.V3_ROOT.is_dir() and hr.atlas_points.ROOT.is_dir(),'无 v3 离线数据')
    def test_v3_runtime_routes_known_cases(self):
        name='金枝槲寄生'
        points={str(p['id']):p for p in hr.harvest_materials.breakthrough_materials()[name]}
        ports={str(p['id']):p for p in hr.atlas_points.selectable().values()}
        for rid,tid in (('1104007','1112462'),('1108001','11142402'),('1108006','11142401')):
            with self.subTest(resource=rid):
                result=nav.plan_v3(hr.uv(ports[tid]),points[rid],ports[tid]['z'],2)
                self.assertIsNotNone(result)
                self.assertIsNotNone(result['path'])
                self.assertLessEqual(dist(result['path'][-1],hr.uv(points[rid]))*nav.UNIT,3.2)
        rejected=nav.plan_v3(hr.uv(ports['1112462']),points['1104006'],ports['1112462']['z'],2)
        self.assertIsNotNone(rejected)
        self.assertIsNone(rejected['path'])

    @skipUnless(nav.V4_ROOT.is_dir() and hr.atlas_points.ROOT.is_dir(),'无 v4 离线数据')
    def test_v4_auto_route_does_not_depend_on_recordings_or_projection(self):
        points={str(p['id']):p for p in hr.harvest_materials.breakthrough_materials()['金枝槲寄生']}
        ports={str(p['id']):p for p in hr.atlas_points.selectable().values()}
        ok=nav.plan_v4(hr.uv(ports['11142402']),points['1108001'],ports['11142402']['z'],2)
        self.assertIsNotNone(ok)
        self.assertIsNotNone(ok['path'])
        projected=nav.plan_v4(hr.uv(ports['1112462']),points['1104010'],ports['1112462']['z'],2)
        self.assertIsNotNone(projected)
        self.assertIsNone(projected['path'])
        self.assertIn(projected['reason'],('start_snap_failed','start_z_projected_off_level'))

    def test_route_from_prefers_v3_path_and_walk_visits_approach(self):
        run=hr.Run.__new__(hr.Run)
        run.cost=None
        run.note=Mock()
        target=dict(x=100,y=0,z=1000,u=120,v=90)
        entrance=dict(x=0,y=0,z=0)
        with patch.object(nav,'plan_v3',return_value={'path':((0,0),(60,40),(116,88))}) as plan, \
                patch.object(nav,'route',side_effect=AssertionError('有 v3 路线时不应调用 v1')):
            self.assertEqual(run.route_from((0,0),target,entrance,3),((0,0),(60,40),(116,88)))
        plan.assert_called_once_with((0,0),target,0,3)
        run.unit=nav.UNIT
        mover=Mock()
        mover.go.return_value=True
        self.assertTrue(run.walk_target(mover,target,2,((0,0),(60,40),(116,88))))
        calls=[call.args[0] for call in mover.go.call_args_list]
        self.assertIn((116*nav.UNIT,-88*nav.UNIT),calls)
        self.assertEqual(calls[-1],(120*nav.UNIT,-90*nav.UNIT))

    def test_verified_portal_plan_stitches_ground_segments(self):
        class Graph:
            nodes={'a':{'xyz_cm':(100,200,300)},'b':{'xyz_cm':(100,200,600)}}
            edges=[{'a':'a','b':'b','kind':'stairs','verified':True,'direction':'both','cost':4}]
        class Engine:
            portal_graph=Graph()
            def world_to_map(self,x,y):
                return (22.0,22.0)
            def find_collect_path(self,start,dest,pickup_radius=2.0):
                if dest==(100,200,300):
                    return {'ok':True,'path_uv':[[11.0,12.0],[13.0,14.0]],'distance_m':3.0}
                if dest==(500,600,600):
                    return {'ok':True,'path_uv':[[23.0,24.0],[33.0,34.0]],'distance_m':5.0}
                return {'ok':False}
        engine=Engine()
        result=nav._verified_portal_plan(engine,(0,0),(100,200,300),(500,600,600),2.0)
        self.assertEqual(result['reason'],'portal_graph_ok')
        self.assertEqual(list(result['path']),[(0.0,0.0),(11.0,12.0),(13.0,14.0),(22.0,22.0),
                                               (23.0,24.0),(33.0,34.0)])
        Graph.edges[0]['verified']=False
        self.assertIsNone(nav._verified_portal_plan(engine,(0,0),(100,200,300),(500,600,600),2.0))
