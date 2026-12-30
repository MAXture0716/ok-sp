from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from math import dist

from src import harvest_overlay as overlay
from src.daily_flow.modules import harvest_walk as hw
from src.daily_flow.modules.street_ground import MAP_METRES, SIDE
from tests.test_harvest_walk import City


class Navigation(TestCase):
    def follow(self, city, points, target, landing=None, radius=2.):
        with patch.object(hw, 'PlayerInput') as person, patch.object(hw, 'monotonic', lambda: city.now), patch.object(hw, 'sleep', city.sleep):
            person.return_value.__enter__.return_value.acting.return_value = False
            self.plans, self.commands = [], []

            def on_plan(route, aim, escape):
                self.plans.append(route)
                self.commands.append((city.point, aim, escape))

            w = hw.Walker(city, city, SimpleNamespace(assert_valid=Mock()), city.sample, city.say,
                          on_plan=on_plan)
            if landing:
                w.frame = lambda: object()
                w.landing_ok = landing
            return w.follow(points, target, radius)

    def test_bends_and_safe_end(self):
        city = City(bounds=[(-2, 3, 2, 8)])
        points = [(0,0), (0,0), (5,0), (5,11), (0,11)]
        self.assertTrue(self.follow(city, points, (0,12.8)))
        self.assertTrue(all(p[-1] == points[-1] for p in self.plans))
        self.assertGreater(max(x for x,y in city.history), 4)
        self.assertLessEqual(dist(city.point,(0,12.8)), 2.)

    def test_shortcut_across_wall(self):
        city = City()
        self.assertTrue(self.follow(city, [(0,0),(6,0),(6,1.8),(0,1.8)],(0,1.8)))
        self.assertGreater(max(x for x,y in city.history), 5)

    def test_invalid_endpoint(self):
        city = City()
        self.assertFalse(self.follow(city, [(0,0),(0,5)], (0,9)))
        self.assertFalse(city.keys)

    def test_obstacle_and_rejoin(self):
        city = City(bounds=[(-1,3,1,4)])
        self.assertTrue(self.follow(city, [(0,0),(0,10)], (0,10)))
        self.assertTrue(any(abs(x) > 1 for x,y in city.history if 3 <= y <= 4))
        self.assertLessEqual(dist(city.point,(0,10)), 2.)

    def test_detour_shortens_only_the_current_leg(self):
        trail = hw.Trail(None)
        # 直行至 (0, 8) 后折回，不能因折返段离人更近就跳过拐点。
        trail.path = [(0, n) for n in range(9)] + [(-4, 8), (-4, 3), (0, 8)]
        trail.index = 4
        locked = (0, 8)
        self.assertEqual(hw._rejoin_goal(trail, (0, 2), locked), locked)
        self.assertEqual(hw._rejoin_goal(trail, (-4.48, 2.8), locked), (0, 6))
        self.assertEqual(trail.index, 4)
        # 既不能倒回已走完的部分，也不能因找不到投影点而改走其他段。
        for here, goal in [((0, -3), locked), ((-4.48, 2.8), (0, 7.9))]:
            self.assertGreater(dist(here, hw._rejoin_goal(trail, here, goal)), hw.PLAN_REACH)

    def test_detour_never_requests_a_long_input(self):
        for angle, speed in ((0, 7), (45, 7), (90, 7), (135, 4.4), (180, 7)):
            with self.subTest(angle=angle, speed=speed):
                city = City(angle, speed=speed, bounds=[(-1, 3, 1, 4)])
                self.assertTrue(self.follow(city, [(0, 0), (0, 10)], (0, 10)), city.messages)
                self.assertTrue(any(escape for _, _, escape in self.commands))
                for here, aim, escape in self.commands:
                    self.assertLessEqual(dist(here, aim), (4 if escape else 6) + 1e-9)
                self.assertFalse(city.held)

    def test_wall_no_infinite_retry(self):
        city = City(bounds=[(-10,3,10,4)])
        self.assertFalse(self.follow(city, [(0,0),(0,10)], (0,10)))
        self.assertFalse(city.held)
        self.assertLess(city.now, 10)

    def test_blocked(self):
        city = City(speed=0)
        self.assertFalse(self.follow(city, [(0,0),(0,9)], (0,9)))
        self.assertFalse(city.held)
        self.assertLess(city.now, 10)

    def railing(self, success, safe, jitter):
        city = City(bounds=[(-10,3,10,4)])
        def jump(step, keys, guard, observe):
            self.assertEqual((step, keys), ('w', ('space',)))
            if success:
                city.bounds = []
            city.run(tuple(step), .9, guard, lambda: observe(step) is None)
        city.run_route_action = Mock(side_effect=jump)
        if jitter:
            def sway():
                x,y = city.point
                return (x+(.38 if len(city.history)%2 else -.38) if 2.7 < y < 3 else x,y,0.)
            city.sample = sway
        with patch('src.daily_flow.modules.street_ui.can_climb', side_effect=AssertionError('不应依赖文字提示')):
            result = self.follow(city, [(0,0),(0,12)], (0,12), lambda *_: safe)
        self.assertEqual(result, success, city.messages)
        self.assertEqual(city.run_route_action.call_count, int(safe), city.messages)
        self.assertFalse(city.held)

    def test_sway_filter(self):
        samples = [(i*.1,(-1)**i*.6,0,0) for i in range(6)]
        self.assertTrue(hw.lateral_stall(samples,.6,(.6,0),0))
        self.assertFalse(hw.lateral_stall(samples,.6,(.6,1),0))
        self.assertFalse(hw.lateral_stall(samples,.6,(.6,0),90))

    def test_short_leg(self):
        self.assertTrue(self.follow(City(), [(0,0),(0,2.24)], (0,3.8)))

    def test_vault(self):
        self.railing(True, True, True)

    def test_low_fence(self):
        self.railing(True, True, False)

    def test_no_repeat_jump(self):
        self.railing(False, True, True)

    def test_no_landing(self):
        self.railing(False, False, True)

    def test_landing_map(self):
        from src.daily_flow.modules import harvest_nav
        with patch.object(harvest_nav, '_v4') as load:
            nav = load.return_value
            nav.map_to_world.side_effect = lambda x,y: (x,y)
            for extra, valid in [({}, True), (dict(height_m=6.), False),
                                 (dict(surface='water'), False), (dict(height_m=None), False),
                                 (dict(obstacle_type='bridge_railing'), False), (dict(walkable=False), False)]:
                def info(x,y):
                    cell = dict(height_m=10., walkable=True)
                    if x >= 2:
                        cell.update(extra)
                    return cell
                nav.is_walkable.side_effect = info
                self.assertEqual(harvest_nav.safe_landing((0,0), (1,0), 1), valid)

    def test_v5_bundle(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from src.daily_flow.modules import harvest_v5 as v5

        def point(key, u):
            return dict(id=key,u=u,v=0.,x=u*v5.UNIT*100,y=0.,z=0.)
        entry = point('entry', 0.)
        target1, target2, distant = point('one', 2.), point('two', 6.), point('far', 500.)
        bundle = {'50':{'fixture':[
            ['unknown','absent',[['one',[],[[0.,0.],[2.,0.]]]]],
            ['route','entry',[['two',['one'],[[0.,0.],[2.,0.],[4.,0.],[6.,0.]]],
                              ['one',[],[[6.,0.],[2.,0.]]],
                              ['far',[],[[6.,0.],[8.,0.]]]]]
        ]}}
        with TemporaryDirectory() as folder:
            source = Path(folder) / 'fixture.json'
            source.write_text(json.dumps(bundle), encoding='utf8')
            plans = v5.plans('fixture',[target1,target2,distant],[(entry,(0.,0.))],50,source=source)
            self.assertEqual(len(plans),1)
            self.assertEqual([leg.target['id'] for leg in plans[0].candidate.legs],['one','two'])
            for leg in plans[0].candidate.legs:
                self.assertIsNone(v5.path_from(leg,(100.,100.),2))
                path = v5.path_from(leg,leg.start_uv,2)
                self.assertIsNotNone(path)
                def metres(p):
                    return p[0]*v5.UNIT,-p[1]*v5.UNIT
                city = City(yaw=37)
                city.point = metres(leg.start_uv)
                self.assertTrue(self.follow(city,list(map(metres,path)),metres((leg.target['u'],leg.target['v']))))
            # 仅本地可选 V5 文件缺失，保留原 OSError 供上层回退地图规划。
            with self.assertRaises(OSError):
                v5.plans('fixture',[target1],[(entry,(0.,0.))],50,source=source.with_name('missing.json'))

    def test_local_v5_bundle(self):
        from pathlib import Path
        from src.daily_flow.modules import harvest_v5 as v5, harvest_run as h, harvest_materials
        if not h.atlas_points.ROOT.is_dir() or not Path(v5.__file__).with_suffix('.json').is_file():
            self.skipTest('缺少本机地图/V5资料，独立合成 fixture 另行覆盖')
        grid = h.pack.load_pack(h.atlas_points.ROOT).grid
        ports = [(r,grid.world_to_map(r['x'],r['y'])) for r in h.atlas_points.selectable().values()]
        for name,count,points in [('金枝槲寄生',6,22),('小罐螺',1,1)]:
            pool = harvest_materials.breakthrough_materials()[name]
            plans = v5.plans(name,h.near_targets(name,pool,ports,50),ports,50)
            self.assertEqual(len(plans),count)
            ids = set()
            for plan in plans:
                pos = plan.candidate.entrance_pos
                for leg in plan.candidate.legs:
                    key = leg.target['id']
                    self.assertNotIn(key,ids)
                    ids.add(key)
                    self.assertIsNone(v5.path_from(leg,(0,0),2))
                    route = v5.path_from(leg,pos,2)
                    if key == '1104009':
                        self.assertIsNone(route)
                        continue
                    self.assertTrue(route)
                    def metres(p):
                        return p[0]*v5.UNIT,-p[1]*v5.UNIT
                    city = City(yaw=37)
                    city.point = metres(pos)
                    self.assertTrue(self.follow(city,list(map(metres,route)),metres(h.uv(leg.target))),key)
                    pos = city.point[0]/v5.UNIT,-city.point[1]/v5.UNIT
            self.assertEqual(len(ids),points)

    def test_radius_one(self):
        from src.daily_flow.modules import harvest_v5 as v5
        leg = SimpleNamespace(target=dict(u=10,v=0,z=0),start_uv=(0,0),
                              approach_uv=(6,0),path_uv=((0,0),(3,0),(6,0)))
        for last in [6,8]:
            plan = Mock(return_value={'path':[(6,0),(last,0)]})
            route = v5.path_from(leg,(0,0),1,plan)
            if last == 6:
                self.assertIsNone(route)
            else:
                self.assertEqual(route[1:-1],leg.path_uv)
                self.assertTrue(self.follow(City(),[(x*v5.UNIT,0) for x,y in route],
                                            (10*v5.UNIT,0),radius=1))

    def test_rotated_and_lost(self):
        ground = Mock(side_effect=[(2,3,90),None,(2,4,90)])
        route = SimpleNamespace(origin=(2,3),axis=90,path=[(0,0),(0,5)],index=1,offset=0)
        self.addCleanup(overlay.hide)
        feed = overlay.PatrolMap(1,ground,route,'测试')
        self.assertEqual(feed(None,1),(2,3,90))
        item = overlay._live.snapshot[2][0]
        self.assertAlmostEqual(item['u'],SIDE/2+7/MAP_METRES)
        self.assertAlmostEqual(item['v'],SIDE/2-3/MAP_METRES)
        self.assertIsNone(feed(None,2))
        self.assertTrue(overlay._live.snapshot[2][0]['lost'])
        feed(None,3)
        self.assertNotIn('lost',overlay._live.snapshot[2][0])
