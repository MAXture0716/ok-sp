"""历练星芒平滑对中：两套公共输入驱动共用的参数、几何与配速纯逻辑。"""
import time

TRAINING_AIM_SPEED = 1200.0
TRAINING_AIM_FINE_SPEED = 200.0
TRAINING_AIM_STEP_MAX = 20
AIM_MAX_SECONDS = 15.0
AIM_SPEED_CAP = 4000.0


def check_aim_sweep(direction, guard, observe, max_seconds, speed, size, supported):
    """校验平滑瞄准的公共参数，返回 (转向符号, 实际速度)。不触碰窗口或输入。"""
    if speed is not None and (isinstance(speed, bool) or not isinstance(speed, (int, float))
                              or not 0 < speed <= AIM_SPEED_CAP):
        raise RuntimeError('历练连续对中速度无效')
    sign = {'left': -1, 'right': 1}.get(direction)
    if (sign is None or not callable(guard) or not callable(observe)
            or isinstance(max_seconds, bool) or not isinstance(max_seconds, (int, float))
            or not 0 < max_seconds <= AIM_MAX_SECONDS or not supported):
        raise RuntimeError('历练连续对中参数或画面尺寸不明')
    return sign, TRAINING_AIM_SPEED if speed is None else float(speed)


def aim_sweep_geometry(size, sign):
    """返回 (起点, 回中横坐标, 纵坐标)。从远离中线的一侧起跑，在对侧边界前瞬移回中。"""
    width, height = size
    if width < 120:
        raise RuntimeError('历练画面过窄，未连续调整视角')
    row = height // 2
    margin = max(1, round(40 * width / 1920))
    start_x = margin if sign > 0 else width - margin
    recenter_x = width - margin if sign > 0 else margin
    return (start_x, row), recenter_x, row


def training_aim_cycle(*, guard, sign, speed, max_units, stop_event, state, send_step,
                       clock=time.perf_counter, yield_thread=time.sleep):
    """按真实时间匀速发小步，每次发送前复核 guard，停止事件置位后不再移动。

    send_step(delta) 负责真正发一次相对移动（可含边界回中）；state['moved'] 记录累计当量。
    """
    if (sign not in (-1, 1) or isinstance(speed, bool) or not isinstance(speed, (int, float)) or speed <= 0
            or isinstance(max_units, bool) or not isinstance(max_units, int) or max_units <= 0
            or not callable(guard) or not callable(send_step) or not callable(clock)
            or not callable(yield_thread) or not isinstance(state, dict) or 'moved' not in state):
        raise RuntimeError('历练连续对中循环参数无效')
    last_emit = clock()
    while state['moved'] < max_units and not stop_event.is_set():
        now = clock()
        due = int((now - last_emit) * speed)
        if due < 1:
            yield_thread(0)
            continue
        guard()
        if stop_event.is_set():
            break
        step = min(due, TRAINING_AIM_STEP_MAX, max_units - state['moved'])
        send_step(sign * step)
        state['moved'] += step
        last_emit += step / speed
