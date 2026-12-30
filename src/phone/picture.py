"""游戏画面。发出去以前先遮住左下角的 UID，没遮成就不发。只看，不能点。"""
import base64
import time

WIDTH, QUALITY = 1280, 70


class NoPicture(ValueError):
    pass


def jpeg(frame):
    import cv2
    import numpy as np
    from ok import Box, og
    from ok.util.blur import apply_blur_areas, get_blur_algorithm, get_blur_rects
    if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8 or frame.ndim != 3
            or frame.shape[2] not in (3, 4) or not frame.size):
        raise NoPicture('画面格式无效，这张画面不发。')
    frame = frame[:, :, :3]
    high, wide = frame.shape[:2]

    def cover(width, height):
        # INTER_AREA 会混合边界像素。按原图实际遮挡框向外取整，包含所有相交的输出像素。
        rects = get_blur_rects(og.config.get('blur_area'), wide, high)
        return [Box(x * width // wide, y * height // high,
                    to_x=((x + w) * width + wide - 1) // wide,
                    to_y=((y + h) * height + high - 1) // high) for x, y, w, h in rects]

    if wide > WIDTH:
        height = round(high * WIDTH / wide)
        if not height:
            raise NoPicture('画面尺寸无效，这张画面不发。')
        frame = cv2.resize(frame, (WIDTH, height), interpolation=cv2.INTER_AREA)
    view = apply_blur_areas(frame, cover, get_blur_algorithm(getattr(og, 'global_config', None)))
    if view is frame or not isinstance(view, np.ndarray) or view.shape != frame.shape or view.dtype != frame.dtype:
        raise NoPicture('没能遮住 UID，这张画面不发。')
    done, data = cv2.imencode('.jpg', view, [cv2.IMWRITE_JPEG_QUALITY, QUALITY])
    if not done:
        raise NoPicture('画面没有做成图片。')
    return data.tobytes()


def grab(running):
    """(截到的时刻, 画面)。任务在跑时用它自己取到的那一张，不去抢截图。OK 每次睡眠都会清掉当前帧，另留的这一张本来给出错截图用。

    任务暂停后这一张不会再换，时刻也还是当时的。不知道时刻就给 None，不拿现在的时间顶替。"""
    from ok import og
    at = getattr(og.executor, '_last_frame_time', None)  # 先取时刻：正好换了一张时，只会说得早一点
    frame = getattr(og.executor, '_last_frame', None) if running else None
    if frame is not None:
        return at or None, frame
    method = og.device_manager.capture_method
    if method is None or not method.connected():
        raise NoPicture('游戏没有打开。')
    frame = method.get_frame(busy_wait=2)
    if frame is None:
        raise NoPicture('现在没有收到游戏画面。')
    return time.time(), frame


def current(running):
    at, frame = grab(running)
    return at, 'data:image/jpeg;base64,' + base64.b64encode(jpeg(frame)).decode()
