"""经典模式化解/闪避音画预警单元测试。"""
from __future__ import annotations

import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from src.daily_flow import classic_alert, classic_combat, sound_alert
from src.daily_flow.modules import combat


def _make_tone(freq_hz: float, duration: float = 0.08, rate: int = 16000, phase: float = 0.0) -> np.ndarray:
    t = np.arange(int(rate * duration), dtype=np.float32) / rate
    env = np.hanning(t.size).astype(np.float32)
    return (0.6 * np.sin(2.0 * np.pi * freq_hz * t + phase) * env).astype(np.float32)


def _blank_frame(bgr=(25, 25, 30)) -> np.ndarray:
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[:, :] = bgr
    return frame


def _cross_beam_frame(bgr, base_bgr=(25, 25, 30)) -> np.ndarray:
    """合成带十字星芒光束的 1920x1080 测试帧（水平贯通光束 + 垂直光束）。"""
    frame = _blank_frame(base_bgr)
    frame[380:400, 120:1800] = bgr
    frame[100:720, 945:975] = bgr
    return frame


class SoundAlertTests(unittest.TestCase):
    def test_wav_load_and_fft_matching_distinguishes_parry_and_dodge(self):
        rate = 16000
        parry_sig = _make_tone(2600.0, 0.08, rate) + 0.3 * _make_tone(4200.0, 0.08, rate)
        dodge_sig = _make_tone(1650.0, 0.08, rate) + 0.3 * _make_tone(3100.0, 0.08, rate)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            sound_alert.save_wav_mono(folder / 'parry_ding.wav', parry_sig, rate)
            sound_alert.save_wav_mono(folder / 'dodge_warn.wav', dodge_sig, rate)

            matcher = sound_alert.SoundMatcher(sample_rate=rate, parry_threshold=0.25, dodge_threshold=0.25)
            self.assertEqual(matcher.load_directory(folder), 2)
            self.assertTrue(matcher.ready)

            self.assertIsNone(matcher.match(np.zeros(int(rate * 0.2), dtype=np.float32), now=1.0))

            bg = 0.25 * _make_tone(180.0, 0.20, rate)
            win_parry = bg.copy()
            win_parry[500:500 + parry_sig.size] += parry_sig
            hit_p = matcher.match(win_parry, now=2.0)
            self.assertIsNotNone(hit_p)
            self.assertEqual(hit_p.kind, 'parry')

            win_dodge = bg.copy()
            win_dodge[700:700 + dodge_sig.size] += dodge_sig
            hit_d = matcher.match(win_dodge, now=3.0)
            self.assertIsNotNone(hit_d)
            self.assertEqual(hit_d.kind, 'dodge')

    def test_listener_cooldown_and_poll_window(self):
        rate = 16000
        sig = _make_tone(2900.0, 0.07, rate)
        matcher = sound_alert.SoundMatcher(sample_rate=rate, parry_threshold=0.25)
        matcher.add_template('parry', 'test_parry', sig)
        listener = sound_alert.SoundAlertListener(matcher, window_seconds=0.15, cooldown=0.30)

        buf = np.zeros(int(rate * 0.16), dtype=np.float32)
        buf[200:200 + sig.size] = sig
        first = listener.feed(buf, now=10.0)
        self.assertIsNotNone(first)
        self.assertEqual(first.kind, 'parry')
        self.assertIsNone(listener.feed(buf, now=10.1))
        self.assertIsNotNone(listener.poll(now=10.12, max_age=0.18))
        self.assertIsNone(listener.poll(now=10.30, max_age=0.18))

    def test_only_local_templates_are_loaded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / 'configs' / 'sounds'
            assets = root / 'assets' / 'sounds'
            sound_alert.save_wav_mono(assets / 'dodge_test.wav', _make_tone(2900, rate=48000))
            self.assertFalse(sound_alert.SoundAlertListener(sound_dirs=sound_alert.default_sound_dirs(root)).ready)
            sound_alert.save_wav_mono(folder / 'parry_test.wav', _make_tone(3200, rate=48000))
            listener = sound_alert.SoundAlertListener(sound_dirs=sound_alert.default_sound_dirs(root))
            self.assertTrue(listener.ready)
            self.assertEqual(len(listener.matcher.templates['dodge']), 0)

    def test_future_hit_rejected_and_sound_only_consumed_once(self):
        listener = sound_alert.SoundAlertListener(sound_dirs=())
        listener._last_hit = sound_alert.SoundHit('parry', 1.0, 'test', 10)
        self.assertIsNone(listener.poll(9.99))
        detector = classic_alert.ClassicAlertDetector(strategy=classic_alert.STRATEGY_SOUND, sound=listener)
        self.assertTrue(detector.observe(None, 10.01).parry)
        self.assertFalse(detector.observe(None, 10.02).parry)

    def test_reset_discards_ring_and_inflight_match(self):
        matcher = sound_alert.SoundMatcher(sample_rate=16000)
        matcher.add_template('parry', 'test', _make_tone(3000))
        listener = sound_alert.SoundAlertListener(matcher)
        def match(window, now):
            listener.reset()
            return sound_alert.SoundHit('parry', 1.0, 'test', now)
        with patch.object(matcher, 'match', side_effect=match):
            self.assertIsNone(listener.feed(np.ones(3200), now=10.0))
        self.assertIsNone(listener.poll(10.0))
        self.assertEqual(listener.recent_audio().size, 0)


class VisualAndFusionAlertTests(unittest.TestCase):
    def test_visual_detects_cross_gold_and_red_beams_but_ignores_fullscreen_tint_and_slashes(self):
        det = classic_alert.VisualFlashDetector()
        base = _blank_frame()
        r0 = det.observe(base, now=1.0)
        self.assertFalse(r0.parry or r0.dodge)

        gold_frame = _cross_beam_frame((40, 215, 250))
        r1 = det.observe(gold_frame, now=1.1)
        self.assertTrue(r1.parry)
        self.assertFalse(r1.dodge)
        self.assertEqual(r1.source, 'visual_gold_beam')

        # 冷却内不重复触发
        self.assertFalse(det.observe(gold_frame, now=1.3).parry)

        red_frame = _cross_beam_frame((35, 40, 248))
        r2 = det.observe(red_frame, now=1.8)
        self.assertTrue(r2.dodge)
        self.assertFalse(r2.parry)
        self.assertEqual(r2.source, 'visual_red_beam')

        # 整屏泛红滤镜不应误报
        tint_frame = _blank_frame(bgr=(35, 40, 248))
        self.assertFalse(det.observe(tint_frame, now=2.5).dodge)

        # 普通局部刀光/火光团（无水平贯通锐利度）不应误报
        slash_frame = base.copy()
        slash_frame[340:500, 820:1060] = (40, 215, 250)
        r4 = det.observe(slash_frame, now=3.2)
        self.assertFalse(r4.parry or r4.dodge)

    def test_both_strategy_requires_sound_and_visual_agreement(self):
        rate = 16000
        sig = _make_tone(2700.0, 0.07, rate)
        matcher = sound_alert.SoundMatcher(sample_rate=rate, parry_threshold=0.25)
        matcher.add_template('parry', 'p1', sig)
        snd = sound_alert.SoundAlertListener(matcher, window_seconds=0.15)
        vis = classic_alert.VisualFlashDetector()
        fused = classic_alert.ClassicAlertDetector(strategy=classic_alert.STRATEGY_BOTH, visual=vis, sound=snd)

        base = _blank_frame()
        fused.observe(base, now=1.0)
        gold_frame = _cross_beam_frame((40, 215, 250))
        self.assertFalse(fused.observe(gold_frame, now=1.1).parry)

        buf = np.zeros(int(rate * 0.16), dtype=np.float32)
        buf[200:200 + sig.size] = sig
        snd.feed(buf, now=1.15)
        res = fused.observe(base, now=1.18)
        self.assertTrue(res.parry)
        self.assertTrue(res.source.startswith('both:'))


class ClassicPlayerTests(unittest.TestCase):
    def test_classic_player_delays_parry_and_holds_for_two_frame_confirmation(self):
        vis = classic_alert.VisualFlashDetector()
        det = classic_alert.ClassicAlertDetector(strategy=classic_alert.STRATEGY_VISUAL, visual=vis)
        player = classic_combat.ClassicPlayer(
            detector=det, force_classic=True, signal_hold=0.14, parry_delay=0.08,
        )
        task = SimpleNamespace(config={combat.OPTIONAL['parry']: True, combat.OPTIONAL['dodge']: True})
        self.assertFalse(player.options(task).get(combat.FINISH, False))

        base = _blank_frame()
        gold = _cross_beam_frame((40, 215, 250))

        def fake_step(self_obj, frame, t, hit, now=None):
            return {'page': 'combat', 'layout': 'classic', 'timed': True, 'parry': False, 'dodge': False}

        orig = combat.Player.step
        combat.Player.step = fake_step
        try:
            self.assertFalse(player.step(base, task, None, now=1.0)['parry'])
            # 1.05 看到金光，因为 parry_delay=0.08，此时尚未到触发窗
            self.assertFalse(player.step(gold, task, None, now=1.05)['parry'])
            # 1.14 进入保持窗（1.13..1.27），连续两帧为 True
            self.assertTrue(player.step(base, task, None, now=1.14)['parry'])
            self.assertTrue(player.step(base, task, None, now=1.20)['parry'])
            # 超出保持窗后恢复 False
            self.assertFalse(player.step(base, task, None, now=1.30)['parry'])
        finally:
            combat.Player.step = orig


    def test_slow_frames_confirm_through_real_decision_and_reset(self):
        task = SimpleNamespace(config={combat.OPTIONAL['parry']: True, combat.OPTIONAL['dodge']: True})
        frame = _blank_frame()
        base = {'page': 'combat', 'layout': 'classic', 'timed': True, 'parry': False, 'dodge': False}
        for kind in ('parry', 'dodge'):
            for reconnect in (False, True):
                detector = classic_alert.ClassicAlertDetector(strategy=classic_alert.STRATEGY_VISUAL)
                player = classic_combat.ClassicPlayer(detector=detector, force_classic=True, parry_delay=0)
                decision = combat.Decision()
                reading = classic_alert.AlertReading(**{kind: True})
                with patch.object(combat.Player, 'step', return_value=base), patch.object(
                    detector, 'observe', side_effect=[reading, classic_alert.AlertReading()]
                ):
                    first = player.step(frame, task, None, now=1.0)
                    self.assertIsNone(decision.next_action(first, task.config, 1.0))
                    if reconnect:
                        detector._last_visual = (kind, 1.)
                        detector.sound._last_hit = sound_alert.SoundHit(kind, 1., 'test', 1.)
                        player.reset_recognition()
                        self.assertIsNone(detector._last_visual)
                        self.assertIsNone(detector.sound._last_hit)
                        decision.interrupt(1.16)
                    second = player.step(frame.copy(), task, None, now=1.16)
                    self.assertEqual(decision.next_action(second, task.config, 1.16),
                                     None if reconnect else kind)

    def test_default_parry_delay_on_slow_frames(self):
        task = SimpleNamespace(config={combat.OPTIONAL['parry']: True})
        base = {'page': 'combat', 'layout': 'classic', 'timed': True, 'parry': False, 'dodge': False}
        detector = classic_alert.ClassicAlertDetector(strategy=classic_alert.STRATEGY_VISUAL)
        player = classic_combat.ClassicPlayer(detector=detector, force_classic=True)
        decision = combat.Decision()
        with patch.object(combat.Player, 'step', return_value=base), patch.object(
            detector, 'observe', side_effect=[classic_alert.AlertReading(parry=True), classic_alert.AlertReading(),
                                              classic_alert.AlertReading()]
        ):
            for stamp in (1., 1.16):
                self.assertIsNone(decision.next_action(player.step(None, task, None, now=stamp),
                                                       task.config, stamp))
            self.assertEqual(decision.next_action(player.step(None, task, None, now=1.32),
                                                  task.config, 1.32), 'parry')

    def test_duplicate_time_and_stale_gap_do_not_confirm(self):
        task = SimpleNamespace(config={combat.OPTIONAL['dodge']: True})
        base = {'page': 'combat', 'layout': 'classic', 'timed': True, 'parry': False, 'dodge': False}
        for next_stamp in (1.0, 1.7):
            detector = classic_alert.ClassicAlertDetector(strategy=classic_alert.STRATEGY_VISUAL)
            player = classic_combat.ClassicPlayer(detector=detector, force_classic=True)
            with patch.object(combat.Player, 'step', return_value=base), patch.object(
                detector, 'observe', side_effect=[classic_alert.AlertReading(dodge=True), classic_alert.AlertReading()]
            ):
                self.assertTrue(player.step(None, task, None, now=1.0)['dodge'])
                self.assertFalse(player.step(None, task, None, now=next_stamp)['dodge'])

    def test_player_uses_real_audio_clock_not_task_clock(self):
        detector = classic_alert.ClassicAlertDetector(strategy=classic_alert.STRATEGY_SOUND)
        player = classic_combat.ClassicPlayer(detector=detector, force_classic=True)
        task = SimpleNamespace(config={combat.OPTIONAL['parry']: True})
        detector.sound._last_hit = sound_alert.SoundHit('parry', 1., 'test', 10.)
        base = {'page': 'combat', 'layout': 'classic', 'timed': True, 'parry': False, 'dodge': False}
        with patch.object(combat.Player, 'step', return_value=base), patch.object(classic_combat, 'monotonic', return_value=11.):
            self.assertFalse(player.step(None, task, None, now=5.)['parry'])
            self.assertFalse(player.step(None, task, None, now=5.16)['parry'])

    def test_explicit_finish_switch_and_axis_exclusivity(self):
        task = SimpleNamespace(config={combat.FINISH: False})
        player = classic_combat.ClassicPlayer(force_classic=True)
        self.assertFalse(player.options(task)[combat.FINISH])
        task.config[combat.FINISH] = True
        self.assertTrue(player.options(task)[combat.FINISH])
        self.assertFalse(classic_combat.ClassicPlayer(axis_handles_finish=True).options(task)[combat.FINISH])


if __name__ == '__main__':
    unittest.main()
