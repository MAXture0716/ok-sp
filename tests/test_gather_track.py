import json
from math import hypot
import unittest

import cv2
import numpy as np

from src.daily_flow.modules.gather_track import Tracker, CENTER, MAP_METRES
from tests.test_street_ground import screen


def shot(x=0., y=0., angle=0.):
    return screen(x, y, angle, (1920, 1080))


class GatherTrackTests(unittest.TestCase):
    def test_rotated_spawn_and_motion(self):
        recorder = Tracker()
        self.assertEqual(recorder.sample(shot()), (0., 0., 0.))
        recorder.sample(shot(0, 1))
        anchor = json.loads(json.dumps(recorder.anchor()))
        for angle in (0, 47, -93, 179):
            replay = Tracker(anchor)
            x, y, h = replay.sample(shot(1, -1, angle))
            self.assertLess(hypot(x-1, y+1), .4)
            self.assertLess(abs((h-angle+180) % 360-180), 2)
            x, y, h = replay.sample(shot(1, 0, angle))
            self.assertLess(hypot(x-1, y), .4)

    def test_wrong_start_loss_recovery(self):
        record = Tracker()
        blank = np.zeros_like(shot())
        self.assertIsNone(record.sample(blank))
        record.sample(shot())
        replay = Tracker(record.anchor())
        for frame in (shot(30, 20), shot(4, 0), None, blank):
            self.assertIsNone(replay.sample(frame))
        self.assertIsNotNone(replay.sample(shot()))
        self.assertIsNone(replay.sample(blank))
        self.assertIsNone(replay.sample(shot(40, -20)))
        self.assertIsNotNone(replay.sample(shot(0, .5)))

    def test_resolution_and_bgra(self):
        record = Tracker()
        record.sample(screen(0, 0, 30))
        replay = Tracker(record.anchor())
        x, y, h = replay.sample(cv2.cvtColor(shot(0, 0, -50), cv2.COLOR_BGR2BGRA))
        self.assertLess(hypot(x, y), .5)
        self.assertAlmostEqual(h, -80, delta=2)

    def test_long_route_coordinate_continuity(self):
        tracker = Tracker()
        tracker.sample(shot())
        g = tracker._ground
        dx = CENTER//2 + 10
        shift = np.float32([[1, 0, dx], [0, 1, -dx]])
        for a in (g.ground, g.known):
            a[:] = cv2.warpAffine(a, shift, a.shape[::-1])
        g.last = CENTER+dx, CENTER-dx, 0
        for _ in range(2):
            x, y, _ = tracker.sample(shot())
            self.assertLess(hypot(x-dx*MAP_METRES, y-dx*MAP_METRES), .2)

    def test_corrupt_anchor(self):
        for bad in ({}, [], {'format': 'local-ground-1', 'data': 'bad'}):
            with self.assertRaises(ValueError):
                Tracker(bad)

    def test_checkpoint_uses_recorded_axes_and_rejects_stale_frame(self):
        recorder = Tracker()
        recorder.sample(shot())
        pose = recorder.sample(shot(1, 0, 90))
        marker = recorder.snapshot()
        replay = Tracker(recorder.anchor())
        replay.sample(shot(1, 1, 20))
        x, y, h = replay.correct(marker, pose)
        self.assertLess(hypot(x-1, y-1), .35)
        self.assertAlmostEqual(h, 20, delta=2)
        other = Tracker()
        other.sample(shot(-30, 30))
        self.assertIsNone(replay.correct(other.anchor(), pose))
        x, y, h = replay.sample(shot(2, 1, 60))
        self.assertLess(hypot(x-2, y-1), .35)
        self.assertAlmostEqual(h, 60, delta=2)
        self.assertIsNone(replay.sample(None))
        self.assertIsNone(replay.correct(marker, pose))
        with self.assertRaises(ValueError):
            replay.snapshot()

    def test_symmetric_spawn_rejected_before_recording(self):
        frame = np.full_like(shot(), 90)
        cv2.rectangle(frame, (130, 124), (250, 158), (40, 40, 40), -1)
        recorder = Tracker()
        self.assertIsNone(recorder.sample(frame))
        self.assertIsNotNone(recorder.sample(shot()))
