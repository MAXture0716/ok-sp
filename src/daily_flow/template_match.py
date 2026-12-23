"""可独立调用的 OK FeatureSet 单目标匹配。"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Feature:
    name: str
    region: tuple[float, float, float, float]  # x0,y0,x1,y1

def valid_point(point):
    return (isinstance(point, tuple) and len(point) == 2
            and all(type(v) is int for v in point)
            and 0 <= point[0] < 1920 and 0 <= point[1] < 1080)


def unique_hit(frame, features, spec, threshold=.92, *, gray=False, masked=False):
    """Only existing OK FeatureSet; no OCR, image saves, or diagnostic output."""
    if not features or not features.check_size(frame) or not features.feature_exists(spec.name):
        return None
    x, y, r, b = spec.region
    h, w = frame.shape[:2]
    import cv2
    template = features.feature_dict[spec.name].mat
    if (template.shape[0] > (b-y)*h or template.shape[1] > (r-x)*w
            or max(v[0] for v in cv2.meanStdDev(template)[1]) < 5):
        raise RuntimeError('无效视觉模板')
    # Existing matcher receives normalized region; reject clipped/ambiguous results.
    kwargs = {'use_gray_scale': True} if gray else {}
    if masked:
        # 历练奖励图标在亮天空/雪山上与深色训练截图背景不同；只比较浅色
        # 形状本身，忽略模板自带背景。灰度+掩码在当前 1920 实机帧上能恢复
        # 正确位置，普通逐像素匹配只有 0.49。
        def bright_shape(template):
            gray_template = (cv2.cvtColor(template, cv2.COLOR_BGR2GRAY)
                             if len(template.shape) == 3 else template)
            return cv2.threshold(gray_template, 140, 255, cv2.THRESH_BINARY)[1]
        kwargs.update(use_gray_scale=True, mask_function=bright_shape)
    hits = features.find_feature(frame, spec.name, threshold=threshold,
                                 x=x, y=y, to_x=r, to_y=b, limit=2,
                                 **kwargs) or ()
    if len(hits) > 1:
        raise RuntimeError('视觉目标存在多个匹配')
    if not hits:
        return None
    hit = hits[0]
    h, w = frame.shape[:2]
    if (hit.width <= 0 or hit.height <= 0 or
            not (x*w <= hit.x and hit.x+hit.width <= r*w and
                 y*h <= hit.y and hit.y+hit.height <= b*h)):
        return None
    p = (round((hit.x+hit.width/2)*1920/w), round((hit.y+hit.height/2)*1080/h))
    return p if valid_point(p) else None
