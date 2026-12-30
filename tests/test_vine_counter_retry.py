"""两份故障图只保留弃牌和出牌数字区，拼回已有测试牌桌。"""
from pathlib import Path
from time import monotonic
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from src.daily_flow.modules import vine
from src.resolution import normalize_frame
from tests.test_vine_discard import hit_on, table


class CounterRetryTests(unittest.TestCase):
    def read(self, frame, attempt, hit=None):
        player = vine.Player()
        player.read_pass = attempt
        player.strategy.decide = lambda *args: ('play', (0,), '散证', 10)
        with patch.object(vine, '_text', return_value=''):
            state = player.step(frame, object(), hit or hit_on(frame))
        return state.get('discards'), state.get('plays')

    @staticmethod
    def reported_frames():
        for path in ('counts_1.png', 'counts_2.png'):
            raw = (Path(__file__).parent / 'fixtures' / 'vine' / path).read_bytes()
            crop = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
            frame = table(raised=(0,), discards=4)
            frame[657:726, 693:734] = crop[:, :41]
            frame[657:726, 1228:1275] = crop[:, 41:]
            yield path, frame

    def test_already_raised_on_start_and_every_retry(self):
        for path, frame in self.reported_frames():
            for width in (1920, 2560, 3840):
                sample = normalize_frame(cv2.resize(frame, (width, width*9//16)))
                for attempt in range(4):
                    with self.subTest(path=path, width=width, attempt=attempt):
                        self.assertEqual(self.read(sample, attempt), (4, 4))

    def test_installed_matcher_with_cold_and_previous_scales(self):
        try:
            from ok.feature.FeatureSet import FeatureSet
        except ImportError:
            self.skipTest('需要 OK 运行库')
        from src import resolution, template_scale
        assets = Path(__file__).resolve().parents[1] / 'assets'
        fs = FeatureSet(False, str(assets/'features.json'), 0, 0,
                        template_folder=str(assets/'templates'))
        self.enterContext(patch.object(resolution, '_LAST_SOURCE', [resolution.BASE]))
        self.enterContext(patch.object(template_scale, '_learned', {}))
        if not template_scale._installed:
            template_scale.install()
            self.addCleanup(template_scale.uninstall)
        for path, frame in self.reported_frames():
            for width in (1600, 1920, 2560, 3840):
                sample = normalize_frame(cv2.resize(frame, (width, width*9//16)))
                if width == 1600:
                    # 日志的数字切片已经由 900p 放大到 1080p，避免再次插值。
                    sample[657:726] = frame[657:726]
                native = hit_on(sample, fs)

                def match(name, *region, threshold, strict):
                    return native('vine_'+name, *region, threshold=threshold)

                for cached in (False, True):
                    history = template_scale._learned
                    history.clear()
                    if cached:
                        for name in ('a4', 'd4'):
                            history['sp_auto_vine_'+name, None, False, resolution.source_size()] = [1.03, monotonic()]
                    for attempt in range(4):
                        with self.subTest(path=path, width=width, cached=cached, attempt=attempt):
                            match.read_pass = attempt
                            match.read_relax = bool(attempt)
                            self.assertEqual((vine._discards_left(match), vine._plays_left(match, True)), (4, 4))
                    if width == 1600 and cached:
                        self.assertEqual(self.read(sample, 0, native), (4, 4))

    def test_only_a_clear_lead_at_the_same_position_breaks_a_tie(self):
        frame = table(raised=(0,), discards=4)
        real = hit_on(frame)

        def hit(name, *box, threshold):
            if name == 'vine_a1':
                return point if threshold <= other else None
            if name == 'vine_a4':
                return (1250, 692) if threshold <= best else None
            return real(name, *box, threshold=threshold)

        for best, other, point, expected in (
                (.90, .79, (1250, 692), (4, 4)),
                (.90, .79, (1251, 690), (4, 4)),
                (.90, .79, (1250, 689), (None, None)),
                (.81, .80, (1250, 692), (None, None)),
                (.90, .79, (1250, 660), (None, None)),
                (.77, .75, (1250, 692), (4, 4))):
            for attempt in range(int(best < .78), 4):
                with self.subTest(best=best, point=point, attempt=attempt):
                    self.assertEqual(self.read(frame, attempt, hit), expected)

    def test_clear_one_only_on_final_counter_retry(self):
        for other, expected in ((None, 1), ('p2', None)):
            with self.subTest(other=other):
                final_pass = False

                def hit(name, *box, threshold, strict=False, relax=False):
                    nonlocal final_pass
                    # p1_clear 本身不带 relax，按同档数字模板的调用区分最后一档。
                    if name != 'p1_clear':
                        final_pass = relax
                    if final_pass and name in ('p1_clear', other):
                        return (1250, 692)

                hit.read_pass = 3
                hit.read_relax = hit.counter_relax = True
                self.assertEqual(vine._plays_left(hit, active=False), expected)

    def test_all_button_templates(self):
        for raised in ((), (0,)):
            for digit in range(5):
                frame = table(raised=raised, discards=digit, plays=digit or 4)
                for attempt in range(4):
                    with self.subTest(raised=raised, digit=digit, attempt=attempt):
                        self.assertEqual(self.read(frame, attempt), (digit, digit or 4))
