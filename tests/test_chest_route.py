"""#190 只用临时合成地图和轨迹。"""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src.daily_flow.modules.exploration.chest_route import next_chest
from src.daily_flow.modules.exploration.locate import Fix
from src.daily_flow.modules.exploration.resources import verify_resource_dir, write_synthetic_resource_pack
from src.daily_flow.modules.exploration.route import MapResourceRef, Route, RoutePoint, RouteSegment, RouteStop


class ChestRouteTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.loaded = verify_resource_dir(write_synthetic_resource_pack(self.root / 'source'))
        self.resource = MapResourceRef('synth:linhe_ground_v1', region_id='linhe', units_per_px=39.0625)
        self.fix = Fix(True, 'ok', 2., 3, (80., 80.), confidence=.95)
        self.opts = dict(epoch=3, after_stamp=1., verified={('a', 'one'), ('b', 'one')},
                         blocked=set(), excluded=set(), pending_review=False)
        self.near = self.route('a', [(80, 80), (80, 60), (92, 60), (92, 80)])
        self.fast = self.route('b', [(80, 80), (98, 80), (105, 80)])

    def route(self, key, coords):
        segment = RouteSegment('one', tuple(RoutePoint(*xy) for xy in coords))
        stop = RouteStop('box', '普通箱', 'chest_interact', *coords[-1], 'one', len(coords) - 1)
        return Route('路线', self.resource, segment.points[0], (segment,), (stop,), route_id=key)

    def choose(self, *routes, **settings):
        return next_chest(routes, self.loaded, self.resource, self.fix, **{**self.opts, **settings})

    def test_shorter_walk_beats_closer_marker_in_both_directions(self):
        for x in (55, 105):
            route = self.route('b', [(80, 80), ((x + 80) / 2, 80), (x, 80)])
            leg = self.choose(self.near, route)
            self.assertEqual((leg.route_id, leg.distance_px), ('b', 25))
            self.assertEqual(leg.points[-1], (x, 80))

    def test_no_reverse_or_shortcut_from_another_floor(self):
        self.fix = replace(self.fix, position=(105, 80))
        self.assertIsNone(self.choose(self.fast))
        self.fix = replace(self.fix, position=(80, 80))
        for ref in (replace(self.resource, floor='upper'), replace(self.resource, region_id='other')):
            self.assertIsNone(self.choose(replace(self.fast, resource=ref)))

    def test_fresh_fix_and_clear_journal_required(self):
        self.assertIsNone(self.choose(self.fast, pending_review=True))
        self.assertIsNone(self.choose(self.fast, after_stamp=2.))
        self.assertIsNone(self.choose(self.fast, epoch=4))
        for changes in (dict(confirmed=False), dict(position=None), dict(position=(float('nan'), 80))):
            old = self.fix
            self.fix = replace(old, **changes)
            self.assertIsNone(self.choose(self.fast))
            self.fix = old

    def test_blocked_unverified_or_done(self):
        for reason in (dict(blocked={('b', 'one')}), dict(verified={('a', 'one')}),
                       dict(excluded={('b', 'box')})):
            self.assertEqual(self.choose(self.fast, self.near, **reason).route_id, 'a')
        self.assertIsNone(self.choose(self.fast, self.fast))

    def test_stop_binding_and_intervening_actions(self):
        box = self.fast.stops[0]
        for stops in ((replace(box, point_index=20),), (replace(box, point_index=0),),
                      (replace(box, segment_id=None),), (box, replace(box, stop_id='also')),
                      (box, replace(box, stop_id='hold', u=98, point_index=1, action='pause'))):
            self.assertIsNone(self.choose(replace(self.fast, stops=stops)))

    def test_multiple_stops_and_segment_gap_cost(self):
        first = self.fast.segments[0]
        second = RouteSegment('two', (RoutePoint(108, 80), RoutePoint(120, 80)))
        end = RouteStop('end', '次站', 'chest_interact', 120, 80, 'two', 1)
        route = replace(self.fast, segments=(first, second), stops=(end, *self.fast.stops))
        self.assertEqual(self.choose(route).stop.stop_id, 'box')
        opts = dict(excluded={('b', 'box')})
        self.assertIsNone(self.choose(route, **opts))
        leg = self.choose(route, verified={('b', 'one'), ('b', 'two')}, **opts)
        self.assertEqual((leg.stop.stop_id, leg.distance_px), ('end', 40))

    def test_resource_and_continuity_checks(self):
        broken = replace(self.fast.segments[0], interrupted=True)
        self.assertIsNone(self.choose(replace(self.fast, segments=(broken,))))
        self.assertIsNone(self.choose(self.route('b', [(80, 80), (142, 80)])))
        self.loaded = verify_resource_dir(write_synthetic_resource_pack(self.root / 'unknown', supported=False))
        self.assertIsNone(self.choose(self.fast))
        self.loaded = None
        self.assertIsNone(self.choose(self.fast))
