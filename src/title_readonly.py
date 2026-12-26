"""本机与子会话共用的标题页和任务起始页识别。只读传入帧，点击和等待由各入口处理。"""

TITLE_OCR_THRESHOLD = 0.8
TITLE_ENTRY_CENTER = (960, 660)
TITLE_LOAD_TIMEOUT = 120.0
TITLE_BUTTON_TEXT = ('公告', '设置', '登出', '退出', '修复', '注销')


def title_screen(frame, task):
    """Read the title/announcement screen from pixels only: (state, OCR boxes).

    state 为 title、game（已知的游戏画面）、other（其他画面）、unreadable（黑屏、尺寸不对）或 failed（模板或 OCR 出错）。
    """
    if frame is None or getattr(frame, 'shape', (0, 0))[:2] != (1080, 1920):
        return 'unreadable', ()
    import numpy as np
    if getattr(frame, 'ndim', 0) != 3 or frame.shape[2] < 3:
        return 'unreadable', ()
    pixels = frame[..., :3]
    # A black/loading/cutscene frame has no title UI; never click it.
    if float(np.std(pixels)) < 8.0 or float(np.mean(pixels)) < 8.0:
        return 'unreadable', ()
    from src.daily_flow.template_match import Feature, unique_hit
    features = getattr(getattr(task, 'executor', None), 'feature_set', None)
    if features is not None:
        # Any already-known gameplay page (HUD/menu/dialog) wins; never click there.
        for key, box in (('hud_h', (310, 25, 365, 88)), ('hud_esc', (1780, 77, 1895, 135)),
                         ('menu_anchor', (250, 255, 475, 355)),
                         ('menu_label', (490, 568, 632, 644)),
                         ('hud_tab', (1780, 1008, 1895, 1069)),
                         ('obtained', (874, 182, 1046, 284)),
                         ('close_text', (814, 932, 1106, 1030))):
            spec = Feature('sp_auto_' + key, tuple(value / size for value, size in
                                                     zip(box, (1920, 1080, 1920, 1080))))
            try:
                if unique_hit(pixels, features, spec, 0.82):
                    return 'game', ()
            except Exception:
                # A broken/ambiguous gameplay guard must not fall through to a click.
                return 'failed', ()
    from ok.task.exceptions import FinishedException, TaskDisabledException
    try:
        boxes = task.ocr(frame=pixels, threshold=TITLE_OCR_THRESHOLD, log=False, screenshot=False)
    except (FinishedException, TaskDisabledException):
        raise
    except Exception:
        return 'failed', ()
    boxes = tuple(boxes or ())
    texts = []
    for item in boxes:
        name = getattr(item, 'name', None)
        if isinstance(name, str) and name.strip():
            texts.append(name.strip())
    if not texts:
        return 'other', boxes
    diagnostics = sum(1 for text in texts if any(token in text for token in ('批准文号', '出版物号', '著作权人', '适龄提示')))
    title = sum(1 for text in texts if '白银之城' in text)
    right_edge = 0
    for item in boxes:
        name = getattr(item, 'name', '').strip() if isinstance(getattr(item, 'name', None), str) else ''
        left = int(getattr(item, 'x', 0) or 0)
        width = int(getattr(item, 'width', 0) or 0)
        if any(name.startswith(label) for label in TITLE_BUTTON_TEXT):
            if left >= 1700 or left + width >= 1750:
                right_edge += 1
    # Real title OCR: 5 right-edge menu labels plus 2 legal lines and the title.
    # Requiring the right-edge menu makes a loading/splash logo insufficient.
    if right_edge >= 2 and diagnostics >= 1 and (title >= 1 or right_edge >= 3):
        return 'title', boxes
    return 'other', boxes


def title_entry_snapshot(frame, task):
    """本机 -t 启动使用：当前画面是否为可点击进入的标题画面。"""
    return title_screen(frame, task)[0] == 'title'


def task_start_page(frame, task):
    """Return the page the project tasks accept as a starting point, else None."""
    features = getattr(getattr(task, 'executor', None), 'feature_set', None)
    if features is None:
        return None
    from ok.task.exceptions import FinishedException, TaskDisabledException
    try:
        return task.main_page(frame)
    except (FinishedException, TaskDisabledException):
        raise
    except Exception:
        return None
