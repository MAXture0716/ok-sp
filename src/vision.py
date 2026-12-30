"""诊断画面遮挡与 OCR 文本清理。"""
from collections.abc import Iterable


def blur_diagnostic_frame(frame, og):
    """返回框架遮挡过的副本。没有有效遮挡时，框架会交回原帧，此时返回 None。"""
    from ok.util.blur import apply_blur_areas, get_blur_algorithm
    algorithm = get_blur_algorithm(getattr(og, 'global_config', None))
    view = apply_blur_areas(frame, og.config.get('blur_area'), algorithm)
    return None if view is frame else view


def recognized_text(boxes: Iterable[object] | None) -> list[str]:
    result = []
    for box in boxes or ():
        value = getattr(box, 'name', None)
        if isinstance(value, str) and value.strip():
            result.append(value.strip())
    return result
