"""走进下一间房、走到房间里的东西旁边。房间是合成的（见 hotel_walk_sim.py），时钟和输入是替身，不读截图、不连游戏。"""
from dataclasses import replace
from itertools import product
from math import cos, radians, sin
from types import SimpleNamespace as NS
from unittest.mock import patch
import unittest

from src.daily_flow.key_runtime import hold_keys
from src.daily_flow.modules import hotel_walk as hw
from src.daily_flow.modules.hotel_walk import ARRIVED, FIGHTS, PASSED, STOP, Door, Look, walk_through, walk_to
from tests import hotel_walk_sim as sim


class SimulatedWalkTest(unittest.TestCase):
    def walk(self, room, seconds, limit=25.):
        """走得到，每次输入都合规，也没有拖太久。"""
        result = sim.run(room, limit=limit)
        self.assertTrue(result.passed, f'{result.reason}，用了 {result.seconds} 秒')
        self.assertEqual(result.violations, 0)
        self.assertLess(result.seconds, seconds)
        return result

    # ---- 门 ----
    def test_door_straight_ahead_takes_one_run(self):
        result = self.walk(sim.hall('空房间直走'), 4)
        self.assertEqual([keys for keys, _ in result.calls if keys not in ('see', 'turn')], ['w'])

    def test_door_40_metres_away_is_not_taken_for_an_obstacle(self):
        """第 5 间：门标远得跑半秒也看不出靠近，那不是被挡住。"""
        for x, seed in product((0, 6, -8), range(3)):
            with self.subTest(x=x, seed=seed):
                room = sim.real(1, at=(x, 40), down=8, high=2.21, noise=1.2, seed=seed)
                self.assertFalse([text for _, text in self.walk(room, 13).notes if '挡' in text])

    def test_door_behind_is_found_and_reached(self):
        for yaw in (100, 170, -120):
            with self.subTest(yaw=yaw):
                self.walk(sim.real(1, at=(0, 19), yaw=yaw, down=5), 12)

    def test_every_measured_room_is_left_through_a_fight_door_when_there_is_one(self):
        for room in sim.cases():
            for room in (room, sim.mirror(room)):
                with self.subTest(room.name):
                    door = self.walk(room, 15).through.kind
                    self.assertTrue(door in FIGHTS or not any(e.kind in FIGHTS for e in room.exits), door)

    def test_nearer_door_of_the_wrong_kind_is_not_taken(self):
        side = sim.exit_far(0, 10, '事件门'), sim.Exit('战斗门', -7, 5, 90)            # 战斗门在侧墙上，转过去才看得到
        both = sim.exit_far(1, 6, '补给门'), sim.exit_far(-4, 6, '首领门')              # 两扇都看得到
        for doors, at in ((side, (0, 0)), (both, (1, -3))):
            room = sim.Room(doors[1].kind, doors, sim.closed(-7, -8, 7, doors[0].z, doors), at=at)
            for room in (room, sim.mirror(room)):
                with self.subTest(room.name):
                    self.assertIn(self.walk(room, 15).through.kind, FIGHTS)
        self.assertEqual(self.walk(sim.hall('只有事件门', door=sim.exit_far(0, 10, '事件门')), 10).through.kind, '事件门')

    def test_doors_are_reached_under_bad_conditions(self):
        for name, more in (('游戏放大了一次转动', dict(burst=1)), ('取帧慢', dict(full=1.5, quick=.15)), ('视角一下转到位', dict(smooth=0.)),
                           ('画面一直在动', dict(busy=True)), ('常常漏认', dict(miss=.2))):
            for room in sim.cases()[::3]:
                if more.get('busy') and '门扇' in room.name:     # 看不出画面停没停，就不知道被门扇挡住了
                    continue
                with self.subTest(name, room=room.name):
                    self.walk(replace(room, **more), 30)

    def test_detour_is_searched_nearby_only(self):
        """按着键跑的时候也要算绕路，搜得太远就有几秒没人看路。"""
        wall = [(x*1.5, 5., (0., 1.)) for x in range(-6, 7)]
        with patch.object(hw, 'heappop', wraps=hw.heappop) as steps:
            self.assertNotEqual(hw.detour((0., 4.), (0., 10.), wall), (0., 10.))
        self.assertLess(steps.call_count, 4000)

    def test_hopeless_rooms_end_with_a_reason_and_no_key_down(self):
        fence = sim.Block(-7, 5, 7, 5, .3)
        for room, reason in ((replace(sim.hall('没有门'), exits=()), '换了几个地方环视，都没看到门标，已停下'),
                             (sim.hall('矮栏杆从墙到墙', fence), '绕了 16 次仍被挡住|走向门超过 60 秒，已停下')):
            with self.subTest(room.name):
                world = sim.World(room)
                end = walk_through(world, world.see, lambda: None, wait=world.advance)
                self.assertRegex(end.reason, reason)
                self.assertEqual((end.action, world.keys, world.violations), (STOP, (), 0))

    def test_passed_means_she_is_through_not_only_the_new_number(self):
        """碰到门口的光房号就变。斜着走来被门框或门扇挡住时，人还在门外。"""
        for angle, (touch, seed) in product((-50, -35, 40, 55), ((1.3, 1), (1.2, 2), (.7, 3))):
            room = sim.hall(f'偏 {angle} 度走向门', sim.table(1.55, 9.3, .4), width=12., touch=touch, seed=seed,
                            at=(9*sin(radians(angle)), 10-9*cos(radians(angle))), yaw=-angle)
            with self.subTest(room.name, touch=touch):
                self.walk(room, 14)

    def test_starting_device_behind_the_door(self):
        """它的标记和门标一样。正常穿过门以后去，或人还在门外、右边门框旁边时去。"""
        for seed in range(4):
            room = sim.beyond(sim.hall('开战点', seed=seed), 3+.3*seed, .3*(seed-1), .4*(seed % 2))
            with self.subTest('穿过门以后', seed=seed):
                world = sim.World(room)
                self.assertEqual(walk_through(world, world.see, lambda: None, wait=world.advance).action, PASSED)
                world.thing = room.device
                before = world.t
                sim.press(world, sim.START)
                self.assertTrue(world.pressed_f)
                self.assertLess(world.t-before, 14)
            with self.subTest('还在门外', seed=seed):
                world = sim.World(replace(room, at=(1.+.1*seed, 9.1), yaw=20*seed, thing=room.device))
                sim.press(world, sim.START)
                self.assertTrue(world.pressed_f)

    # ---- 东西 ----
    def test_things_are_reached_and_f_lands_in_time(self):
        for kind in ('住宿激励', '退房离店', '补给商店', '恢复生命值'):
            for x, z, yaw, down in ((0, 6, 0, 0), (3, 5, 0, 5), (-4, 7, 170, 5), (.5, 4, -60, 8)):
                for room in (sim.with_thing(kind, x, z, yaw=yaw, down=down), sim.mirror(sim.with_thing(kind, x, z, yaw=yaw, down=down))):
                    with self.subTest(room.name, yaw=room.yaw):
                        self.walk(room, 12)

    def test_thing_right_next_to_her_at_the_start(self):
        """刚才那下 F 没按上，或一开始就站在旁边：前后左右都行，也可能站在它里面。时限和旅馆流程给的一样。"""
        around = (0, 0), (0, .6), (.6, 0), (-.6, 0), (0, -.6), (0, 1.2), (-1.2, 0), (0, -1.2)
        for kind, limit, longest, spots in (('住宿激励', 25., 14, around), ('补给商店', 12., 14, around), ('退房离店', 25., 18, around[1:]),
                                            ('恢复生命值', 12., 5.5, ((0, 1.4), (1.4, 0), (-1.4, 0), (0, -1.4)))):
            for (x, z), seed in product(spots, range(4)):
                with self.subTest(kind, x=x, z=z, seed=seed):
                    self.walk(sim.with_thing(kind, x, z, seed=seed), longest, limit)

    def test_supply_room_from_table_to_merchant_to_door(self):
        for seed in range(6):
            room = replace(sim.real(4, yaw=(0, 27, -20)[seed % 3]), seed=seed)
            table, merchant = sim.Thing('恢复生命值', -.1, 3.3, .33, 2.3), sim.Thing('补给商店', -1.3, 3.55, .8, 1.45)
            for thing in (table, merchant, None):
                with self.subTest(seed=seed, to=thing and thing.kind):
                    hw.DoorWalker.rate = hw.RATE
                    world = sim.World(replace(room, thing=thing))
                    if thing:
                        sim.press(world, thing.kind, seconds=12.)
                        self.assertTrue(world.pressed_f)
                    else:
                        self.assertEqual(walk_through(world, world.see, lambda: None, wait=world.advance).action, PASSED)
                    self.assertEqual(world.violations, 0)
                    room = replace(room, at=(world.x, world.z), yaw=world.yaw)


class Keyboard:
    def __init__(self):
        self.down, self.presses = set(), 0

    def press(self, code):
        self.down.add(code)
        self.presses += 1

    def release(self, code):
        self.down.discard(code)


class InputTest(unittest.TestCase):
    """配上程序真实的持键函数，只替换最底层的键盘、鼠标和取帧。"""

    def setUp(self):
        hw.DoorWalker.rate = hw.RATE
        self.keyboard, self.turned, self.waits, self.held = Keyboard(), [], [], []
        self.native = NS(view_turn=lambda units, guard: self.turned.append(units),
                         run=lambda keys, seconds, guard, release: hold_keys(lambda key: (self.keyboard, key), keys, .5, guard, release))

    def feed(self, looks):
        """依次给出这些画面，记下取每一张时有没有按着键。"""
        looks = iter(looks)

        def see(door):
            self.held.append(bool(self.keyboard.down))
            look = next(looks)
            if isinstance(look, Exception):
                raise look
            return look
        return see

    def ahead(self, kind, every=.1, **last):
        """标记一直在正前方很远的地方；last 是第 3 张画面多出来的内容。"""
        n = 0
        while True:
            n += 1
            yield Look(n*every, n, doors=(Door(kind, 900, 440, 16),), full=not self.keyboard.down, **(last if n == 3 else {}))

    def to_thing(self, looks, guard=lambda: None, **more):
        return walk_to(self.native, self.feed(looks), guard, '补给商店', wait=self.waits.append, **more)

    def test_prompt_in_the_first_picture_needs_no_input_and_no_wait(self):
        end = self.to_thing([Look(1., 1, full=True, prompt=True)])
        self.assertEqual((end.action, self.held, self.keyboard.presses, self.turned, self.waits), (ARRIVED, [False], 0, [], []))

    def test_prompt_while_running_returns_at_once_with_the_key_up(self):
        end = self.to_thing(self.ahead('补给商店', prompt=True))
        self.assertEqual((end.action, self.held, self.waits), (ARRIVED, [False, True, True], []))      # 之后没有再取画面，也没有等
        self.assertEqual((self.keyboard.presses, self.keyboard.down), (1, set()))

    def test_time_limit_is_named_in_the_reason_and_the_key_is_up(self):
        for more, reason in (({}, '走了 25 秒还没有出现 F 提示，已停下'), (dict(seconds=12.), '走了 12 秒还没有出现 F 提示，已停下')):
            with self.subTest(reason):
                end = self.to_thing(self.ahead('补给商店', .5), **more)
                self.assertEqual((end.action, end.reason, self.held[-1], self.keyboard.down), (STOP, reason, True, set()))

    def test_leaving_the_room_passes_a_door_but_not_a_thing(self):
        end = walk_through(self.native, self.feed(self.ahead('战斗门', here=False)), lambda: None, wait=self.waits.append)
        self.assertEqual((end.action, self.keyboard.down), (PASSED, set()))
        end = self.to_thing(self.ahead('补给商店', here=False))
        self.assertEqual((end.action, end.reason, self.keyboard.down), (STOP, '画面换了，没有走到要去的东西旁边，已停下', set()))

    def test_frozen_picture_stops_with_the_key_up(self):
        looks = self.ahead('战斗门')
        same = [next(looks)]*9
        end = walk_through(self.native, self.feed(same), lambda: None, wait=self.waits.append)
        self.assertEqual((end.action, end.reason, self.keyboard.down), (STOP, '画面一直没有更新，已松键停下', set()))

    def test_key_is_up_when_the_picture_or_the_guard_fails(self):
        looks = self.ahead('补给商店')
        with self.assertRaisesRegex(RuntimeError, '未取得画面'):
            self.to_thing([next(looks), next(looks), RuntimeError('未取得画面')])
        self.assertEqual((self.held, self.keyboard.down), ([False, True, True], set()))

        def guard():
            if self.keyboard.down:
                raise RuntimeError('按下 F10')
        with self.assertRaisesRegex(RuntimeError, 'F10'):
            self.to_thing(self.ahead('补给商店'), guard)
        self.assertEqual((self.keyboard.presses, self.keyboard.down), (2, set()))


if __name__ == '__main__':
    unittest.main()
