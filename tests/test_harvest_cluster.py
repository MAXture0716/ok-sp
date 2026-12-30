from math import hypot
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from src.daily_flow.modules import harvest_cluster as hc, harvest_run as hr


def point(pid, x, y, z=0):
    return dict(id=str(pid), name='金枝槲寄生', x=float(x), y=float(y), z=float(z),
                u=float(x) / 100, v=float(y) / 100)


def port(pid, x, y, z=0):
    return dict(id=pid, title=pid, x=float(x), y=float(y), z=float(z),
                u=float(x) / 100, v=float(y) / 100)


def fake_query(fail_from_other=None):
    def query(start_uv, start_z, target, radius, cache):
        if (fail_from_other is not None and target['id'] == fail_from_other
                and tuple(start_uv) != (0.0, 0.0)):
            return {'path': None, 'reason': 'blocked_from_cluster'}
        goal = (target['u'], target['v'])
        distance = hypot(goal[0] - start_uv[0], goal[1] - start_uv[1])
        return {'path': (tuple(start_uv), goal), 'distance_m': distance,
                'approach_uv': goal, 'reason': 'ok'}
    return query


class ClusterPlannerTests(TestCase):
    def test_groups_nearby_points_and_prefers_dense_cluster(self):
        points = [point(1, 100, 0), point(2, 300, 0), point(3, 500, 0), point(4, 10000, 0)]
        ports = [(port('T1', 0, 0), (0.0, 0.0)), (port('T2', 10000, 0), (100.0, 0.0))]
        plans = hc.plan_clusters(points, ports, hc.PlannerConfig(), fake_query())
        self.assertEqual(len(plans), 2)
        first, second = plans[0].candidate, plans[1].candidate
        self.assertEqual((len(first.legs), len(second.legs)), (3, 1))
        self.assertEqual(first.entrance['id'], 'T1')
        self.assertEqual([leg.target['id'] for leg in first.legs], ['1', '2', '3'])
        self.assertAlmostEqual(first.total_walk_m, 5.0)

    def test_mid_tour_unreachable_point_is_skipped(self):
        points = [point(1, 100, 0), point(2, 300, 0), point(3, 500, 0)]
        ports = [(port('T1', 0, 0), (0.0, 0.0))]
        plans = hc.plan_clusters(points, ports, hc.PlannerConfig(), fake_query('3'))
        self.assertEqual(len(plans), 1)
        candidate = plans[0].candidate
        self.assertEqual([leg.target['id'] for leg in candidate.legs], ['1', '2'])
        self.assertEqual([(p['id'], reason) for p, reason in candidate.skipped],
                         [('3', 'blocked_from_cluster')])

    def test_height_bands_are_not_merged(self):
        groups = hc.cluster_points([point(1, 0, 0, 0), point(2, 100, 0, 2000)], 12, 6)
        self.assertEqual(len(groups), 2)

    def test_walk_limit_trims_cluster(self):
        points = [point(1, 100, 0), point(2, 300, 0), point(3, 500, 0)]
        ports = [(port('T1', 0, 0), (0.0, 0.0))]
        plans = hc.plan_clusters(points, ports, hc.PlannerConfig(max_walk_m=3.0), fake_query())
        candidate = plans[0].candidate
        self.assertEqual([leg.target['id'] for leg in candidate.legs], ['1', '2'])
        self.assertTrue(any(reason == 'cluster_walk_limit' for _, reason in candidate.skipped))

    def test_path_longer_than_reach_is_skipped(self):
        points = [point(1, 100, 0), point(2, 300, 0)]
        ports = [(port('T1', 0, 0), (0.0, 0.0))]
        def query(start_uv, start_z, target, radius, cache):
            if target['id'] == '2':
                return {'path': None, 'reason': 'blocked'}
            return {'path': ((0.0, 0.0), (1.0, 0.0)), 'distance_m': 60.0,
                    'approach_uv': (1.0, 0.0), 'reason': 'ok'}
        plans = hc.plan_clusters(points, ports, hc.PlannerConfig(reach_m=50), query)
        self.assertEqual(plans, [])
        # target 1 exceeds reach and target 2 is blocked: no route should be planned


def fake_result(start, target, z, radius):
    return dict(path=(tuple(start),(target['u'],target['v'])),distance_m=1.0,
                approach_uv=(target['u'],target['v']))


class ClusterExecutionTests(TestCase):
    def make_run(self, plan):
        run = hr.Run.__new__(hr.Run)
        run.check, run.note, run.show_plan = Mock(), Mock(), Mock()
        run.port = (port('T1', 0, 0), (0.0, 0.0))
        run.ports = [run.port]
        run.excluded = set()
        run.visits = []
        run.unit = hr.harvest_nav.UNIT
        run.pose = (0.0, 0.0, 0.0)
        run.plan, run.goal, run.remaining = (), None, ()
        run.native, run.lease, run.sample, run.frame = Mock(), Mock(), Mock(), None
        run.ground = None
        run.task = SimpleNamespace(sleep=Mock(), info_set=Mock())
        run.record = Mock(side_effect=lambda item, via, reached: run.visits.append(
            (item['name'], item['id'], None, item['x'], item['y'], item['z'], via,
             '已靠近' if reached else '受阻跳过')))
        run.route_from = Mock(return_value=((0.0, 0.0), (0.01, 0.0)))
        run.jump = Mock(return_value='入口')
        run.sample.side_effect = lambda: (run.pose[0]*run.unit,-run.pose[1]*run.unit,run.pose[2])
        def walk(target, success):
            if success:
                run.pose = (target['u'],target['v'],0.)
            return success
        run.walk = walk
        outcomes = iter((True,False,True))
        run.walk_target = Mock(side_effect=lambda mover,target,*a,**kw: walk(target,next(outcomes)))
        return run

    def test_one_teleport_three_targets_continues_after_block(self):
        points = [point(1, 100, 0), point(2, 300, 0), point(3, 500, 0)]
        legs = tuple(hc.ClusterLeg(p, (0.0, 0.0), ((0.0, 0.0), (0.01, 0.0)), (0.01, 0.0), 1.0)
                     for p in points)
        candidate = hc.ClusterCandidate(port('T1', 0, 0), (0.0, 0.0), legs, (), 3.0, 1.0)
        plan = hc.ClusterPlan('cluster_00', tuple(points), candidate, ())
        run = self.make_run(plan)
        with patch.object(hr.harvest_materials, 'breakthrough_materials', return_value={'金枝槲寄生': points}), \
                patch.object(hr, 'near_targets', return_value=points), \
                patch.object(hr.harvest_cluster, 'plan_clusters', return_value=[plan]), \
                patch.object(hr.harvest_nav, 'plan_auto', side_effect=fake_result), \
                patch.object(hr.harvest_walk, 'Walker') as walker:
            run.collect_cluster('金枝槲寄生', 0, 2, 50)
        self.assertEqual(run.jump.call_count, 1)
        self.assertEqual(run.walk_target.call_count, 3)
        self.assertEqual([v[-1] for v in run.visits], ['已靠近', '受阻跳过', '已靠近'])
        self.assertEqual(len(run.visits), 3)
        walker.assert_called_once()

    def test_no_clusters_raises_without_input(self):
        run = self.make_run(None)
        with patch.object(hr.harvest_materials, 'breakthrough_materials', return_value={'金枝槲寄生': [point(1, 0, 0)]}), \
                patch.object(hr, 'near_targets', return_value=[point(1, 0, 0)]), \
                patch.object(hr.harvest_cluster, 'plan_clusters', return_value=[]):
            with self.assertRaisesRegex(RuntimeError, '没有可自动规划'):
                run.collect_cluster('金枝槲寄生', 0, 2, 50)
        run.jump.assert_not_called()
        run.walk_target.assert_not_called()

    def test_map_overlay_is_shown_while_cluster_walks(self):
        from src import harvest_overlay
        points = [point(1, 100, 0), point(2, 300, 0)]
        legs = tuple(hc.ClusterLeg(p, (0.0, 0.0), ((0.0, 0.0), (0.01, 0.0)), (0.01, 0.0), 1.0)
                     for p in points)
        candidate = hc.ClusterCandidate(port('T1', 0, 0), (0.0, 0.0), legs, (), 2.0, 1.0)
        plan = hc.ClusterPlan('cluster_00', tuple(points), candidate, ())
        run = self.make_run(plan)
        display = Mock()
        with patch.object(hr.harvest_materials, 'breakthrough_materials', return_value={'金枝槲寄生': points}), \
                patch.object(hr, 'near_targets', return_value=points), \
                patch.object(hr.harvest_cluster, 'plan_clusters', return_value=[plan]), \
                patch.object(hr.harvest_nav, 'plan_auto', side_effect=fake_result), \
                patch.object(harvest_overlay, 'show', return_value=display) as show, \
                patch.object(hr.harvest_walk, 'Walker'):
            run.collect_cluster('金枝槲寄生', 0, 2, 50, display_factory=harvest_overlay.displaying)
        self.assertIsNone(harvest_overlay._live)
        show.assert_called_once_with(run.native.target, run.ground)
        shown_goals = [call.args[1] for call in display.call_args_list if call.args and call.args[1]]
        self.assertTrue(shown_goals)
        self.assertEqual(shown_goals[0][0]['cluster_markers'], ((3.0, 0.0),))

    def test_material_frontend_helpers_refuse_child_or_background_without_input(self):
        from src.daily_flow.modules import atlas_drag, gather_travel, harvest_walk, material_walk
        for mode in ('child', 'background'):
            native = SimpleNamespace(is_child_session=mode=='child', is_background=mode=='background',
                                     size=(1920,1080), check=Mock(), drag_map=Mock(),
                                     open_harvest_map=Mock(), run_route_action=Mock())
            task = SimpleNamespace(executor=SimpleNamespace(trigger_tasks=[]))
            lease=SimpleNamespace(assert_valid=Mock())
            # 此处传入的目标均合法，拒绝原因只能是运行环境而非参数错误。
            for action in (
                    lambda: atlas_drag.drag(task,native,lease,(100,50),Mock()),
                    lambda: hr.Run(task,native,lease),
                    lambda: harvest_walk.Walker(task,native,lease,Mock(),Mock()).go((10.,10.),2.),
                    lambda: material_walk.walk(task,[(0.,0.),(0.,2.)],Mock(),Mock(),native,lease)):
                with self.subTest(mode=mode, action=action):
                    with self.assertRaisesRegex(RuntimeError, '前台'):
                        action()
            if mode=='child':
                with self.assertRaisesRegex(RuntimeError, '前台'):
                    gather_travel._Map(task,native,lease).guard()
            native.check.assert_not_called()
            native.drag_map.assert_not_called()
            native.open_harvest_map.assert_not_called()
            native.run_route_action.assert_not_called()

    def test_display_is_closed_and_flow_reset_on_stop(self):
        from src import harvest_overlay
        self.addCleanup(harvest_overlay.hide)
        run = self.make_run(None)
        item = point(1, 100, 0)

        def interrupted(*args):
            self.assertIsNotNone(harvest_overlay._live)
            run.goal, run.plan, run.remaining = ('goal',), ('plan',), ('remaining',)
            raise RuntimeError('F10')

        with patch.object(hr.harvest_materials, 'breakthrough_materials',
                          return_value={'金枝槲寄生': [item]}), \
                patch.object(hr, 'near_targets', return_value=[item]), \
                patch.object(run, '_walk_clusters', side_effect=interrupted):
            with self.assertRaisesRegex(RuntimeError, 'F10'):
                run.collect_cluster('金枝槲寄生', 0, 2, 50, display_factory=harvest_overlay.displaying)
        self.assertIsNone(harvest_overlay._live)
        self.assertEqual((run.goal, run.plan, run.remaining), (None, (), ()))
        self.assertIsNone(run.display(None, None, ()))
        run.jump.assert_not_called()
        run.walk_target.assert_not_called()

    def test_radius_one_is_used_by_planner_and_walker(self):
        points = [point(1, 100, 0)]
        legs = (hc.ClusterLeg(points[0], (0.0, 0.0), ((0.0, 0.0), (.01, 0.0)), (.01, 0.0), 1.0),)
        candidate = hc.ClusterCandidate(port('T1', 0, 0), (0.0, 0.0), legs, (), 1.0, 1.0)
        plan = hc.ClusterPlan('cluster_00', tuple(points), candidate, ())
        run = self.make_run(plan)
        with patch.object(hr.harvest_materials, 'breakthrough_materials', return_value={'金枝槲寄生': points}), \
                patch.object(hr, 'near_targets', return_value=points), \
                patch.object(hr.harvest_cluster, 'plan_clusters', return_value=[plan]) as planner, \
                patch.object(hr.harvest_nav, 'plan_auto', side_effect=fake_result) as auto, \
                patch.object(hr.harvest_walk, 'Walker'):
            run.collect_cluster('金枝槲寄生', 0, 1, 50)
        self.assertEqual(planner.call_args.args[2].visit_radius_m, 1.0)
        self.assertEqual(auto.call_args.args[3], 1.0)

    def test_unreachable_leg_is_recorded_and_skipped(self):
        points = [point(1, 100, 0), point(2, 300, 0), point(3, 500, 0)]
        legs = tuple(hc.ClusterLeg(p, (0.0, 0.0), ((0.0, 0.0), (0.01, 0.0)), (0.01, 0.0), 1.0)
                     for p in points)
        candidate = hc.ClusterCandidate(port('T1', 0, 0), (0.0, 0.0), legs, (), 3.0, 1.0)
        plan = hc.ClusterPlan('cluster_00', tuple(points), candidate, ())
        run = self.make_run(plan)
        run.walk_target = Mock(side_effect=lambda mover,target,*a,**kw:run.walk(target,True))
        def results(start,target,z,radius):
            if target['id'] == '2':
                return {'path': None, 'reason': 'no_walkable_path_found'}
            return fake_result(start,target,z,radius)
        with patch.object(hr.harvest_materials, 'breakthrough_materials', return_value={'金枝槲寄生': points}), \
                patch.object(hr, 'near_targets', return_value=points), \
                patch.object(hr.harvest_cluster, 'plan_clusters', return_value=[plan]), \
                patch.object(hr.harvest_nav, 'plan_auto', side_effect=results), \
                patch.object(hr.harvest_walk, 'Walker'):
            run.collect_cluster('金枝槲寄生', 0, 2, 50)
        self.assertEqual([v[-1] for v in run.visits], ['已靠近', '受阻跳过', '已靠近'])
        self.assertIn('规划跳过:no_walkable_path_found', run.visits[1][-2])
        self.assertEqual(run.walk_target.call_count, 2)


class MinimapCheckTests(TestCase):
    def test_minimap_adapter_reads_fresh_frames_and_keeps_change_mode_off(self):
        from src.daily_flow import battle_mode, minimap_lock
        from src.daily_flow.frame_gate import FrameGate
        from src.daily_flow.journal import ActionJournal
        from pathlib import Path
        from tempfile import TemporaryDirectory

        class Task:
            executor = SimpleNamespace(feature_set=None)

            @staticmethod
            def next_frame():
                return np.zeros((1080, 1920, 3), dtype=np.uint8)

        session = SimpleNamespace(task=Task(), native=SimpleNamespace(size=(1920, 1080)),
                                  lease=Mock(), gate=FrameGate(), check=Mock(),
                                  world=Mock(return_value=True))
        folder = Path(self.enterContext(TemporaryDirectory()))
        journal = ActionJournal(folder/'daily-pending.json',folder/'estate-pending.txt')
        with patch.object(hr, 'ActionJournal', return_value=journal), \
                patch.object(minimap_lock, 'rotating', return_value=True) as rotating, \
                patch.object(battle_mode, 'available', return_value=True), \
                patch.object(battle_mode, 'ensure_simple') as ensure:
            hr.Run.prepare_minimap(session)
        self.assertEqual(rotating.call_count, 2)
        ensure.assert_called_once()
        self.assertFalse(ensure.call_args.kwargs.get('change_mode', True))
