import unittest

from src.daily_flow.modules.exploration.grid_approach import approach
from src.daily_flow.modules.exploration.grid_layout import Layout
from src.daily_flow.modules.exploration.terrain_walk import Body, Patch


class GridPlanTest(unittest.TestCase):
    def setUp(self):
        # Only a narrow, straight walkway can connect the two objects.
        self.columns = {(x, y): [(-1, 0, True)] for x in range(-1, 18) for y in (-1, 0, 1)}
        self.layout = Layout((100, 80, 6), (260, 80, 0), (260, 80, 8), (270, 80, 0), (280, 80, 0))

    def plan(self, avoid, buffer=0):
        patch = Patch(self.columns, cell=10, body=Body(10, 18, 6))
        return approach(patch, (100, 80), self.layout, near=20, far=30, eye=14, above=12,
                        avoid=avoid, buffer=buffer, max_nodes=100)

    def test_starts_at_pedestal_and_stops_before_core(self):
        route = self.plan(set())
        self.assertEqual(route.excluded, 0)
        self.assertEqual(route.survey[0], (230, 80, 0))
        self.assertEqual(route.survey[-1], (130, 80, 0))

    def test_distance_to_fractional_core_uses_world_coordinates(self):
        self.layout = Layout((95.1, 80, 6), (260, 80, 0), (260, 80, 8), (270, 80, 0), (280, 80, 0))
        # 130 距核心 34.9，超出最远距离。120 距核心 24.9，仍能观测。
        self.assertEqual(self.plan(set()).survey[-1], (120, 80, 0))
        # 退到 150 时已超过 50 的复核上限。
        self.assertIsNone(self.plan({(2, 0)}, buffer=2))

    def test_fractional_target_does_not_hide_a_rail(self):
        columns = {(x, y): [(-1, 0, True)] for x in range(-2, 9) for y in range(-3, 4)}
        patch = Patch(columns, cell=10, body=Body(10, 18, 6))
        target = (.49, .49, 6)
        self.assertTrue(patch.visible((4, 1, 14), target))
        positions = patch.viewpoints(target, near=40, far=50, eye=14, above=12)
        self.assertNotIn((4, 1, 0), positions)
        self.assertIn((5, 1, 0), positions)
        columns[1, 1].append((0, 18, False))
        blocked = Patch(columns, cell=10, body=Body(10, 18, 6))
        self.assertTrue(blocked.visible((4, 1, 14), (0, 0, 6)))
        self.assertFalse(blocked.visible((4, 1, 14), target))

    def test_stand_back_from_uncertain_core(self):
        route = self.plan({(2, 0), (3, 0)}, buffer=1)
        self.assertEqual(route.excluded, 2)
        self.assertEqual(route.survey[-1], (150, 80, 0))
        self.assertIsNone(self.plan({(2, 0), (3, 0)}, buffer=2))

    def test_no_shortcut_across_uncertain_section(self):
        self.assertIsNone(self.plan({(8, 0)}))
        self.assertIsNone(self.plan({(13, 0), (14, 0)}))

    def test_target_blocked_by_wall_or_drop(self):
        self.columns[(1, 0)].append((3, 18, False))
        self.assertIsNone(self.plan(set()))
        self.columns[(1, 0)].pop()
        self.columns.pop((7, 1))
        self.assertIsNone(self.plan(set()))

    def test_recheck_sight_after_inset(self):
        self.columns[(4, 0)].append((6, 18, False))
        self.assertIsNone(self.plan({(2, 0), (3, 0)}))
