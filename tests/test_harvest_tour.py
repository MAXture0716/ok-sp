from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch
from contextlib import ExitStack

from src.daily_flow.modules import harvest_cluster as hc, harvest_run as hr, harvest_tour as tour, harvest_v5 as v5
from src import harvest_overlay


def point(pid,u,v=0,z=0):
    unit=hr.harvest_nav.UNIT
    return dict(id=str(pid),name='material',region='fixture',x=u*unit*100,y=v*unit*100,z=z,u=u,v=v)


def port(pid,u=0):
    return dict(point(pid,u),title=pid,code=pid)


def candidate(entry, points):
    origin=(entry['u'],entry['v'])
    legs=[]
    last=origin
    for p in points:
        end=(p['u'],p['v'])
        legs.append(hc.ClusterLeg(p,last,(last,end),end,10.))
        last=end
    return hc.ClusterCandidate(entry,origin,tuple(legs),(),10.,0.)


def plan(entry,points,kind='dynamic',alternatives=()):
    return hc.ClusterPlan(kind,tuple(points),candidate(entry,points),tuple(alternatives))


def route(start, target, z, radius):
    return {'path':(start,(target['u'],target['v'])), 'distance_m':1.5,
            'approach_z_cm':target['z']+15}


class HarvestTourTests(TestCase):
    def fixture(self,points,static=(),dynamic=(),limit=0):
        run=hr.Run.__new__(hr.Run)
        run.unit=hr.harvest_nav.UNIT
        run.ports=[(port('a'),(0.,0.)),(port('b',3),(3.,0.))]
        run.pose=(0.,0.,0.)
        run.visits,run.excluded=[],set()
        run.native,run.lease,run.frame,run.ground=Mock(),Mock(),None,None
        run.check,run.note,run.show_plan=Mock(),Mock(),Mock()
        run.task=NS(sleep=Mock(),info_set=Mock())
        run.sample=Mock(side_effect=lambda:(run.pose[0]*run.unit,-run.pose[1]*run.unit,run.pose[2]))
        def jump(target, choices):
            e,uv=choices[0];run.pose=(*uv,0.);return e['title']
        run.jump=Mock(side_effect=jump)
        run.record=Mock(side_effect=lambda p,via,reached:run.visits.append((p['name'],p['id'],via,reached)))
        def walk(mover,target,radius,path,**kwargs):
            run.pose=(*path[-1],0.);return True
        run.walk=walk
        run.walk_target=Mock(side_effect=walk)
        run.collect=Mock(side_effect=AssertionError('不准无地图直走'))
        st=ExitStack()
        self.addCleanup(st.close)
        st.enter_context(patch.object(hr.harvest_materials,'breakthrough_materials',return_value={'material':points}))
        r_seed=st.enter_context(patch.object(v5,'plans',return_value=list(static)))
        run.seed=r_seed
        run.planner=st.enter_context(patch.object(hc,'plan_clusters',return_value=list(dynamic)))
        run.query=st.enter_context(patch.object(hr.harvest_nav,'plan_auto',side_effect=route))
        st.enter_context(patch.object(hr.harvest_walk,'Walker'))
        st.enter_context(patch.object(harvest_overlay,'show',return_value=Mock()))
        st.enter_context(patch.object(harvest_overlay,'hide'))
        st.enter_context(patch.object(hr,'sleep'))
        run.execute=lambda:run.collect_cluster('material',limit,2,50, display_factory=harvest_overlay.displaying)
        return run

    def test_navigation_preflight_rejects_absent_or_invalid_v5_without_input(self):
        r=self.fixture([point('target',4)])
        with patch.object(hr.harvest_nav,'v4_available',return_value=False), \
                patch.object(hr.harvest_nav,'v3_available',return_value=False):
            for bad in (FileNotFoundError(), ValueError(), AttributeError()):
                r.seed.side_effect=bad
                self.assertFalse(r.navigation_available('material',2,50))
            r.seed.side_effect=None
            r.seed.return_value=[]
            self.assertFalse(r.navigation_available('material',2,50))
            r.seed.return_value=[plan(port('a'),[point('target',4)],kind='V5 synthetic')]
            self.assertTrue(r.navigation_available('material',2,50))
            self.assertFalse(r.navigation_available('material',3,50))
        r.jump.assert_not_called()
        r.walk_target.assert_not_called()

    def test_partial_static_route_plans_twenty_remaining_ids(self):
        # Synthetic analogue of real small-snail coverage: 1 static out of 21 candidates.
        points=[point(i,i) for i in range(1,22)]
        static=plan(port('a'),points[:1],kind='V5 trace')
        dynamic=plan(port('a'),points[1:3])
        r=self.fixture(points,[static],[dynamic])
        r.execute()
        self.assertIs(type(r.seed.call_args.args[3]),int)  # V5 JSON keys are '50'/'100'.
        remaining=r.planner.call_args.args[0]
        self.assertEqual([p['id'] for p in remaining],[str(i) for i in range(2,22)])
        self.assertEqual([v[1] for v in r.visits],['1','2','3'])
        self.assertTrue(any('2/20' in call.args[0] for call in r.note.call_args_list))
        self.assertTrue(all(v[-1] for v in r.visits))

    def test_limit_uses_static_without_expensive_supplement(self):
        points=[point(1,2),point(2,4)]
        r=self.fixture(points,[plan(port('a'),points[:1],kind='V5 trace')],[],limit=1)
        r.execute()
        r.planner.assert_not_called()
        self.assertEqual(len(r.visits),1)

    def test_failed_static_port_supplies_unattempted_targets_to_map(self):
        points=[point(1,3),point(2,5)]
        r=self.fixture(points,[plan(port('a'),points[:1],kind='V5 trace')],
                       [plan(port('b',3),points)])
        original=r.jump.side_effect
        def jump(t,choices):
            if choices[0][0]['id']=='a':
                r.excluded.add('a');return None
            return original(t,choices)
        r.jump.side_effect=jump
        r.execute()
        self.assertEqual([p['id'] for p in r.planner.call_args.args[0]],['1','2'])
        self.assertEqual([p[0]['id'] for p in r.planner.call_args.args[1]],['b'])
        self.assertEqual(len(r.visits),2)

    def test_dynamic_backup_port_can_visit_skipped_cluster_members_once(self):
        a,b=point(1,2),point(2,4)
        p=plan(port('a'),[a],alternatives=[candidate(port('b',3),[a,b])])
        r=self.fixture([a,b],[],[p])
        r.execute()
        self.assertEqual([v[1] for v in r.visits],['1','2'])
        self.assertEqual(r.jump.call_count,2)

    def test_missing_map_never_falls_back_to_blind_walk(self):
        r=self.fixture([point(1,3)])
        with patch.object(hr.harvest_nav, 'v3_available', return_value=False), \
                patch.object(hr.harvest_nav, 'v4_available', return_value=False):
            with self.assertRaisesRegex(RuntimeError,'没有可自动规划'):
                r.execute()
        self.assertTrue(any('缺少可用 V3/V4 导航地图' in call.args[0] for call in r.note.call_args_list))
        r.collect.assert_not_called()
        r.jump.assert_not_called()
        r.walk_target.assert_not_called()

    def test_stale_cached_pose_without_fresh_sample_aborts(self):
        p=point(1,9)
        r=self.fixture([p],[],[plan(port('a'),[p])])
        r.sample.side_effect=None
        r.sample.return_value=None
        with self.assertRaisesRegex(RuntimeError,'小地图未重新确认'):
            r.execute()
        r.query.assert_not_called()
        r.walk_target.assert_not_called()
        self.assertFalse(r.visits)

    def test_post_walk_result_needs_current_approach_and_replans_at_most_once(self):
        p=point(1,28)
        r=self.fixture([p],[],[plan(port('a'),[p])])
        # First walk reports true, but the current fix is still far from the resource.
        attempts=[]
        def walk(*args,**kwargs):
            attempts.append(args[3][0]);r.pose=(4.+len(attempts)*2,0.,0.)
            return True
        r.walk_target.side_effect=walk
        r.execute()
        self.assertEqual(attempts,[(0.,0.),(6.,0.)])
        self.assertEqual(r.walk_target.call_count,2)
        self.assertEqual(r.query.call_args_list[1].args[0],(6.,0.))
        self.assertFalse(r.visits[0][-1])
        self.assertNotIn('拾取',r.visits[0][-2])

    def test_map_height_reference_used_not_resource_z_on_next_leg(self):
        a,b=point(1,3,z=10),point(2,5,z=30)
        r=self.fixture([a,b],[],[plan(port('a'),[a,b])])
        r.execute()
        self.assertEqual(r.query.call_args_list[1].args[2],25)

    def test_walker_exception_stop_is_not_retried_or_recorded_success(self):
        p=point(1,10)
        r=self.fixture([p],[],[plan(port('a'),[p])])
        r.walk_target.side_effect=RuntimeError('F10')
        with self.assertRaisesRegex(RuntimeError,'F10'):
            r.execute()
        self.assertEqual(r.walk_target.call_count,1)
        self.assertFalse(r.visits)
        self.assertIsNone(r.goal)

    def test_unverified_vertical_or_endpoint_or_snap_rejected_before_walking(self):
        p=point(1,12)
        for extra in ({'reason':'portal_graph_ok'}, {'risks':['unverified_portal_candidate']},
                      {'snapped_start_m':3}, {'path':((0,0),(1,0))}):
            with self.subTest(extra=extra):
                r=self.fixture([p],[],[plan(port('a'),[p])])
                r.query.side_effect=lambda here,t,z,rad:{**route(here,t,z,rad),**extra}
                r.execute()
                r.walk_target.assert_not_called()
                self.assertFalse(r.visits[0][-1])

    def test_coordinate_unit_and_y_inversion(self):
        p=point(1,10,11)
        r=self.fixture([p],[],[plan(port('a'),[p])])
        r.pose=(12.,34.,45.)
        self.assertAlmostEqual(r._fresh_uv()[0],12.)
        self.assertAlmostEqual(r._fresh_uv()[1],34.)
        r.unit=0.8
        with self.assertRaisesRegex(RuntimeError,'比例'):
            r.execute()
        r.jump.assert_not_called()

    def test_guard_stops_planning_before_another_query(self):
        points=[point(1,2),point(2,4)]
        check=Mock()
        calls=[]
        def query(*args):
            calls.append(args[2]['id'])
            check.side_effect=RuntimeError('F10')
            return route(args[0],args[2],args[1],args[3])
        with self.assertRaisesRegex(RuntimeError,'F10'):
            hc.plan_clusters(points,[(port('a'),(0,0))],query=query,check=check)
        self.assertEqual(len(calls),1)

    def test_path_validation_uses_real_polyline_length_and_exact_origin(self):
        p=point(1,10)
        for path in ([(0,0),(0,1000),(10,0)],[(3,0),(10,0)],[(0,0),(float('nan'),0)]):
            result,reason=tour.checked_path({'path':path},(0,0),p,hr.harvest_nav.UNIT,2,50)
            self.assertIsNone(result,reason)
        result,_=tour.checked_path({'path':((0,0),(5,0),(10,0))},(0,0),p,hr.harvest_nav.UNIT,2,50)
        self.assertEqual(len(result),3)

    def test_v4_wrapper_exposes_actual_planned_approach_height(self):
        nav=hr.harvest_nav
        engine=Mock()
        engine.map_to_world.return_value=(1.,2.)
        engine.find_collect_path.return_value=dict(ok=True,path_uv=[(0,0),(5,0)],
            approach_xyz=[200,0,1234],snapped_start_m=.4,risks=['caution_cells:1'])
        with patch.object(nav,'_v4',return_value=engine):
            result=nav.plan_v4((0,0),point(1,5,z=5000),10,2)
        self.assertEqual(result['approach_z_cm'],1234)
        self.assertEqual(result['snapped_start_m'],.4)
        self.assertEqual(result['risks'],('caution_cells:1',))

    def test_real_walker_releases_simulated_held_key_on_stop(self):
        from src.daily_flow.modules import harvest_walk as hw
        held=[]; events=[]
        window=NS(hwnd=1)
        native=NS(size=(1920,1080),target=1,hwnd_window=window)
        def check():
            if held:
                raise RuntimeError('F10')
        def drive(keys,seconds,guard,release):
            guard()
            held.extend(keys);events.append(tuple(keys))
            try:
                guard()
            finally:
                held.clear()
        native.check=check
        native.run=drive
        executor=NS(method=NS(hwnd_window=window),check_enabled=Mock())
        task=NS(executor=executor)
        with patch.object(hw,'PlayerInput') as person, patch.object(hw,'sleep'):
            person.return_value.__enter__.return_value.acting.return_value=False
            w=hw.Walker(task,native,NS(assert_valid=Mock()),lambda:(0.,0.,0.),Mock())
            with self.assertRaisesRegex(RuntimeError,'F10'):
                w.follow([(0.,0.),(0.,10.)],(0.,10.),2.)
        self.assertEqual(len(events),1)
        self.assertEqual(held,[])
