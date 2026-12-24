# -*- coding: utf-8 -*-
"""v0.0.35 实机战后领奖镜头最小探针（默认只读，不抢焦点、不重启任务）。

用法（在 port/working 目录下）::

    python scripts/probe_training_camera.py                  # 只读：抓一帧 + 识别 + 存证
    python scripts/probe_training_camera.py --analyze-only   # 同上（显式）
    python scripts/probe_training_camera.py --drag -600      # 仅 reward_* 转向页才放行：一次连续右拖
    python scripts/probe_training_camera.py --analyze-frame F:\\...\\saved.png  # 离线复算旧图

* 识别：直接调用项目的 ``src.daily_flow.modules.training_reward_vision.observe_reward_marker``
  （与历练任务同一组模板、ROI、阈值、glow 回退、near_hint 语义），结果字段 ``page`` /
  ``reward_marker`` / ``reward_edge`` / ``evidence`` 与线上一致。``raw`` 只是额外诊断分数。
* 输入：只有显式 ``--drag N`` 才会调用一次
  ``src.estate_live.LiveInput.weekly_scan_turn(native.check, N)``（周本/战后实测的连续
  右拖，每 6ms 发 20 单位，finally 松开右键），N 为 20 的倍数且 |N|<=900；负=左、正=右。
  入口先在当前帧确认 page 是 ``reward_*`` 转向页且方向同侧，再核对 1920x1080、
  游戏在前台、F10 未按、无键鼠按下、完整性级别不低于游戏、屏幕中心未被遮挡。
  任意一步失败都不发送输入。输入过程中 ``native.check()`` 在每次发事件前查 F10、
  前台、窗口身份和 WGC 目标；失焦/按 F10 即抛错并由 weekly_scan_turn 的 finally 松右键。
* 一次调用最多一段拖动，不循环重试；不按 F/不点击/不移动角色/不调用 SetForegroundWindow。
* 输出：``<工作区>/reports/evidence/v035-probe/<时间>-<模式>/`` 下
  ``report.json``、``latest.json``（根目录同步）、每帧原图/标注图/标记放大裁切。
"""
from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 诊断输出落在当前检出仓库内，不按目录深度猜测工作区；CI 的浅层路径也能导入。
DEFAULT_OUT_ROOT = ROOT / 'reports' / 'evidence' / 'v035-probe'
SIZE = (1920, 1080)
DEFAULT_TIMES = (0.15, 0.5, 1.2)
VK_F10 = 0x79

# 仅供 raw 诊断分使用；与线上 ROI 相同，区别只在线上还会叠加阈值 / 唯一性 / 边界判断。
RAW_TEMPLATES = ('training_mark', 'training_mark_close', 'training_reward_side',
                 'training_reward_right', 'training_reward_f', 'hud_h', 'hud_alt', 'hud_esc')
RAW_ROIS = {
    'training_mark': (360, 140, 1560, 435),
    'training_mark_close': (360, 140, 1560, 435),
    'training_reward_side': (1510, 305, 1700, 495),
    'training_reward_right': (1510, 305, 1700, 495),
    'training_reward_f': (896, 504, 986, 628),
    'hud_h': (310, 25, 365, 88),
    'hud_alt': (1780, 77, 1895, 135),
    'hud_esc': (1780, 77, 1895, 135),
}


def _iso_now():
    return datetime.now().astimezone().isoformat(timespec='milliseconds')


def _dpi_aware():
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _parse_times(text):
    values = []
    for part in str(text).split(','):
        part = part.strip()
        if not part:
            continue
        try:
            v = float(part)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f'--times 含非数字项: {part!r}') from exc
        if not math.isfinite(v) or v < 0.05 or v > 10.0:
            raise argparse.ArgumentTypeError('--times 的每个时刻须在 0.05..10.0 秒之间')
        values.append(round(v, 3))
    values = sorted(set(values))
    if not values:
        raise argparse.ArgumentTypeError('--times 不能为空，例如 0.15,0.5,1.2')
    if len(values) > 6:
        raise argparse.ArgumentTypeError('--times 最多 6 个时刻')
    return values


def valid_units(units):
    return (isinstance(units, int) and not isinstance(units, bool) and units != 0
            and abs(units) <= 900 and units % 20 == 0)


def _drag_type(text):
    try:
        v = int(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError('--drag 须为整数') from exc
    if not valid_units(v):
        raise argparse.ArgumentTypeError('--drag 须为非零整数、20 的倍数且 |N|<=900（负=左拖，正=右拖）')
    return v


def _turn_side(page):
    """返回线上 TURNS 映射中该页面所属的转向侧；非转向页返回 None。"""
    if not page:
        return None
    from src.daily_flow.modules.training_run import TURNS
    value = TURNS.get(page)
    return value.split('_')[0] if value else None


def _default_out_root():
    return Path(os.environ.get('OK_SP_PROBE_OUT', str(DEFAULT_OUT_ROOT)))


def _new_run_dir(root, mode):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    base = f'{stamp}-{mode}'
    candidate = root / base
    index = 1
    while candidate.exists():
        index += 1
        candidate = root / f'{base}-{index}'
    candidate.mkdir(parents=True)
    return candidate


# --------------------------------------------------------------------------- window / capture

def find_game_window():
    """只读枚举，按 src.config 的标题/类名/exe 找唯一游戏窗口，再用 estate_live.Window.identify 校验。"""
    import psutil
    import win32gui
    import win32process
    from src.config import GAME_CLASS, GAME_EXE
    from src.estate_live import Window

    candidates = []

    def _visit(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
                return True
            if win32gui.GetWindowText(hwnd).strip() != 'SilverPalace':
                return True
            if win32gui.GetClassName(hwnd) != GAME_CLASS:
                return True
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            if not pid:
                return True
            if Path(psutil.Process(pid).exe()).name.casefold() != GAME_EXE.casefold():
                return True
            candidates.append(hwnd)
        except Exception:
            pass
        return True

    win32gui.EnumWindows(_visit, None)
    if not candidates:
        raise RuntimeError('未找到可见的 SilverPalace 游戏窗口（未运行、最小化或被隐藏）')
    if len(candidates) != 1:
        raise RuntimeError(f'找到 {len(candidates)} 个 SilverPalace 候选窗口，无法唯一确认')
    return Window.identify(candidates[0])


def _integrity_info(win):
    from src.estate_live import integrity
    try:
        game = int(integrity(win.pid))
        probe = int(integrity(os.getpid()))
        return {'game_integrity': game, 'probe_integrity': probe, 'ok': game <= probe, 'error': None}
    except Exception as exc:  # 权限层级无法确认时不放行输入
        return {'game_integrity': None, 'probe_integrity': None, 'ok': False,
                'error': f'{type(exc).__name__}: {exc}'}


def _window_info(win):
    import win32api
    import win32gui
    origin = win32gui.ClientToScreen(win.hwnd, (0, 0))
    fg = win32gui.GetForegroundWindow()
    try:
        fg_title = win32gui.GetWindowText(fg)
    except Exception:
        fg_title = ''
    cx, cy = win32gui.GetCursorPos()
    return {
        'hwnd': int(win.hwnd), 'pid': int(win.pid), 'exe': str(win.path), 'title': win.title,
        'class': win.cls, 'client_size': [int(win.size[0]), int(win.size[1])],
        'client_origin_screen': [int(origin[0]), int(origin[1])],
        'foreground': bool(fg == win.hwnd), 'foreground_hwnd': int(fg), 'foreground_title': fg_title,
        'cursor_screen': [int(cx), int(cy)],
        'cursor_client': [int(cx - origin[0]), int(cy - origin[1])],
        'f10_down': bool(win32api.GetAsyncKeyState(VK_F10) & 0x8000),
    }


def grab_client_bgr(win, origin=None):
    """只读截屏：PIL ImageGrab 抓客户区矩形；不激活窗口、不移动鼠标、不发送输入。"""
    import numpy as np
    from PIL import ImageGrab
    import win32gui
    if origin is None:
        origin = win32gui.ClientToScreen(win.hwnd, (0, 0))
    left, top = int(origin[0]), int(origin[1])
    w, h = int(win.size[0]), int(win.size[1])
    try:
        img = ImageGrab.grab(bbox=(left, top, left + w, top + h), all_screens=True)
    except TypeError:
        img = ImageGrab.grab(bbox=(left, top, left + w, top + h))
    arr = np.asarray(img.convert('RGB'))
    if arr.shape[0] != h or arr.shape[1] != w:
        raise RuntimeError(f'截屏尺寸 {arr.shape[1]}x{arr.shape[0]} 与客户区 {w}x{h} 不一致')
    return arr[:, :, ::-1].copy()


def _grab_live(win, label, t0=None):
    import win32gui
    origin = win32gui.ClientToScreen(win.hwnd, (0, 0))
    captured_at = _iso_now()
    t1 = time.perf_counter()
    frame = grab_client_bgr(win, origin)
    t2 = time.perf_counter()
    fg_after = win32gui.GetForegroundWindow() == win.hwnd
    meta = {
        'label': label, 'captured_at': captured_at,
        'grab_duration_s': round(t2 - t1, 3),
        'client_origin_screen': [int(origin[0]), int(origin[1])],
        'foreground_at_capture': bool(fg_after),
    }
    if t0 is not None:
        meta['since_drag_return_start_s'] = round(t1 - t0, 3)
        meta['since_drag_return_s'] = round(t2 - t0, 3)
    return frame, meta


# --------------------------------------------------------------------------- analysis

def _raw_diagnostics(frame, features):
    """仅诊断分：全帧 top2 + 线上 ROI 内 best。不是线上判定，不能单独用来宣称识别成功。"""
    import cv2
    import numpy as np
    out = {
        'note': ('diagnostic only: cv2.matchTemplate TM_CCOEFF_NORMED on BGR; '
                 'full-frame top2 + production-ROI best. The production decision is '
                 'page/reward_marker/evidence from observe_reward_marker.'),
        'templates': {},
    }
    for name in RAW_TEMPLATES:
        key = 'sp_auto_' + name
        if not features.feature_exists(key):
            out['templates'][name] = {'error': 'template missing: ' + key}
            continue
        tmpl = features.feature_dict[key].mat
        if tmpl.ndim == 3 and tmpl.shape[2] == 4:
            tmpl = tmpl[:, :, :3]
        th, tw = tmpl.shape[:2]
        item = {}
        res = cv2.matchTemplate(frame, tmpl, cv2.TM_CCOEFF_NORMED)
        arr = res.copy()
        tops = []
        for _ in range(2):
            _, mx, _, loc = cv2.minMaxLoc(arr)
            if not np.isfinite(mx):
                break
            tops.append({'score': round(float(mx), 4),
                         'client': [int(loc[0] + tw // 2), int(loc[1] + th // 2)]})
            x0 = max(0, loc[0] - 44)
            x1 = min(arr.shape[1], loc[0] + 45)
            y0 = max(0, loc[1] - 44)
            y1 = min(arr.shape[0], loc[1] + 45)
            arr[y0:y1, x0:x1] = -1.0
        item['full_frame_top2'] = tops
        roi = RAW_ROIS.get(name)
        if roi:
            l, t, r, b = roi
            rr = cv2.matchTemplate(frame[t:b, l:r], tmpl, cv2.TM_CCOEFF_NORMED)
            _, mx, _, loc = cv2.minMaxLoc(rr)
            item['roi'] = {
                'box': [l, t, r, b], 'score': round(float(mx), 4),
                'client': [int(l + loc[0] + tw // 2), int(t + loc[1] + th // 2)],
            }
        out['templates'][name] = item
    return out


def _glow_candidate(frame, features):
    """独立计算线上 glow 回退候选（轮廓匹配）。只作诊断参考。"""
    try:
        from src.daily_flow.modules.training_reward_vision import GLOW_SHAPES, glow_marker
        names = ['sp_auto_' + k for k in GLOW_SHAPES]
        if not all(features.feature_exists(k) for k in names):
            return None
        point = glow_marker(frame, [features.feature_dict[k].mat for k in names])
        return [int(point[0]), int(point[1])] if point else None
    except Exception:
        return None


def analyze_frame(frame, features, *, near_hint=None, compute_raw=True):
    """用线上同一 observe_reward_marker 识别；返回 (record, view_or_None, next_near_hint)。"""
    out = {'page': None, 'reward_marker': None, 'reward_edge': None, 'evidence': {},
           'analysis_error': None, 'raw': None}
    h, w = frame.shape[:2]
    if (w, h) != SIZE:
        out['analysis_error'] = f'截图尺寸 {w}x{h} 不是 1920x1080，未按模板识别'
        return out, None, near_hint
    if not features.check_size(frame):
        out['analysis_error'] = 'FeatureSet.check_size 返回 False'
        return out, None, near_hint
    if compute_raw:
        try:
            out['raw'] = _raw_diagnostics(frame, features)
            out['raw']['glow_outline_candidate'] = _glow_candidate(frame, features)
        except Exception as exc:
            out['raw'] = {'error': f'{type(exc).__name__}: {exc}'}
    from src.daily_flow.modules.training_reward_vision import (
        GLOW_SHAPES, glow_marker, key_inside, observe_reward_marker)
    from src.daily_flow.template_match import Feature, unique_hit

    def hit(name, x, y, r, b, threshold=.90):
        return unique_hit(frame, features, Feature('sp_auto_' + name,
                                                   (x / 1920, y / 1080, r / 1920, b / 1080)), threshold)

    def edge_hit(name, x, y, r, b, threshold):
        return unique_hit(frame, features, Feature('sp_auto_' + name,
                                                   (x / 1920, y / 1080, r / 1920, b / 1080)),
                          threshold, gray=True)

    def glow():
        names = ['sp_auto_' + k for k in GLOW_SHAPES]
        if not all(features.feature_exists(k) for k in names):
            return None
        return glow_marker(frame, [features.feature_dict[k].mat for k in names])

    def bright_key():
        return (features.feature_exists('sp_auto_hud_h')
                and key_inside(frame, features.feature_dict['sp_auto_hud_h'].mat))

    evidence = {}
    view = None
    try:
        view = observe_reward_marker(frame, hit, edge_hit, evidence, near_hint=near_hint,
                                     glow=glow, bright_key=bright_key)
        out['page'] = view.page
        out['reward_marker'] = list(view.reward_marker) if view.reward_marker is not None else None
        out['reward_edge'] = list(view.reward_edge) if view.reward_edge is not None else None
    except Exception as exc:
        out['analysis_error'] = f'{type(exc).__name__}: {exc}'
    out['evidence'] = {k: (list(v) if isinstance(v, tuple) else v) for k, v in evidence.items()}
    next_hint = near_hint
    if (view is not None and view.page in ('reward_walk', 'reward_adjacent')
            and view.reward_marker is not None and not view.reward_recovered):
        next_hint = view.reward_marker
    return out, view, next_hint


def _annotate(frame, rec, label):
    import cv2
    im = frame.copy()
    h, w = im.shape[:2]
    cv2.drawMarker(im, (w // 2, h // 2), (255, 255, 255), cv2.MARKER_CROSS, 18, 1)
    page = rec.get('page') or 'unknown'
    marker = rec.get('reward_marker')
    if marker:
        x, y = int(marker[0]), int(marker[1])
        cv2.circle(im, (x, y), 40, (0, 0, 255), 2)
        cv2.drawMarker(im, (x, y), (0, 255, 0), cv2.MARKER_CROSS, 28, 2)
    lines = [f'{label}  page={page}']
    if marker:
        lines.append(f'marker client=({marker[0]},{marker[1]})'
                     + (f' screen=({rec["reward_marker_screen"][0]},{rec["reward_marker_screen"][1]})'
                        if rec.get('reward_marker_screen') else ''))
    else:
        lines.append('marker=None (see report.json raw scores / view the saved frame)')
    if rec.get('evidence'):
        lines.append('evidence=' + ','.join(rec['evidence'].keys()))
    if rec.get('analysis_error'):
        lines.append('ERROR=' + str(rec['analysis_error'])[:90])
    font, scale, thick = cv2.FONT_HERSHEY_SIMPLEX, 0.62, 1
    widths = [cv2.getTextSize(line, font, scale, thick)[0][0] for line in lines]
    x0, y0 = 390, 8
    x1, y1 = min(w - 10, x0 + max(widths) + 20), y0 + 30 + 27 * (len(lines) - 1) + 8
    shade = im.copy()
    cv2.rectangle(shade, (x0, y0), (x1, y1), (0, 0, 0), -1)
    cv2.addWeighted(shade, 0.62, im, 0.38, 0, im)
    for i, line in enumerate(lines):
        cv2.putText(im, line, (x0 + 10, 30 + i * 27 + y0), font, scale, (255, 255, 255), thick, cv2.LINE_AA)
    return im


def _save_marker_crop(frame, marker, path):
    import cv2
    h, w = frame.shape[:2]
    x, y = int(marker[0]), int(marker[1])
    l, t = max(0, x - 120), max(0, y - 90)
    r, b = min(w, x + 120), min(h, y + 90)
    crop = frame[t:b, l:r]
    if crop.size:
        cv2.imwrite(str(path), cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_NEAREST))


def process_frame(frame, meta, *, features, run_dir, near_hint, compute_raw, screen_origin):
    import cv2
    from ok.util.blur import apply_blur_areas, get_blur_algorithm
    from src.config import blur_area
    rec = dict(meta)
    h, w = frame.shape[:2]
    rec['image_size'] = [int(w), int(h)]
    rec['mean_bgr'] = [round(float(v), 2) for v in frame.reshape(-1, 3).mean(axis=0)]
    # 磁盘证据复用 OK 原生 blur_area（左下 UID）脱敏；识别仍用内存里的原始帧。
    # 原始帧、标注图和标记裁片都从脱敏副本生成，避免任何一张落盘图泄露 UID。
    saved_frame = apply_blur_areas(frame, blur_area, get_blur_algorithm(None))
    rec['saved_frame_privacy'] = 'ok.util.blur:blur_area'
    raw_path = run_dir / f'{meta["label"]}.png'
    if not cv2.imwrite(str(raw_path), saved_frame):
        raise RuntimeError(f'无法写入截图 {raw_path}')
    rec['file'] = raw_path.name
    analysis, view, next_hint = analyze_frame(frame, features, near_hint=near_hint,
                                              compute_raw=compute_raw)
    rec.update(analysis)
    marker = rec.get('reward_marker')
    if screen_origin is not None and marker:
        rec['reward_marker_screen'] = [int(screen_origin[0] + marker[0]),
                                       int(screen_origin[1] + marker[1])]
    else:
        rec['reward_marker_screen'] = None
    ann = _annotate(saved_frame, rec, meta['label'])
    ann_path = run_dir / f'{meta["label"]}-annotated.png'
    if not cv2.imwrite(str(ann_path), ann):
        raise RuntimeError(f'无法写入标注图 {ann_path}')
    rec['annotated_file'] = ann_path.name
    if marker:
        crop_path = run_dir / f'{meta["label"]}-marker-x3.png'
        _save_marker_crop(saved_frame, marker, crop_path)
        rec['marker_crop_file'] = crop_path.name
    return rec, next_hint


# --------------------------------------------------------------------------- guarded input

def _preflight(win, rec, units, integ, *, allow_opposite=False):
    """发送输入前最后一次只读核对；任何一项为假都拒绝发送。"""
    import win32api
    import win32gui
    from src.estate_live import LiveInput
    reasons = []
    page = rec.get('page')
    try:
        side = _turn_side(page)
    except Exception:
        side = None
    page_is_turn = side is not None
    if not page_is_turn:
        reasons.append(f'当前识别页不是 reward_* 转向页 (page={page!r})')
    direction_ok = bool(side) and ((side == 'left' and units < 0) or (side == 'right' and units > 0))
    if side and not direction_ok and not allow_opposite:
        reasons.append(f'--drag={units} 与实际转向侧 {side} 不一致（left 用负数，right 用正数；'
                       '如确需反向对照请显式加 --allow-opposite-direction）')
    if not valid_units(units):
        reasons.append('drag units 无效')
    if tuple(win.size) != SIZE:
        reasons.append(f'客户区 {win.size} 不是 1920x1080')
    if rec.get('analysis_error'):
        reasons.append('首帧识别异常: ' + str(rec['analysis_error']))
    if win32gui.GetForegroundWindow() != win.hwnd:
        reasons.append('游戏窗口不在前台')
    f10_down = bool(win32api.GetAsyncKeyState(VK_F10) & 0x8000)
    if f10_down:
        reasons.append('F10 处于按下状态')
    any_held = bool(LiveInput._any_input_held())
    if any_held:
        reasons.append('检测到按键或鼠标按下（请完全松开手再运行）')
    if not (integ and integ.get('ok')):
        reasons.append('探针完整性级别低于游戏或无法确认: ' + str((integ or {}).get('error')))
    center = win32gui.ClientToScreen(win.hwnd, (960, 540))
    center_hit = win32gui.WindowFromPoint(center) == win.hwnd
    if not center_hit:
        reasons.append('客户区中心 (960,540) 被其它窗口遮挡')
    return {
        'ok': not reasons, 'reasons': reasons, 'reason': '；'.join(reasons),
        'page': page, 'turn_side': side, 'page_is_turn': page_is_turn,
        'direction_matches_page': direction_ok, 'size_1920x1080': tuple(win.size) == SIZE,
        'opposite_direction_allowed': bool(allow_opposite and side and not direction_ok),
        'foreground': bool(win32gui.GetForegroundWindow() == win.hwnd),
        'f10_down': f10_down, 'any_input_held': any_held,
        'integrity_ok': bool(integ and integ.get('ok')),
        'center_unoccluded': center_hit,
    }


def _build_native(win):
    """不启动 Qt/不拥有 WGC 截图，只把 LiveInput.weekly_scan_turn 所需的只读适配挂到实例上。

    输入路径、按键/前台/F10 检查与右键释放全部走 src.estate_live.LiveInput 原有代码。
    """
    from src.estate_live import LiveInput, Window
    import win32gui

    identity = Window.identify(win.hwnd)
    if identity != win:
        raise RuntimeError('窗口身份在准备输入时发生变化，未发送输入')

    class _HwndWindow:
        def __init__(self, hwnd):
            self.hwnd = int(hwnd)
            self.top_hwnd = int(hwnd)
            self.top_offset_x = 0
            self.top_offset_y = 0
            self.device_manager = None

        def is_foreground(self):
            return win32gui.GetForegroundWindow() == self.hwnd

    class _Capture:
        def __init__(self, hwnd, hwnd_window):
            self.capture_hwnd = int(hwnd)
            self.hwnd_window = hwnd_window

        def get_abs_cords(self, x, y):
            return win32gui.ClientToScreen(self.capture_hwnd, (int(x), int(y)))

    hwnd_window = _HwndWindow(win.hwnd)
    capture = _Capture(win.hwnd, hwnd_window)
    native = object.__new__(LiveInput)
    native.identity = identity
    native.target = int(win.hwnd)
    native.size = tuple(win.size)
    native.hwnd_window = hwnd_window
    native.capture = capture
    native.point = None
    native._click_tol = 0
    native._training_scrolled = False
    return native


# --------------------------------------------------------------------------- reports

def _comparison(frames, before):
    bx, by = (before.get('reward_marker') if before.get('reward_marker') else (None, None))
    rows = []
    for f in frames:
        if f is before:
            continue
        m = f.get('reward_marker')
        delta = [int(m[0] - bx), int(m[1] - by)] if (m and bx is not None) else None
        rows.append({'label': f.get('label'), 'since_drag_return_s': f.get('since_drag_return_s'),
                     'page': f.get('page'), 'reward_marker': m, 'delta_from_before_px': delta})
    return rows


def _write_report(out_root, run_dir, report):
    text = json.dumps(report, ensure_ascii=False, indent=2)
    (run_dir / 'report.json').write_text(text, encoding='utf-8')
    latest = Path(out_root) / 'latest.json'
    tmp = Path(out_root) / '.latest.json.tmp'
    tmp.write_text(text, encoding='utf-8')
    os.replace(tmp, latest)


def _fmt_marker(rec):
    m = rec.get('reward_marker')
    if not m:
        return 'None'
    s = f'({m[0]},{m[1]})'
    if rec.get('reward_marker_screen'):
        s += f' screen=({rec["reward_marker_screen"][0]},{rec["reward_marker_screen"][1]})'
    return s


def _print_report(report):
    print('=' * 78)
    print(f'probe_training_camera mode={report.get("mode")} run_dir={report.get("run_dir")}')
    win = report.get('window') or {}
    if win.get('hwnd'):
        print(f'window hwnd=0x{win["hwnd"]:X} pid={win["pid"]} client={win["client_size"][0]}x{win["client_size"][1]} '
              f'origin={win["client_origin_screen"]} foreground={win["foreground"]} f10={win["f10_down"]}')
        integ = win.get('integrity')
        if integ:
            print(f'integrity game={integ.get("game_integrity")} probe={integ.get("probe_integrity")} ok={integ.get("ok")}')
    for f in report.get('frames', []):
        since = f.get('since_drag_return_s')
        prefix = f'[{f["label"]}]' + (f' +{since:.3f}s' if since is not None else '')
        print(f'{prefix} page={f.get("page")} marker={_fmt_marker(f)} evidence={list((f.get("evidence") or {}).keys())}'
              + (f' ERROR={f.get("analysis_error")}' if f.get('analysis_error') else ''))
        if not f.get('reward_marker'):
            raw = f.get('raw') or {}
            parts = []
            for name in ('training_mark', 'training_mark_close', 'training_reward_side',
                         'training_reward_right', 'training_reward_f'):
                item = (raw.get('templates') or {}).get(name) or {}
                top = (item.get('full_frame_top2') or [None])[0]
                if top:
                    parts.append(f'{name}={top["score"]:.3f}@{top["client"]}')
            if 'glow_outline_candidate' in raw:
                parts.append(f'glow={raw.get("glow_outline_candidate")}')
            if parts:
                print('   raw full-frame top1 (diagnostic only): ' + '; '.join(parts))
    for row in report.get('comparison') or []:
        print(f'  Δ vs before: {row["label"]} page={row["page"]} marker={row["reward_marker"]} '
              f'delta_px={row["delta_from_before_px"]}')
    inp = report.get('input')
    if inp:
        if inp.get('requested'):
            print(f'input: --drag {inp.get("units")} attempted={inp.get("attempted")} outcome={inp.get("outcome")} '
                  f'refused={inp.get("refused_reason")} error={inp.get("error")}')
        else:
            print('input: none (analyze-only)')
    if report.get('fatal_error'):
        print('FATAL: ' + report['fatal_error'])
    print('report: ' + str(Path(report['run_dir']) / 'report.json'))
    print('latest: ' + str(Path(report.get('out_root', '')) / 'latest.json'))


# --------------------------------------------------------------------------- modes

def _run_offline_frame(args, run_dir, report, features, compute_raw):
    import cv2
    src = Path(args.analyze_frame)
    frame = cv2.imread(str(src))
    if frame is None:
        raise RuntimeError(f'无法读取离线截图: {src}')
    report['window'] = {'hwnd': None, 'source_frame': str(src.resolve()),
                        'client_size': [int(frame.shape[1]), int(frame.shape[0])]}
    meta = {'label': '00-offline', 'captured_at': _iso_now(), 'source_frame': str(src.resolve())}
    rec, _ = process_frame(frame, meta, features=features, run_dir=run_dir, near_hint=None,
                           compute_raw=compute_raw, screen_origin=None)
    report['frames'] = [rec]
    report['comparison'] = _comparison([rec], rec)


def _run_live(args, run_dir, report, features, compute_raw):
    import win32api
    import win32gui
    win = find_game_window()
    report['window'] = _window_info(win)
    report['window']['integrity'] = _integrity_info(win)
    report['window']['path'] = win.path
    report['window']['started'] = win.started
    integ = report['window']['integrity']
    report['input'] = {'requested': False, 'units': None,
                       'method': 'src.estate_live.LiveInput.weekly_scan_turn', 'attempted': False,
                       'outcome': None, 'error': None, 'refused_reason': None}

    before_frame, before_meta = _grab_live(win, '00-before')
    origin = tuple(before_meta['client_origin_screen'])
    before, near_hint = process_frame(before_frame, before_meta, features=features, run_dir=run_dir,
                                      near_hint=None, compute_raw=compute_raw, screen_origin=origin)
    frames = [before]
    report['frames'] = frames
    if args.drag is None:
        report['comparison'] = _comparison(frames, before)
        return

    report['input'].update({'requested': True, 'units': int(args.drag),
                            'requested_times_after_return_s': list(args.times)})
    checks = _preflight(win, before, args.drag, integ, allow_opposite=args.allow_opposite_direction)
    report['input']['preconditions'] = checks
    if not checks['ok']:
        report['input']['refused_reason'] = checks['reason']
        report['comparison'] = _comparison(frames, before)
        return

    # 第二帧：避免首帧分析耗时内画面已经切走；仍只读。
    pre_frame, pre_meta = _grab_live(win, '00b-pre-drag')
    pre, near_hint = process_frame(pre_frame, pre_meta, features=features, run_dir=run_dir,
                                   near_hint=near_hint, compute_raw=compute_raw, screen_origin=origin)
    frames.append(pre)
    checks2 = _preflight(win, pre, args.drag, integ, allow_opposite=args.allow_opposite_direction)
    report['input']['preconditions_pre_drag'] = checks2
    if not checks2['ok']:
        report['input']['refused_reason'] = 'pre-drag 复核未通过: ' + checks2['reason']
        report['comparison'] = _comparison(frames, before)
        return

    try:
        native = _build_native(win)
    except Exception as exc:
        report['input']['error'] = f'{type(exc).__name__}: {exc}'
        report['input']['refused_reason'] = '构造最小 LiveInput 适配失败，未发送输入'
        report['comparison'] = _comparison(frames, before)
        return

    # 注意：真正发输入仅此一次；方法内部每 6ms 事件前调用 native.check()（F10/前台/身份/目标），
    # 并在 finally 发 RIGHTUP。
    t_call = time.perf_counter()
    report['input']['call_started_at'] = _iso_now()
    report['input']['attempted'] = True
    outcome = None
    error = None
    try:
        outcome = native.weekly_scan_turn(native.check, int(args.drag))
    except Exception as exc:
        error = f'{type(exc).__name__}: {exc}'
        report['input']['error'] = error
        report['input']['traceback'] = traceback.format_exc(limit=8)
    t_ret = time.perf_counter()
    report['input'].update({
        'outcome': outcome if error is None else None,
        'call_returned_at': _iso_now(),
        'call_duration_s': round(t_ret - t_call, 3),
        'right_button_down_after': bool(win32api.GetAsyncKeyState(0x02) & 0x8000),
        'foreground_after': bool(win32gui.GetForegroundWindow() == win.hwnd),
    })

    # 按绝对时刻抓齐（抓图期间不分析，避免计算拖慢后续采样），之后再逐帧识别。
    captures = []
    for index, t in enumerate(args.times):
        due = t_ret + float(t)
        while True:
            now = time.perf_counter()
            if now >= due:
                break
            time.sleep(min(0.008, max(0.0, due - now)))
        label = f'{index + 1:02d}-post-{float(t):.3f}s'
        frame_i, meta_i = _grab_live(win, label, t0=t_ret)
        meta_i['requested_after_return_s'] = float(t)
        captures.append((frame_i, meta_i))
    for frame_i, meta_i in captures:
        rec_i, near_hint = process_frame(frame_i, meta_i, features=features, run_dir=run_dir,
                                         near_hint=near_hint, compute_raw=compute_raw,
                                         screen_origin=tuple(meta_i['client_origin_screen']))
        frames.append(rec_i)
    report['comparison'] = _comparison(frames, before)


def build_parser():
    parser = argparse.ArgumentParser(
        description='v0.0.35 实机战后领奖镜头探针：默认只读抓图+奖励标记识别；--drag 才会发一次受保护的周本式右拖。')
    parser.add_argument('--analyze-only', action='store_true',
                        help='只抓当前帧并识别（不带 --drag 时的默认行为）；零输入。')
    parser.add_argument('--drag', type=_drag_type, default=None, metavar='UNITS',
                        help='显式发送一段右拖：20 的倍数、|UNITS|<=900；负=左拖，正=右拖。仅 reward_* 转向页同侧才放行。')
    parser.add_argument('--allow-opposite-direction', action='store_true',
                        help='反向对照专用：允许 --drag 符号与页面默认转向侧相反（仍要求 reward_* 转向页与其它全部保护通过）。')
    parser.add_argument('--times', type=_parse_times, default=list(DEFAULT_TIMES),
                        metavar='T1,T2,...', help='drag 调用返回后的抓图时刻（秒），默认 0.15,0.5,1.2')
    parser.add_argument('--analyze-frame', default=None, metavar='PNG',
                        help='离线分析一张已保存的 1920x1080 截图：不抓屏、不读取窗口、不发送输入。')
    parser.add_argument('--no-raw', action='store_true', help='跳过 raw 诊断匹配分数（更快）。')
    parser.add_argument('--out-root', default=None, help='输出根目录（默认 reports/evidence/v035-probe）。')
    return parser


def main(argv=None):
    if hasattr(sys.stdout, 'reconfigure'):
        try:
            sys.stdout.reconfigure(encoding='utf-8', errors='replace')
            sys.stderr.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.analyze_only and args.drag is not None:
        parser.error('--analyze-only 与 --drag 互斥')
    if args.analyze_frame and args.drag is not None:
        parser.error('--analyze-frame 是离线模式，不能与 --drag 同用')
    if args.analyze_frame:
        mode = 'offline-frame'
    elif args.drag is not None:
        mode = 'drag'
    else:
        mode = 'analyze-only'

    _dpi_aware()
    os.chdir(str(ROOT))
    out_root = Path(args.out_root).resolve() if args.out_root else _default_out_root().resolve()
    compute_raw = not args.no_raw
    started = time.perf_counter()
    run_dir = _new_run_dir(out_root, mode)
    report = {
        'tool': 'probe_training_camera', 'version': 1, 'mode': mode,
        'started_at': _iso_now(), 'cwd': os.getcwd(), 'python': sys.executable,
        'run_dir': str(run_dir), 'out_root': str(out_root),
        'config': {'drag_units': args.drag, 'times_after_return_s': list(args.times),
                   'compute_raw': compute_raw, 'analyze_frame': args.analyze_frame},
    }
    exit_code = 0
    try:
        from src.read_daily import offline_features
        features = offline_features()
        if mode == 'offline-frame':
            _run_offline_frame(args, run_dir, report, features, compute_raw)
        else:
            _run_live(args, run_dir, report, features, compute_raw)
    except Exception as exc:
        report['fatal_error'] = f'{type(exc).__name__}: {exc}'
        report['traceback'] = traceback.format_exc(limit=12)
        exit_code = 2
    report['finished_at'] = _iso_now()
    report['duration_s'] = round(time.perf_counter() - started, 3)
    try:
        _write_report(out_root, run_dir, report)
    except Exception as exc:
        print('[report write failed]', type(exc).__name__, exc)
        exit_code = 2
    _print_report(report)
    inp = report.get('input') or {}
    if mode == 'drag' and exit_code == 0 and (inp.get('refused_reason') or inp.get('error')):
        exit_code = 3
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
