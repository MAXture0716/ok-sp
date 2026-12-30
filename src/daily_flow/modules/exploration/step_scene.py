"""把一张归一化画面读成短步行走要的现场（#190）。只读，不发送输入，未接入任何任务。

clear 只在每一项都确认时为真，任何一项读不准都不是。reason 写明为什么不是，供日志和排查。识别出错照常抛出。
调用方须知道画面说明不了什么：
- 楼层和资源看不出来，由调用方在现场核实后传入，这里原样交回，不传就是不知道
- 一张画面看不出是否还在更新，须由调用方比较前后两张
- 读到「开启宝箱」不等于免费，也说明不了是哪一个箱子：提示固定在一处，不跟着箱子走。stop_id 只是调用方的原话
- 「没有提示」只指 chest_read.PROMPT 那一块（画面中间偏右）。别处的按键，只有剧情选项和追击提示会认；其余看不到
- 「没有提示」要连续两次、相隔 0.1 秒以上才算，刚淡入时字太淡

只用于 1920×1080 的窗口。其他尺寸换算过来键帽会发虚，多半不能确认。
"""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from src.daily_flow import key_vision, loading, mode_prompt, reconnect
from src.daily_flow.modules import combat, fight_icon, finisher, map_travel, qte, story, street_vision
from src.daily_flow.modules.exploration import chest_read
from src.daily_flow.modules.exploration.locate import MinimapSpec

# 1920×1080 下由三段录像测得，见 tasks/188-explore-locate。上方是镜头朝向。
CENTER = 190, 143
SPEC = MinimapSpec(1.368, 74., 15., True, 'camera')
UNKNOWN = 'unknown'

# 大世界必有的键帽，各自的查找范围。骑着马时 Tab 高一格，不在这里；右上角是 Esc 或 Alt。
TOP = 1780, 77, 1895, 135
KEYS = {'hud_h_1920x1080_322_41': (310, 25, 365, 88), 'hud_tab_1920x1080_1822_1026': (1780, 1008, 1895, 1069),
        'hud_esc_1920x1080_1812_92': TOP, 'hud_alt_1920x1080_1812_92': TOP}
RIM = 4  # 键帽外沿会透出背景，不比
# 相关系数，以及黑白反差是模板的几倍：压暗、泛白都不影响前者，只能靠后者。四段录像里最低 0.972 和 0.93。
LIKE, GAIN = .9, .88
ROWS = range(600, 901, 6)  # 弹窗按钮那一行可能的高度，仓库见过 726 和 762
_TEMPLATES = Path(__file__).resolve().parents[4] / 'assets/templates'


@dataclass(frozen=True)
class StepScene:
    """前五项与行走要的 StepView 同名，用 to(StepView) 转过去。"""
    crop: object = None         # 小地图灰度裁图；没有小地图时为 None
    resource: object = None
    floor: str = UNKNOWN
    clear: bool = False
    target: str | None = None   # 只会是调用方给的 stop_id
    reason: str = ''            # clear 为假的原因
    unsure: bool = False        # 只是提示这一眼没读准，别的都确认过：松着键可以再看几张。其余原因一律停下

    def to(self, view):
        return view(crop=self.crop, resource=self.resource, floor=self.floor, clear=self.clear, target=self.target)


def minimap(frame):
    """以小地图中心为中心的正方形灰度裁图，与 SPEC 配套。不判断小地图在不在。"""
    (x, y), r = CENTER, int(SPEC.outer)
    return cv2.cvtColor(frame[y-r:y+r+1, x-r:x+r+1, :3], cv2.COLOR_BGR2GRAY)


@lru_cache(maxsize=None)
def _cap(name):
    image = cv2.imdecode(np.fromfile(_TEMPLATES / f'sp_auto_{name}.png', np.uint8), cv2.IMREAD_GRAYSCALE)
    return image[RIM:-RIM, RIM:-RIM]


def _solid(frame, name):
    """键帽在原位，而且黑白分明：上面没有压着别的东西。"""
    (x, y, r, b), cap = KEYS[name], _cap(name)
    area = cv2.cvtColor(frame[y:b, x:r, :3], cv2.COLOR_BGR2GRAY)
    _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(area, cap, cv2.TM_CCOEFF_NORMED))
    seen = area[y:y+cap.shape[0], x:x+cap.shape[1]]
    return score >= LIKE and score * seen.std() / cap.std() >= GAIN


def _fighting(frame, features):
    # 新的 Player 不带前几张画面的状态。认不出战斗、但倒计时在，也算。
    hit = combat.frame_hit(frame, features)
    player = combat.Player(untimed=True)
    page = player.step(frame, SimpleNamespace(config={combat.SINGLE: True}), hit)['page']
    return (page != 'unknown' or player.clock or fight_icon.visible(frame) or fight_icon.e_key(frame)
            or fight_icon.simple_mode(frame) or combat.center_parry(hit) or combat.center_dodge(hit)
            or finisher.find(frame))


def _covered(frame):
    return (any(mode_prompt.dialog_buttons(frame, row) for row in ROWS)
            or map_travel.panel_open(frame) or map_travel.confirm_button(frame)
            or qte.find(frame) or story.skip_button(frame)[0] >= story.SKIP_SCORE
            or story.option_key(frame)[0] >= story.OPTION_SCORE)


def _blocked(frame, task, ring):
    """不能确认是可以走动的大世界时，返回原因。"""
    if ring is None:
        return '没有小地图'
    if ring.color == street_vision.RED:
        return '小地图外圈变红，附近有伪装者'
    if reconnect.is_reconnecting(frame, task):
        return '网络重连提示'
    if loading.loading_percent(frame, task):
        return '正在加载'
    h, tab, esc, alt = (_solid(frame, name) for name in KEYS)
    if not (h and tab and (esc or alt)):
        return '常驻按键不全或不清楚，可能压着弹层、正在切换或骑着马'
    if not task.in_world(frame, 'detective'):
        return '没有确认大世界页面'
    if _fighting(frame, task.executor.feature_set):
        return '可能在战斗'
    if street_vision.watching(frame) or street_vision.can_expose(frame):
        return '正在观察路人'
    if _covered(frame):
        return '有弹窗、选项或其他操作'


def read_scene(frame, task, *, stop_id=None, key=None, resource=None, floor=UNKNOWN):
    """frame 为归一化画面，task 为 OK 任务（用它的 in_world、ocr 和模板）。
    in_world 会更新任务界面上的「主界面复核」一行，除此之外不改动任何东西。

    到站提示须是「开启宝箱」并且按键正是 key，才给出 stop_id。没给 stop_id 时，任何提示都算别的交互。
    """
    if stop_id is not None and not (isinstance(stop_id, str) and stop_id and isinstance(key, str) and key):
        raise ValueError('给出 stop_id 时须同时给出要核对的按键')

    def scene(crop=None, reason='', target=None, unsure=False):
        return StepScene(crop, resource, floor, not reason, target, reason, unsure)

    if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8 or frame.ndim != 3
            or frame.shape[:2] != (1080, 1920) or frame.shape[2] < 3):
        return scene(reason='画面尺寸或格式不对')
    ring = street_vision.read_ring(frame)
    crop = None if ring is None else minimap(frame)
    if reason := _blocked(frame, task, ring):
        return scene(crop, reason)
    prompt = chest_read.read_prompt(frame, task)
    # 孤立的 F 文字识别常常漏掉：看得见 F 却没读到字，不能算没有提示。
    unread = prompt.kind == chest_read.NONE and key_vision.f_prompt(frame)
    if prompt.kind == chest_read.NONE and not unread:
        return scene(crop)
    if prompt.kind == chest_read.OPEN and stop_id is not None and prompt.key == key.upper():
        return scene(crop, target=stop_id)
    if unread or prompt.kind == chest_read.UNSURE:
        return scene(crop, '提示读不准', unsure=True)
    return scene(crop, '开箱提示不在预期内' if prompt.kind == chest_read.OPEN else '别的交互提示')
