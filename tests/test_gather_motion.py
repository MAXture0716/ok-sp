"""只对模拟输入和临时路线测试。"""
import sys
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from src.daily_flow.modules import gather_motion as motion, gather_route, material_walk as gather_walk
from tests.test_gather_walk import World


class MotionTests(TestCase):
    def route(self):
        w = World()
        c = motion.Capture(w,3,'图钉 · 桥前街西北 · 11142401',None)
        states = [(),('move_forward',),('move_forward','sprint','jump'),
                  ('move_forward','sprint'),(),()]
        with patch.object(motion,'read_buttons',side_effect=states):
            for i in range(6):
                c.feed((0,i*2,i*3),i)
        data = c.finish(dict(version=1,origin={},checks=[],points=[[0,i*2] for i in range(6)]))
        gather_route.validate(data)
        return data

    def test_motion_schema(self):
        d = self.route()
        self.assertTrue(d['complete'])
        self.assertEqual(d['version'],2)
        self.assertEqual(d['destination_id'],'11142401')
        self.assertIsNone(d['start_world_xyz'])
        self.assertIsNone(d['trajectory'][0]['z'])
        self.assertEqual(len(d['special_actions']),1)
        self.assertEqual([e['action'] for e in d['events'] if e['type']=='press'],
                         ['move_forward','sprint','jump'])
        self.assertTrue(any(e['action']=='camera_turn' for e in d['events']))

    def test_position_trigger_and_no_physical_key_from_file(self):
        d=self.route()
        for event in d['events']:
            event['physical_key']='f'
        a=motion.Actions(d)
        self.assertFalse(a.update(0,(0,4),0))
        self.assertFalse(a.update(2,(0,1),.1))
        self.assertEqual(a.update(2,(0,4),.2),('shift','space'))
        self.assertFalse(a.update(3,(0,4),12))
        self.assertFalse(a.queue)

    def test_reject_invalid_and_incomplete(self):
        d=self.route()
        d['complete']=False
        with self.assertRaises(ValueError):
            gather_route.validate(d)
        d['complete']=True
        next(e for e in d['events'] if e['action']=='jump')['route_index']=88
        with self.assertRaises(ValueError):
            gather_route.validate(d)

    def test_recording_drops_blackout(self):
        c=motion.Capture(World(),4,None,None)
        with patch.object(motion,'read_buttons',return_value=()):
            c.feed((0,0,0),0)
            c.samples.append((0,('jump',)))
            c.feed(None,0)
            c.feed((0,2,0),1)
            c.feed((0,4,0),2)
        d=c.finish(dict(version=1,origin={},checks=[],points=[[0,0],[0,2],[0,4]]))
        self.assertFalse(d['events'])
        self.assertEqual(d['confidence_summary']['blackout_count'],1)

    def test_replay_at_different_speeds(self):
        d=self.route()
        for speed in (3,7):
            w=World(speed=speed)
            presses=[]
            def action(direction,extras,guard,next_keys):
                step=(direction,extras)
                while step:
                    direction,extras=step
                    if 'space' in extras:
                        presses.append(w.point[1])
                    guard()
                    w.now+=.04
                    w.point=(0,w.point[1]+speed*.04)
                    step=next_keys(direction)
            w.run_route_action=action
            with patch.object(gather_walk,'PlayerInput') as person, patch.object(gather_walk,'monotonic',lambda:w.now):
                person.return_value.__enter__.return_value.acting.return_value=False
                gather_walk.walk(w,d['points'],w.sample,w.note,w,SimpleNamespace(assert_valid=Mock()),motion.Actions(d))
            self.assertLessEqual(abs(presses[0]-4),1.2)
            self.assertGreaterEqual(w.point[1],9.1)

    def test_terminal_jump_is_sent_without_walking_past_the_last_point(self):
        w = World()
        route = {'points': [(0, 0), (0, 2), (0, 4)],
                 'events': [dict(type='press', action='jump', route_index=2,
                                 position=(0, 4), duration_ms=360)]}
        sent = []
        def run_action(direction, extra, guard, next_keys):
            while True:
                guard()
                sent.append((direction, extra, w.point))
                w.now += .2
                if direction:
                    w.point = (0, w.point[1] + 2)
                step = next_keys(direction)
                if step is None:
                    return
                direction, extra = step
        w.run_route_action = run_action
        with patch.object(gather_walk, 'PlayerInput') as person, patch.object(gather_walk, 'monotonic', lambda:w.now):
            person.return_value.__enter__.return_value.acting.return_value = False
            gather_walk.walk(w, route['points'], w.sample, w.note, w, SimpleNamespace(assert_valid=Mock()),
                             motion.Actions(route))
        at_end = [(direction, extras) for direction, extras, xy in sent if xy == (0, 4)]
        self.assertIn(('', ('space',)), at_end)
        self.assertTrue(all(not direction for direction, extras in at_end))

    def test_repeated_endpoint_presses_are_not_collapsed(self):
        e = dict(type='press', action='jump', route_index=2, position=(0, 4), duration_ms=90)
        actions = motion.Actions(dict(events=[e, e], points=[(0, 0), (0, 2), (0, 4)]))
        self.assertEqual(actions.update(2, (0, 4), 0), ('space',))
        self.assertEqual(len(actions.queue), 1)
        self.assertEqual(actions.update(2, (0, 4), .1), ())
        self.assertEqual(actions.update(2, (0, 4), .11), ('space',))
        self.assertFalse(actions.queue)

    def test_untriggered_endpoint_action_wait_is_bounded_and_takes_no_input(self):
        w = World()
        points = [(0, 0), (0, .5)]
        event = dict(type='press', action='jump', route_index=1, position=(0, 1.5), duration_ms=70)
        actions = motion.Actions(dict(points=points, events=[event]))
        w.run_route_action = Mock()
        with (patch.object(gather_walk, 'PlayerInput') as person,
              patch.object(gather_walk, 'monotonic', lambda:w.now), patch.object(gather_walk, 'sleep', w.sleep)):
            person.return_value.__enter__.return_value.acting.return_value = False
            with self.assertRaisesRegex(RuntimeError, '\u672a\u89e6\u53d1'):
                gather_walk.walk(w, points, w.sample, w.note, w, SimpleNamespace(assert_valid=Mock()), actions)
        self.assertGreater(w.now, 0)
        self.assertLess(w.now, 1)
        self.assertEqual(len(actions.queue), 1)
        self.assertFalse(w.keys or actions.down)
        w.run_route_action.assert_not_called()

    @skipUnless(sys.platform == 'win32', 'requires the Windows route-action adapter')
    def test_walk_releases_then_rereads_for_two_jumps_at_the_same_endpoint(self):
        from src import estate_live
        points = [(0, 0), (0, 2), (0, 4)]
        jump = dict(type='press', action='jump', route_index=2, position=points[-1], duration_ms=70)
        for drop_frame in (False, True):
            with self.subTest(drop_frame=drop_frame):
                w, held, events, samples = World(), set(), [], []
                actions = motion.Actions(dict(points=points, events=[jump, jump]))
                dropped = False

                def change(key, pressed):
                    (held.add if pressed else held.remove)(key)
                    events.append((key, pressed, w.now, len(samples)))

                def advance(seconds):
                    w.now += max(seconds, .08)
                    if 'w' in held:
                        w.point = (0, w.point[1] + 2)

                def sample():
                    nonlocal dropped
                    samples.append((w.point, tuple(held)))
                    if drop_frame and 'space' in held and not dropped:
                        dropped = True
                        return None
                    return w.sample()

                keyboard = SimpleNamespace(press=lambda key:change(key, True),
                                           release=lambda key:change(key, False))
                w.is_background = False
                w._wait_keys_clear = Mock()
                w._key_controller = lambda key:(keyboard, key)
                w.run_route_action = estate_live.LiveInput.run_route_action.__get__(w)
                clock = SimpleNamespace(monotonic=lambda:w.now, sleep=advance)
                with (patch.object(gather_walk, 'PlayerInput') as person,
                      patch.object(gather_walk, 'monotonic', clock.monotonic),
                      patch.object(gather_walk, 'sleep', advance),
                      patch.object(estate_live, 'time', clock),
                      patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0)):
                    person.return_value.__enter__.return_value.acting.return_value = False
                    gather_walk.walk(w, points, sample, w.note, w, SimpleNamespace(assert_valid=Mock()), actions)
                jumps = [e for e in events if e[0] == 'space']
                self.assertEqual([e[1] for e in jumps], [True, False, True, False])
                self.assertGreater(jumps[2][2], jumps[1][2])  # released between presses
                self.assertGreater(jumps[2][3], jumps[1][3])  # fresh localization before the second press
                self.assertFalse(held or actions.queue or actions.down)
                self.assertEqual(w.point, points[-1])
                self.assertFalse(any('w' in keys for xy, keys in samples if xy == points[-1]
                                     and 'space' in keys))
                self.assertEqual(dropped, drop_frame)

    @skipUnless(sys.platform == 'win32', '需要 Windows 前台驱动')
    def test_release_on_stop_and_lost_pose(self):
        from src.estate_live import LiveInput
        self.enterContext(patch('src.estate_live.win32api.GetAsyncKeyState', return_value=0))
        for reason in ('F10','失焦','断帧'):
            held=set()
            keyboard=SimpleNamespace(press=held.add,release=held.remove)
            fake=SimpleNamespace(is_background=False,_wait_keys_clear=Mock(),
                                 _key_controller=lambda key:(keyboard,key))
            def step(current):
                if current=='w':
                    self.assertEqual(held,{'w','shift','space'})
                    return 'wd',('shift',)
                self.assertEqual(held,{'w','d','shift'})
                if reason!='断帧':
                    raise RuntimeError(reason)
            try:
                LiveInput.run_route_action(fake,'w',('shift','space'),lambda:None,step)
            except RuntimeError as e:
                self.assertEqual(str(e),reason)
            self.assertFalse(held)
            self.assertFalse(fake.acting)

    @skipUnless(sys.platform == 'win32', '需要 Windows 前台驱动')
    def test_action_refuses_held_movement_keys_before_press(self):
        from src import estate_live
        for vk in (32, 65, 68, 70, 83, 87):
            fake = SimpleNamespace(is_background=False, _wait_keys_clear=Mock(), _key_controller=Mock())
            with self.subTest(vk=vk), patch.object(estate_live.win32api, 'GetAsyncKeyState',
                                                  side_effect=lambda k: 0x8000 if k == vk else 0):
                with self.assertRaisesRegex(RuntimeError, '手动按键'):
                    estate_live.LiveInput.run_route_action(fake, 'w', ('space',), lambda:None, lambda _:None)
                fake._key_controller.assert_not_called()
                self.assertFalse(fake.acting)

    def test_replay_map_uses_next_action(self):
        data=self.route()
        data.update(atlas_heading=90,start_world_xyz=[70,50,None])
        grid=Mock()
        grid.map_to_world.return_value=(70,50)
        grid.world_to_map.return_value=(100,200)
        display=Mock()
        view=motion.ReplayMap(SimpleNamespace(grid=grid,unit=.390625),data,3,display)
        view.update((0,1,30),1,motion.Actions(data))
        pose,goal,plan=display.call_args.args
        self.assertAlmostEqual(pose[1],200)
        self.assertEqual(pose[2],120)
        self.assertGreater(goal[0]['u'],pose[0])
        self.assertEqual(goal[0]['keys'],'Shift')
        self.assertEqual(plan[0][-1],plan[1])
