"""采集路线 clean() 的等价性与复杂度回归；不需要游戏窗口。"""
import unittest
from math import dist

from src.daily_flow.modules.gather_routes import clean


def reference(points):
    """原实现：逐点回扫，作为行为基准。"""
    kept, start = [], 0
    for point in points:
        for i in range(start, len(kept)-1):
            if dist(kept[i]['位置'], point['位置']) <= 1:
                del kept[i+1:]
                break
        if point.get('拾取') or '空格' in point:
            start = len(kept)
        kept.append(point)
    return kept


class CleanTests(unittest.TestCase):
    def test_matches_reference_on_walks_loops_and_split_segments(self):
        cases = [
            [],
            [{'位置': [0, 0]}],
            [{'位置': [i * 1.2, 0]} for i in range(40)],
            # 绕一圈回到一米内：中间那一圈被剪掉，两端保留
            [{'位置': [i * 0.5, 0]} for i in range(20)]
            + [{'位置': [10.0, i * 0.5]} for i in range(1, 20)]
            + [{'位置': [10.0 - i * 0.5, 10.0]} for i in range(1, 20)]
            + [{'位置': [0, i * 0.5]} for i in range(19, -1, -1)],
            # 拾取/空格把前后两段隔开，不能跨段剪枝
            [{'位置': [0, 0]}, {'位置': [0, 1]}, {'位置': [2, 0]},
             {'位置': [3, 0], '拾取': [['x', 1]]}, {'位置': [4, 0]},
             {'位置': [5, 0], '空格': {'位置': [0, 0]}}, {'位置': [6, 0]},
             {'位置': [1.0, 0]}],
            # 恰好 1 米算“走回”，1.0001 米不算；跨 1 米网格边界
            [{'位置': [0.99, 0.99]}, {'位置': [1.99, 0.99]},
             {'位置': [1.0, 0.0]}, {'位置': [2.0001, 0.0]},
             {'位置': [0.0, 0.0]}],
            # 长直道（最坏情况：没有可剪的段），只保留末尾再回到起点
            [{'位置': [i * 1.2, 0]} for i in range(1200)]
            + [{'位置': [0, 0]}],
        ]
        for points in cases:
            with self.subTest(n=len(points)):
                self.assertEqual(clean([dict(p) for p in points]), reference([dict(p) for p in points]))

    def test_long_route_does_not_quadratically_rescan(self):
        """长直道保存时不能退化成 N² 次距离比较（旧实现约 50 万次）。"""
        from src.daily_flow.modules import gather_routes as routes
        calls = [0]
        real_dist = routes.dist

        def counted(a, b):
            calls[0] += 1
            return real_dist(a, b)

        routes.dist = counted
        try:
            points = [{'位置': [i * 1.2, 0]} for i in range(1200)]
            kept = routes.clean(points)
        finally:
            routes.dist = real_dist
        self.assertEqual(len(kept), 1200)
        self.assertLess(calls[0], 20000)  # 旧实现 1200 点约 718,000 次

    def test_float_grid_boundary_still_counts_as_within_one_meter(self):
        """相距正好 1 米但跨在 floor 网格两侧的点（-1e-17 与 1.0 差 2 格，以及维护者给的
        -1.0000000000000003e-9 与 0.999999999）也要能剪。"""
        points = [{'位置': [-1e-17, 0.0]}]
        points += [{'位置': [i * 10.0, 0.0]} for i in range(1, 70)]
        points.append({'位置': [1.0, 0.0]})
        kept = clean([dict(p) for p in points])
        self.assertEqual(kept, reference([dict(p) for p in points]))
        self.assertEqual(len(kept), 2)
        points = [{'位置': [-1.0000000000000003e-9, 0.0]}]
        points += [{'位置': [i * 10.0, 0.0]} for i in range(1, 70)]
        points.append({'位置': [0.999999999, 0.0]})
        kept = clean([dict(p) for p in points])
        self.assertEqual(kept, reference([dict(p) for p in points]))
        self.assertEqual(len(kept), 2)

    def test_pickup_split_starts_a_fresh_index(self):
        """拾取分段后，旧段的索引不能继续参与新段的扫描。"""
        from src.daily_flow.modules import gather_routes as routes
        real_dist = routes.dist

        def run(points):
            calls = [0]

            def counted(a, b):
                calls[0] += 1
                return real_dist(a, b)

            routes.dist = counted
            try:
                return routes.clean(points), calls[0]
            finally:
                routes.dist = real_dist

        points = [{'位置': [i * 10.0, 0.0]} for i in range(70)]
        points.append({'位置': [80.0, 80.0], '拾取': [['x', 1]]})
        points += [{'位置': [80.0 + i * 10.0, 80.0]} for i in range(1, 70)]
        kept, calls = run(points)
        self.assertEqual(kept, reference([dict(p) for p in points]))
        self.assertLess(calls, 5000)
        # 反过来：分段后不再扫描旧段的保留点（旧段 70 点都在 0..690 的 x 轴上）
        self.assertEqual(len([p for p in kept if p['位置'][1] == 0.0]), 70)


if __name__ == '__main__':
    unittest.main()
