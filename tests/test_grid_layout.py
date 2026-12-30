"""电网布局用合成的旋转坐标和事件，不读玩家资料。"""

import unittest

from src.daily_flow.modules.exploration.grid_layout import locate


def _point(x, y, z):
    return {"X": x, "Y": y, "Z": z}


def _rotation(yaw):
    return {"Yaw": yaw, "Pitch": 0, "Roll": 0}


def _object(number, kind, point):
    return {
        "PuzzleObjectID": number,
        "ObjectRelativeLocation": point,
        "Actions": [{"LogicKey": "LogicEvent_" + kind}],
    }


def _region(yaw):
    return {
        "IdentityName": "Range",
        "CheckInsideOrOutside": True,
        "Center": _point(1, 1, 2),
        "BoxExtent": _point(1, 3, 2),
        "Rotation": _rotation(yaw),
    }


class LayoutTest(unittest.TestCase):
    def setUp(self):
        self.record = {
            "CollectUnlockType": 2,
            "UnlockParam": ["3807"],
            "PosX": 99,
            "PosY": 203,
        }
        self.core = _object(8, "BatteryPlaceInPedestalLegal", _point(12, 4, 8))
        self.core.update(
            FinishStateConfigValid=True,
            ObjectFinishRelativeLocation=_point(3, 1, 2),
            Conditions=[_region(90), _region(-90)],
        )
        self.objects = [
            _object(6, "ChestFrameActive", _point(3, 1, 0)),
            self.core,
            _object(7, "LightOn", _point(3, 2, 3)),
            _object(2, "BatteryPedestalEnterCheckLegal", _point(3, 1, 0)),
        ]
        self.container = {
            "InstanceID": 38,
            "PuzzleObjects": self.objects,
            "Location": _point(100, 200, 50),
            "Rotation": _rotation(90),
        }

    def locate(self):
        return locate(self.record, self.container, frame_tolerance=1)

    def test_rotated_container_and_rotated_ranges(self):
        result = self.locate()
        self.assertEqual(result.core, (96.0, 212.0, 58.0))
        self.assertEqual(result.seated, (99.0, 203.0, 52.0))
        self.assertEqual(result.pedestal, (99.0, 203.0, 50.0))
        self.assertEqual(result.light, (98.0, 203.0, 53.0))
        self.core["Conditions"][0]["Rotation"] = _rotation(0)
        self.assertIsNone(self.locate())

    def test_check_both_directions_and_strict_interior(self):
        box = self.core["Conditions"][1]
        box["CheckInsideOrOutside"] = False
        self.assertIsNone(self.locate())
        box.update(CheckInsideOrOutside=True, BoxExtent=_point(1, 2, 2))
        self.assertIsNone(self.locate())

    def test_link_must_match_both_objects_and_independent_position(self):
        for key in ["3806", "3907", "03807", "３８０７", "3807 ", 3807]:
            with self.subTest(key=key):
                self.record["UnlockParam"] = [key]
                self.assertIsNone(self.locate())
        self.record.update(UnlockParam=["3807"], PosY=204)
        self.assertIsNone(self.locate())

    def test_duplicate_or_ambiguous_roles(self):
        self.objects[2]["PuzzleObjectID"] = 8
        self.assertIsNone(self.locate())
        self.objects[2]["PuzzleObjectID"] = 7
        self.objects[2]["Actions"].extend(self.core["Actions"])
        self.assertIsNone(self.locate())

    def test_missing_transform_and_invalid_coordinates(self):
        self.container.pop("Rotation")
        self.assertIsNone(self.locate())
        for value in [
            {"Yaw": 0},
            {"Yaw": 90, "Pitch": 1, "Roll": 0},
            _rotation(float("nan")),
            _rotation(True),
        ]:
            self.container["Rotation"] = value
            self.assertIsNone(self.locate())
        self.container["Rotation"] = _rotation(90)
        self.core["ObjectRelativeLocation"]["Z"] = float("inf")
        self.assertIsNone(self.locate())
