"""人工几何场景。没有用坐标接近代替地面连通。"""
import unittest

from src.daily_flow.modules.exploration.terrain_walk import Body, Patch


def deck(z):
    return (z-1, z, True)


def flat():
    return {(x, y): [deck(0)] for x in range(-9, 10) for y in range(-9, 10)}


def patch(data):
    return Patch(data, cell=10, body=Body(10, 18, 6))


class WalkTests(unittest.TestCase):
    def test_upper_and_lower_decks_do_not_connect(self):
        grid = flat()
        for spans in grid.values():
            spans.append(deck(35))
        area = patch(grid)
        self.assertEqual(area.surfaces(0, 0), ((0, 0, 0), (0, 0, 35)))
        self.assertFalse(area.route((0, 0, 0), {(0, 0, 35)}, max_nodes=1000))

    def test_stair_and_landing(self):
        grid = {(x, y): [deck(5*min(5, max(x, 0)))] for x in range(-2, 9) for y in range(-2, 3)}
        area = patch(grid)
        path = area.route((0, 0, 0), {(6, 0, 25)}, max_nodes=120)
        self.assertEqual([p[2] for p in path], [0, 5, 10, 15, 20, 25, 25])
        self.assertFalse(area.route((0, 0, 0), {(6, 0, 25)}, max_nodes=1))

    def test_orphan_nearby_goal_and_blocked_starts(self):
        grid = flat()
        for i in range(-9, 10):
            grid.pop((0, i))
        area = patch(grid)
        self.assertFalse(area.route((-2, 0, 0), {(2, 0, 0)}, max_nodes=900))
        path = area.connect({(-2, 0, 0), (0, 0, 0)}, {(2, 0, 0), (-7, 0, 0)}, max_nodes=900)
        self.assertEqual(path[0], (-2, 0, 0))
        self.assertEqual(path[-1], (-7, 0, 0))

    def test_body_clearance_and_overlapping_top(self):
        grid = flat()
        grid[0, 0].append(deck(5))
        self.assertEqual(patch(grid).surfaces(0, 0), ((0, 0, 5),))
        grid[1, 0].append((12, 40, False))
        self.assertFalse(patch(grid).surfaces(0, 0))

    def test_wide_body_detours_around_rail_or_abrupt_step(self):
        for obstacle in ([(11, 19, False), deck(0)], [deck(0), deck(19)], [deck(19)], [deck(-19)]):
            with self.subTest(obstacle=obstacle):
                grid = flat()
                grid[2, 0] = obstacle
                area = Patch(grid, cell=10, body=Body(20, 60, 10))
                self.assertFalse(area.surfaces(0, 0))
                path = area.route((0, -3, 0), {(0, 3, 0)}, max_nodes=500)
                self.assertTrue(path)
                self.assertNotIn((0, 0, 0), path)

    def test_wide_body_can_span_multiple_connected_stairs(self):
        grid = {(x, y): [deck(5*x)] for x, y in flat()}
        area = Patch(grid, cell=10, body=Body(20, 60, 6))
        path = area.route((0, 0, 0), {(4, 0, 20)}, max_nodes=100)
        self.assertEqual([p[2] for p in path], [0, 5, 10, 15, 20])

    def test_diagonal_does_not_cut_corner(self):
        grid = flat()
        grid.pop((2, -1))
        area = patch(grid)
        path = area.route((0, 0, 0), {(1, 1, 0)}, max_nodes=200)
        self.assertEqual(len(path), 3)

    def test_sightline_rejects_obstacle_and_missing_columns(self):
        grid = flat()
        def points():
            return patch(grid).viewpoints((0, 0, 6), near=45, far=55, eye=13, above=10)
        self.assertIn((5, 0, 0), points())
        grid[2, 0].append((8, 25, False))
        self.assertNotIn((5, 0, 0), points())
        self.assertIn((-5, 0, 0), points())
        grid.pop((-2, 0))
        self.assertNotIn((-5, 0, 0), points())

    def test_missing_heights_and_flags_are_not_ground(self):
        area = patch(flat())
        for invalid in (None, False, float('nan')):
            self.assertFalse(area.route((0, 0, invalid), {(1, 0, 0)}, max_nodes=20))
            self.assertFalse(area.route((0, 0, 0), {(1, 0, invalid)}, max_nodes=20))
        self.assertFalse(area.route((True, 0, 0), {(0, 0, 0)}, max_nodes=20))

    def test_negative_fractional_target_and_cell_boundary(self):
        grid = flat()
        grid[-1, 0].append((4, 10, False))
        area = patch(grid)
        self.assertTrue(area.visible((2, 0, 7), (-.49, 0, 6)))
        self.assertFalse(area.visible((2, 0, 7), (-.5, 0, 6)))
        self.assertFalse(area.visible((2, 0, 7), (-.51, 0, 6)))

    def test_invalid_columns_not_used(self):
        for span in [(2, 1, True), (1, float('nan'), False), (1, 5, 1)]:
            with self.assertRaises(ValueError):
                patch({(0, 0): [span]})

    def test_route_prefers_detour_that_avoids_uncertain_cells(self):
        area = patch(flat())
        route = area.connect({(-3, 0, 0)}, {(3, 0, 0)}, max_nodes=250, avoid={(0, 0)})
        self.assertTrue(route)
        self.assertNotIn((0, 0, 0), route)
        self.assertEqual(route[-1], (3, 0, 0))

    def test_prefer_clear_start_even_when_longer(self):
        area = patch(flat())
        starts = {(1, 0, 0), (-3, 0, 0)}
        route = area.connect(starts, {(2, 0, 0)}, max_nodes=250, avoid={(1, 0)})
        self.assertEqual(route[0], (-3, 0, 0))
