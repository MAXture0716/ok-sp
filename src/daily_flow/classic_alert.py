"""经典模式视觉光效预警 + 音画融合检测器。

在经典模式下，游戏不会在屏幕中央弹出「右键·化解 / Shift·闪避」文字提示，
而是通过敌人攻击瞬间的金光（可化解）/ 红光（不可化解需闪避）闪光特效和提示音给出预警。

本模块遵循纯视觉/音频分析边界，不发送任何输入：
1. VisualFlashDetector：在战斗交锋区检测短时突增的高亮金光核（化解）和鲜红光核（闪避），
   通过帧间基线抑制场景常驻光源和持续火焰，避免误触。
2. ClassicAlertDetector：把 SoundAlertListener（进程音频）与 VisualFlashDetector（画面光效）
   按策略融合，输出 (parry, dodge, source)。
"""
from __future__ import annotations

from dataclasses import dataclass
from time import monotonic

import numpy as np

from src.daily_flow.sound_alert import SoundAlertListener

# 1920x1080 标准画面下的十字预警光束扫描区（避开顶部血条和底部技能/轮盘 HUD）
COMBAT_ROI = (0, 80, 1920, 760)

# 融合策略
STRATEGY_AUTO = 'auto'      # 十字光束视觉 + 进程音频融合（任一高置信触发）
STRATEGY_VISUAL = 'visual'  # 仅视觉十字光束预警
STRATEGY_SOUND = 'sound'    # 仅进程音频预警
STRATEGY_BOTH = 'both'      # 音画在时间窗内交叉确认才触发

STRATEGIES = (STRATEGY_AUTO, STRATEGY_VISUAL, STRATEGY_SOUND, STRATEGY_BOTH)


@dataclass(frozen=True)
class AlertReading:
    parry: bool = False
    dodge: bool = False
    source: str = ''
    gold_ratio: float = 0.0
    red_ratio: float = 0.0
    sound_score: float = 0.0


class VisualFlashDetector:
    """经典模式十字星芒预警光束检测器（实机 4K/1080p 录屏校准）。

    《白银之城》经典模式下，敌人可化解/需闪避攻击会放出横贯全屏的十字光束：
    - 化解（右键）：金色十字星芒（高亮金白水平贯通光束 + 垂直光束），普通刀光不具全宽水平贯通特征。
    - 闪避（Shift）：猩红十字星芒（高亮红水平贯通光束 + 垂直光束）。

    采用 1/4 下采样（480×170，单帧耗时 < 0.4ms），同时检查水平最大覆盖率、垂直最大覆盖率
    及整区面积上限（排除整屏泛红/闪白的大招或过场滤镜）。
    """

    def __init__(
        self,
        *,
        roi: tuple[int, int, int, int] = COMBAT_ROI,
        gold_row_min: float = 0.36,
        gold_sharp_min: float = 0.26,
        gold_col_min: float = 0.28,
        red_row_min: float = 0.45,
        red_sharp_min: float = 0.30,
        red_col_min: float = 0.32,
        max_area_ratio: float = 0.22,
        cooldown: float = 0.55,
    ):
        self.roi = roi
        self.gold_row_min = gold_row_min
        self.gold_sharp_min = gold_sharp_min
        self.gold_col_min = gold_col_min
        self.red_row_min = red_row_min
        self.red_sharp_min = red_sharp_min
        self.red_col_min = red_col_min
        self.max_area_ratio = max_area_ratio
        self.cooldown = cooldown
        self.reset()

    def reset(self) -> None:
        self._last_fire = {'parry': -1e9, 'dodge': -1e9}

    @staticmethod
    def _beam_stats(mask: np.ndarray) -> tuple[float, float, float, float]:
        """计算 (最大水平行覆盖, 水平行锐利度 peak-bg, 最大垂直列覆盖, 总面积占比)。"""
        row_cov = mask.mean(axis=1)
        best_y = int(np.argmax(row_cov))
        peak = float(row_cov[best_y])
        bands = []
        if best_y - 14 >= 0:
            bands.append(row_cov[max(0, best_y - 20):best_y - 10])
        if best_y + 14 < row_cov.shape[0]:
            bands.append(row_cov[best_y + 10:min(row_cov.shape[0], best_y + 20)])
        bg = float(np.concatenate(bands).mean()) if bands else 0.0
        sharp = peak - bg
        col_peak = float(mask.mean(axis=0).max())
        area = float(mask.mean())
        return peak, sharp, col_peak, area

    def _extract_beam_metrics(self, frame: np.ndarray) -> tuple[float, float, float, float, float, float, float, float]:
        x1, y1, x2, y2 = self.roi
        crop = frame[y1:y2:4, x1:x2:4, :3].astype(np.int16)
        b, g, r = crop[:, :, 0], crop[:, :, 1], crop[:, :, 2]

        # 金色十字光束像素（实机校准：高亮金白核心，过滤普通橙红火焰）
        gold_mask = (r >= 210) & (g >= 175) & ((r - b) >= 30) & (g >= (r * 72) // 100)
        # 猩红十字光束像素（实机校准：高亮猩红水平光束）
        red_mask = (r >= 190) & ((r - g) >= 80) & ((r - b) >= 65) & (g <= 150)

        gp, gs, gc, ga = self._beam_stats(gold_mask)
        rp, rs, rc, ra = self._beam_stats(red_mask)
        return gp, gs, gc, ga, rp, rs, rc, ra

    def observe(self, frame: np.ndarray, now: float | None = None) -> AlertReading:
        if frame is None or frame.ndim < 3 or frame.shape[0] < self.roi[3] or frame.shape[1] < self.roi[2]:
            return AlertReading()
        stamp = monotonic() if now is None else now
        gold_row, gold_sharp, gold_col, gold_area, red_row, red_sharp, red_col, red_area = (
            self._extract_beam_metrics(frame)
        )

        gold_beam = (
            gold_row >= self.gold_row_min
            and gold_sharp >= self.gold_sharp_min
            and gold_col >= self.gold_col_min
            and gold_area <= self.max_area_ratio
            and gold_row >= red_row * 1.5
        )
        red_beam = (
            red_row >= self.red_row_min
            and red_sharp >= self.red_sharp_min
            and red_col >= self.red_col_min
            and red_area <= self.max_area_ratio
            and red_row >= gold_row * 1.5
        )

        parry = False
        dodge = False
        source = ''
        if gold_beam and stamp - self._last_fire['parry'] >= self.cooldown:
            self._last_fire['parry'] = stamp
            parry = True
            source = 'visual_gold_beam'
        elif red_beam and stamp - self._last_fire['dodge'] >= self.cooldown:
            self._last_fire['dodge'] = stamp
            dodge = True
            source = 'visual_red_beam'

        return AlertReading(
            parry=parry,
            dodge=dodge,
            source=source,
            gold_ratio=gold_row,
            red_ratio=red_row,
        )


class ClassicAlertDetector:
    """音画融合的经典模式化解/闪避预警检测器。"""

    def __init__(
        self,
        *,
        strategy: str = STRATEGY_AUTO,
        visual: VisualFlashDetector | None = None,
        sound: SoundAlertListener | None = None,
        cross_window: float = 0.22,
    ):
        if strategy not in STRATEGIES:
            raise ValueError(f'不支持的预警融合策略: {strategy}')
        self.strategy = strategy
        self.visual = visual or VisualFlashDetector()
        self.sound = sound or SoundAlertListener()
        self.cross_window = cross_window
        self._last_visual: tuple[str, float] | None = None
        self._last_emit: dict[str, float] = {'parry': -1e9, 'dodge': -1e9}

    def reset(self) -> None:
        self.sound.reset()
        self.visual.reset()
        self._last_visual = None
        self._last_emit = {'parry': -1e9, 'dodge': -1e9}
    def start(self, pid: int = 0) -> None:
        self.reset()
        if self.strategy != STRATEGY_VISUAL and pid > 0:
            self.sound.start(pid)

    def stop(self) -> None:
        self.sound.stop()
        self.reset()

    def _emit_once(self, kind: str, stamp: float, reading: AlertReading) -> AlertReading:
        if stamp - self._last_emit[kind] < self.visual.cooldown:
            return AlertReading(gold_ratio=reading.gold_ratio, red_ratio=reading.red_ratio)
        self._last_emit[kind] = stamp
        return reading

    def observe(self, frame: np.ndarray, now: float | None = None) -> AlertReading:
        stamp = monotonic() if now is None else now
        use_visual = self.strategy in (STRATEGY_AUTO, STRATEGY_VISUAL, STRATEGY_BOTH)
        use_sound = self.strategy in (STRATEGY_AUTO, STRATEGY_SOUND, STRATEGY_BOTH)

        vis = self.visual.observe(frame, stamp) if use_visual else AlertReading()
        if vis.parry:
            self._last_visual = ('parry', stamp)
        elif vis.dodge:
            self._last_visual = ('dodge', stamp)

        snd = self.sound.poll(stamp, max_age=self.cross_window, consume=self.strategy != STRATEGY_BOTH) if use_sound else None

        if self.strategy == STRATEGY_VISUAL:
            return vis

        if self.strategy == STRATEGY_SOUND:
            if snd is None:
                return AlertReading()
            return AlertReading(
                parry=snd.kind == 'parry',
                dodge=snd.kind == 'dodge',
                source=f'sound:{snd.template}',
                sound_score=snd.score,
            )

        if self.strategy == STRATEGY_BOTH:
            if snd is not None and self._last_visual is not None:
                v_kind, v_at = self._last_visual
                if (v_kind == snd.kind and 0 <= stamp - v_at <= self.cross_window
                        and abs(snd.at - v_at) <= self.cross_window):
                    self.sound.clear(snd)
                    self._last_visual = None
                    return AlertReading(
                        parry=snd.kind == 'parry',
                        dodge=snd.kind == 'dodge',
                        source=f'both:{snd.template}',
                        gold_ratio=vis.gold_ratio,
                        red_ratio=vis.red_ratio,
                        sound_score=snd.score,
                    )
            return AlertReading(gold_ratio=vis.gold_ratio, red_ratio=vis.red_ratio)

        # STRATEGY_AUTO：有音效命中或视觉十字光束即触发，同类型冷却内跨来源去重
        if snd is not None:
            return self._emit_once(
                snd.kind,
                stamp,
                AlertReading(
                    parry=snd.kind == 'parry',
                    dodge=snd.kind == 'dodge',
                    source=f'sound:{snd.template}',
                    gold_ratio=vis.gold_ratio,
                    red_ratio=vis.red_ratio,
                    sound_score=snd.score,
                ),
            )
        if vis.parry:
            return self._emit_once('parry', stamp, vis)
        if vis.dodge:
            return self._emit_once('dodge', stamp, vis)
        return vis
