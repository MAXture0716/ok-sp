"""在大地图上平移一次，实际位移由上层重新识图确认。"""
from math import hypot, isfinite

from src.daily_flow.key_runtime import check_key_runtime
from src.resolution import supported_size


def _stroke(delta):
    from src.daily_flow.modules.street_ui import DRAG, GRIP
    dx, dy = delta
    if not all(isfinite(n) for n in (dx, dy)) or hypot(dx, dy) < 24:
        raise RuntimeError('拖图距离异常或过小，避免误点图钉')
    # 位移方向与地图相同。按比例限幅，起止点都在已知的地图可拖动区域。
    ratio = max(1., abs(dx)/DRAG[0], abs(dy)/DRAG[1])
    dx, dy = round(float(dx)/ratio), round(float(dy)/ratio)
    x, y = GRIP[0]-dx//2, GRIP[1]-dy//2
    return (x, y), (x+dx, y+dy)


def drag(task, native, lease, delta, guard):
    """delta 为 1920×1080 下期望地图移动量。返回本次请求的像素量，不能当成实测。"""
    if getattr(native, 'is_child_session', False) or native.is_background or not supported_size(native.size):
        raise RuntimeError('大地图拖动只支持前台 16:9 窗口')
    size = tuple(native.size)
    start, end = _stroke(delta)

    def check():
        lease.assert_valid()
        check_key_runtime(task)
        window = task.executor.method.hwnd_window
        if window is not native.hwnd_window or window.hwnd != native.target or tuple(native.size) != size:
            raise RuntimeError('拖动地图时游戏窗口或尺寸发生变化')

    def page():
        if guard() is False:
            raise RuntimeError('没有认出可拖动的大地图')

    check()
    native.drag_map(start, end, page, check)
    task.sleep(.3)
    return end[0]-start[0], end[1]-start[1]
