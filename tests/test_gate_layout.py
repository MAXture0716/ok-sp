"""合成容器和门框，覆盖旋转、事件歧义和匹配冲突。"""
from copy import deepcopy
from dataclasses import replace
from unittest import TestCase

from src.daily_flow.modules.exploration.gate_layout import Frame, barrier_columns, match
from tests.test_grid_layout import _object, _point, _region, _rotation
from tools.grid_layout import _gates


def _state(number, state):
    return dict(IdentityName='State', TargetState=state, ConditionID=number)


def _rule(conditions, actions):
    return dict(Once=False, ConditionIDs=conditions, ActionIDs=actions)


class GateTest(TestCase):
    def setUp(self):
        core = _object(2, 'BatteryPlaceInPedestalLegal', _point(9, 3, 8))
        core.update(FinishStateConfigValid=True, ObjectFinishRelativeLocation=_point(3, 1, 2),
                    Conditions=[_region(90), _region(-90), _state(7, 7)])
        core['Conditions'][0]['ConditionID'] = 11
        core['Conditions'][1]['ConditionID'] = 12
        base = _object(1, 'BatteryPedestalEnterCheckLegal', _point(3, 1, 0))
        base['Actions'].append(dict(ActionID=8, LogicKey='LogicEvent_PedestalBePlacedLegal'))
        base['Conditions'] = [_state(6, 3)]
        door = _object(3, 'GateStartMove', _point(60, 30, 0))
        door.update(ObjectRelativeRotation=_rotation(45), Conditions=[_state(5, 2)])
        light = _object(4, 'LightOn', _point(25, 9, 2))
        light['Conditions'] = [_state(4, 1)]
        for i, obj in enumerate([core, base, door, light], 1):
            obj['Actions'][0]['ActionID'] = i
        self.container = dict(InstanceID=8, Location=_point(200, 80, 50), Rotation=_rotation(90),
                              PuzzleObjects=[door, light, core, base],
                              Rules=[_rule([7, 6], [8, 1, 4]), _rule([4], [3])])
        self.frame = Frame((170, 140, 53), -45)

    def test_matches_beam_axis_and_transform(self):
        door = match(self.container, [self.frame])
        self.assertEqual(door.gate, (170., 140., 50.))
        self.assertEqual(door.yaw, 135.)
        self.assertEqual(door.core, (197., 89., 58.))
        self.assertEqual(door.pedestal, (199., 83., 50.))
        self.assertEqual(door.seated, (199., 83., 52.))

    def test_frame_geometry_and_uniqueness(self):
        for frames in ([], [self.frame]*2, [Frame((170, 140, 67), 135)], [Frame(self.frame.center, 133)]):
            self.assertIsNone(match(self.container, frames))
        self.container.pop('Rotation')
        self.assertIsNone(match(self.container, [self.frame]))

    def test_wrong_rule_or_duplicated_sources(self):
        for rule in (_rule([5], [3]), _rule([4], [4]), _rule([4], [3.0])):
            data = deepcopy(self.container)
            data['Rules'][1] = rule
            self.assertIsNone(match(data, [self.frame]))
        self.container['Rules'].append(_rule([4], [3]))
        self.assertIsNone(match(self.container, [self.frame]))

    def test_other_gate_not_powered_by_this_light(self):
        door, light, core, base = self.container['PuzzleObjects']
        light['Conditions'][0]['TargetState'] = 2
        self.assertIsNone(match(self.container, [self.frame]))
        light['Conditions'][0]['TargetState'] = 1
        core['Conditions'][0]['CheckInsideOrOutside'] = False
        self.assertIsNone(match(self.container, [self.frame]))

    def test_reject_duplicate_containers_and_shared_door(self):
        copy = dict(self.container, InstanceID=9)
        rows = [self.container]
        self.assertEqual(list(_gates({8: rows}, [self.frame])), [8])
        self.assertEqual(_gates({8: rows*2}, [self.frame]), {})
        self.assertEqual(_gates({8: rows, 9: [copy]}, [self.frame]), {})

    def test_barrier_blocks_only_its_level_without_creating_a_floor(self):
        from src.daily_flow.modules.exploration.terrain_walk import Body, Patch
        gate = match(self.container, [self.frame])
        flat = {(i,j): [(49,50,True), (79,80,True)] for i in range(-5,6) for j in range(-5,6)}
        body = Body(radius=1, height=8, step=1)
        def path(cols, z):
            return Patch(cols, cell=1, body=body).route((-3,-3,z), {(3,3,z)}, max_nodes=500)
        self.assertTrue(path(flat,50))
        overlay = barrier_columns(gate, origin=(170,140), cell=1, half_width=10, thickness=.2, height=12)
        combined = {key: spans + overlay.get(key, []) for key,spans in flat.items()}
        self.assertFalse(path(combined,50))
        self.assertTrue(path(combined,80))
        self.assertTrue(path(flat,50))
        self.assertFalse(overlay[0,0][0][2])
        self.assertNotIn((3,3), overlay)

    def test_thin_door_between_cells_and_invalid_size(self):
        gate = match(self.container, [self.frame])
        for width in (-1, 0, 200, True, float('inf')):
            with self.assertRaises(ValueError):
                barrier_columns(gate, origin=(0,0), cell=1, half_width=width, thickness=.1, height=1)
        gate = replace(gate, yaw=0.)
        cols = barrier_columns(gate, origin=(170,139.5), cell=1, half_width=1, thickness=.1, height=1)
        self.assertEqual(set(cols), {(i,j) for i in (-1,0,1) for j in (0,1)})
