"""旅馆里看门标和物品标记：在画面哪里、房间换没换、画面动没动、能不能按 F。

标记是立在门或物品上方的图标和名字，远近大小不同，会被头、人和别的标记挡住一部分；左上角的字总在最上层。
都取三种颜色里最暗的一种来比：白字仍是白的，暖色的灯、墙和金边变暗。
一个标记拆成前两个字、后两个字、图标三块，各比各的，认准一块就知道整个标记在哪里。
"""
from collections import deque
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple
import time

import cv2
import numpy as np

from src.daily_flow.modules.hotel_walk import Door, Look
from src.daily_flow.modules.training_reward_vision import f_prompt

ASSETS = Path(__file__).resolve().parents[3]/'assets/templates'
MARKS = 'sp_auto_hotel_marks_1920x1080_0_0.png'        # 每行一种标记，字高 48，名字中心在 (132, 140)
PROMPT = 'sp_auto_hotel_prompt_1920x1080_78_294.png'   # 「选择一扇门进入下一房间」，字和描边以外为 0
KEY = 'sp_auto_training_reward_f_1920x1080_928_548.png'   # 交互提示的 F 键
ROW, FULL = 164, 48
KIND = ('战斗门', '精英门', '首领门', '精英门', '补给门', '事件门',     # 各行是什么，第四行是「战斗·困难」
        '住宿激励', '退房离店', '恢复生命值', '战斗门')
SHOP, TABLE, LONG = 4, 8, 9                            # 商人头上也是「补给商店」，与补给门同一行；餐桌；「无伤战斗」这类名字
START = '开战点'                                       # 进门后按 F 开打的沙漏，头上的名字和进来的那扇门一样
HEAD, TAIL, ICON = 0, 1, 2                             # 标记的三块：前两个字、后两个字、图标
MIDDLE = 82, 174                                       # 各块占哪几列
NAME = {HEAD: (33, 132), TAIL: (132, 231), ICON: MIDDLE}
PARTS = ({HEAD: (82, 183), ICON: MIDDLE}, NAME, {HEAD: (33, 132), TAIL: (132, 231)},
         {HEAD: (25, 126), TAIL: (138, 239), ICON: MIDDLE}, NAME, NAME,
         NAME, NAME, {HEAD: (9, 108), TAIL: (156, 254), ICON: MIDDLE}, {TAIL: (132, 231), ICON: MIDDLE})
DRAWN = {(LONG, TAIL): 1, (LONG, ICON): 0}             # 前两个字不认，后两个字和图标用别的行的图
FIGHT = {0: HEAD, 1: TAIL, 2: TAIL, 3: HEAD, LONG: TAIL}   # 哪几行的哪一块是「战斗」
SURE, LIKELY = .85, .7   # 录像里认对的一块多在 .90 以上，认错的名字最高 .75、图标最高 .70；像七成时要另一块也认准
SIZES = [11.5*1.16**i for i in range(11)]              # 每个字 11～54 像素；门标在进门以前到不了 40，只试前九个
TOP = 500                                              # 标记都在这一行以上


class Mark(NamedTuple):
    row: int
    x: float        # 名字中心
    y: float
    size: float     # 每个字多少像素


@lru_cache(None)
def _picture(name):
    return cv2.imdecode(np.fromfile(ASSETS/name, np.uint8), cv2.IMREAD_GRAYSCALE)


@lru_cache(None)
def _piece(row, part, size):
    """标记的一块缩到每个字 size 像素：图、遮罩、它的中心离名字中心多远。"""
    x, r = PARTS[row][part]
    y, b = (0, 96) if part == ICON else (115, 164)
    k = size/FULL
    row = DRAWN.get((row, part), row)
    image = _picture(MARKS)[row*ROW+y:row*ROW+b, x:r]
    small = cv2.resize(image, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    mask = cv2.resize((image > 0).astype(np.uint8), small.shape[::-1], interpolation=cv2.INTER_NEAREST) if part == ICON else None
    return small, mask, ((x+r)/2-132)*k, ((y+b)/2-140)*k


def _white(image):
    blue, green, red = cv2.split(image[:, :, :3])
    return cv2.min(cv2.min(blue, green), red)


def _half(image):
    return cv2.resize(image, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)


def _match(image, template, mask=None):
    """最像的一处：(相似度, 中心 x, 中心 y)。"""
    h, w = template.shape
    if image.shape[0] < h or image.shape[1] < w:
        return 0., 0., 0.
    scores = cv2.matchTemplate(image, template, cv2.TM_CCOEFF_NORMED, mask=mask)
    if mask is not None:
        scores[~np.isfinite(scores)] = 0
    _, score, _, (x, y) = cv2.minMaxLoc(scores)
    return score, x+(w-1)/2, y+(h-1)/2


def _cut(image, x, y, w, h):
    """以 (x, y) 为中心裁一块，返回图和左上角。"""
    left, top = max(0, round(x-w/2)), max(0, round(y-h/2))
    return image[top:max(top, round(y+h/2)), left:max(left, round(x+w/2))], left, top


def _rough(half, row, part, sizes):
    """在缩小一半的图里大致找最像的两处：[(相似度, 标记)]，坐标按原大小。"""
    found = []
    for size in sizes:
        piece, mask, dx, dy = _piece(row, part, round(size*2)/4)
        score, x, y = _match(half, piece, mask)
        found.append((score, Mark(row, 2*(x-dx)+.5, 2*(y-dy)+.5, size)))
    found.sort(key=lambda f: -f[0])
    first = found[0][1]
    return found[:1]+[f for f in found if abs(f[1].x-first.x) > first.size or abs(f[1].y-first.y) > first.size][:1]


def _check(white, part, mark, reach=4, scales=(.92, .95, .975, 1., 1.025, 1.05, 1.08)):
    """假定标记在 mark 处，仔细比其中一块：(相似度, 按这一块重新算出的标记)。"""
    best = 0., mark
    for scale in scales:
        size = round(mark.size*scale*4)/4
        piece, mask, dx, dy = _piece(mark.row, part, size)
        image, left, top = _cut(white, mark.x+dx, mark.y+dy, piece.shape[1]+2*reach, piece.shape[0]+2*reach)
        score, x, y = _match(image, piece, mask)
        if score > best[0]:
            best = score, Mark(mark.row, left+x-dx, top+y-dy, size)
    return best


def _sure(white, part, score, mark):
    """认出其中一块以后，确定是哪种标记；拿不准时为 None。"""
    if score < LIKELY:
        return None
    if FIGHT.get(mark.row) == part:                       # 「战斗」也可能是「精英战斗」这类名字的一半
        x = mark.x+_piece(mark.row, part, mark.size)[2]

        def others(row):
            way = Mark(row, x-_piece(row, FIGHT[row], mark.size)[2], *mark[2:])
            return max(_check(white, p, way, 3, (1.,))[0] for p in PARTS[row] if p != FIGHT[row]), way
        fits, way = max(map(others, FIGHT), key=lambda f: f[0])
        # 走到门前图标会出画面，已经知道前面还有两个字的照旧算。
        mark = way if fits > .6 else mark if mark.row == LONG else Mark(0, x, *mark[2:])
    if score < SURE and max(_check(white, p, mark, 3)[0] for p in PARTS[mark.row] if p != part) < SURE:
        return None
    return mark


def _spots(white):
    """有纯白细笔画的几块地方。"""
    thin = cv2.morphologyEx(white, cv2.MORPH_TOPHAT, np.ones((9, 9), np.uint8))
    dense = cv2.resize((thin > 75).astype(np.uint8)*255, None, fx=.125, fy=.125, interpolation=cv2.INTER_AREA)
    dense = cv2.dilate((dense > 25).astype(np.uint8), np.ones((3, 5), np.uint8))
    _, _, stats, _ = cv2.connectedComponentsWithStats(dense)
    return [(max(0, 8*x-10), max(0, 8*y-6), 8*(x+w)+10, 8*(y+h)+6) for x, y, w, h, area in stats[1:].tolist() if area > 18]


def _search(white, words, sizes):
    """整张画面里找这几块名字，返回认准的标记。"""
    found = []
    for x, y, r, b in _spots(white):
        half = _half(white[y:b, x:r])
        for row, part in words:
            for score, mark in _rough(half, row, part, sizes):
                if score > .55:
                    score, mark = _check(white, part, mark._replace(x=x+mark.x, y=y+mark.y))
                    found.append((score, part, mark))
    marks = []
    for score, part, mark in sorted(found, key=lambda f: -f[0]):
        mark = _sure(white, part, score, mark)
        if mark and all(abs(mark.x-m.x) > 2*m.size or abs(mark.y-m.y) > m.size for m in marks):
            marks.append(mark)
    return marks


def _person(mark):
    """「补给商店」也挂在商人头上，只有门标的一半高：同样大小的字，位置更低。字小于 20 时离得远，分不清，当成门。"""
    slant = 960/(960**2+(mark.x-960)**2)**.5            # 偏在一边的字会显得更大、更高
    size = mark.size*slant
    return size > 20 and (540-mark.y)*slant < 25*size-280


def _prompt(frame):
    """有没有交互提示的 F 键。没有时 f_prompt 要四十多毫秒，走路时每张都看太慢，先粗比一次排除。"""
    gray = cv2.cvtColor(frame[505:585, 925:965, :3], cv2.COLOR_BGR2GRAY)
    return _match(gray, _picture(KEY)[3:29, 4:30])[0] > .6 and f_prompt(frame)


def _row(kind):
    return SHOP if kind == '补给商店' else KIND.index(kind)


class DoorEyes:
    """每次取一张新画面。不带 door 时站着认全部门标；带 door 时只找这一扇，先看它该在的地方。

    kind 给出「住宿激励」「退房离店」「补给商店」（商人）「恢复生命值」或「开战点」时，只看这一种标记，不看门。
    ahead(画面) 核对左上角是不是已经换成下一间的房号：脚碰到门槛就换，人可能还在门外，被门框挡着。
    """

    def __init__(self, capture, task, kind=None, clock=time.monotonic, ahead=None):
        self.capture, self.kind, self.clock, self.ahead = capture, kind, clock, ahead
        self.count = 0
        self.number = None                  # 开始时左上角的房间号
        self.shop = False                   # 这间房里有商人，「补给商店」不是门
        self.marks = []                     # 上次看到的标记：整张认时是全部，跟着走时是那一个
        self.past = deque(maxlen=8)         # 最近几张的 (时间, 缩小的画面)

    def __call__(self, door=None):
        frame = self.capture()
        now = self.clock()
        self.count += 1
        seen = []
        if door is None:
            seen = self.marks = self._all(frame)
        elif 0 <= door.x < 1920 and door.y >= 0:
            seen = self._follow(frame, door)
            self.marks = seen or self.marks
        doors = tuple(Door(self.kind or KIND[m.row], m.x, m.y, m.size) for m in seen)
        here = self._here(frame)
        onward = not here and self.ahead is not None and self.ahead(frame)
        return Look(now, self.count, here or onward, doors, door is None, self._still(frame, now), None, frame,
                    prompt=self.kind is not None and _prompt(frame), next=onward)

    # ---- 标记 ----
    def _wide(self, frame, words):
        """整幅上半部里认出的标记。"""
        white = _white(frame[:TOP])
        white[100:345, :330] = 0                          # 左上角的字另看
        marks = _search(white, words, SIZES if self.kind else SIZES[:9])
        merchant = [m for m in marks if m.row == SHOP and _person(m)]
        if self.kind == '补给商店':
            return merchant
        # 商人离得远时只看高低分不清；有餐桌的也一定是补给房
        self.shop = self.shop or bool(merchant) or any(m.row == TABLE for m in marks)
        return [m for m in marks if not (self.shop and m.row == SHOP)]

    def _all(self, frame):
        if self.kind == START:
            return [m for m in self._wide(frame, ((0, HEAD), (1, HEAD))) if m.row in FIGHT]
        if self.kind:
            row = _row(self.kind)
            return self._wide(frame, ((row, HEAD), (row, TAIL)))
        marks = self._wide(frame, ((0, HEAD), (1, HEAD), (SHOP, HEAD), (SHOP, TAIL), (5, HEAD), (5, TAIL), (TABLE, HEAD)))
        return [m for m in marks if m.row != TABLE]

    def _follow(self, frame, door):
        """先在预计的位置附近找，找不到再看整幅上半部。"""
        known = [m for m in self.marks if self.kind or KIND[m.row] == door.kind]
        old = min(known, key=lambda m: abs(m.x-door.x)+abs(m.y-door.y), default=Mark(_row(door.kind), 0, 0, 18))
        image, left, top = _cut(frame[:TOP], door.x, door.y-40, 260, 240)
        white = _white(image)
        half = _half(white)
        for part in PARTS[old.row]:
            score, mark = _rough(half, old.row, part, [old.size*k for k in (.87, .93, 1., 1.07, 1.15, 1.23)])[0]
            if score > .55:
                score, mark = _check(white, part, mark, 3)
                mark = _sure(white, part, score, mark)
                if mark and mark.row == old.row:
                    return [mark._replace(x=left+mark.x, y=top+mark.y)]
        marks = self._wide(frame, [(old.row, part) for part in PARTS[old.row] if part != ICON])
        return sorted((m for m in marks if m.row == old.row), key=lambda m: abs(m.x-door.x))[:1]

    # ---- 固定位置的字和按键 ----
    def _here(self, frame):
        """房间号没变；找门时提示那句话也还在。只比笔画和贴着笔画的黑边，后面是亮墙还是黑影都一样。"""
        white = _white(frame[142:325, 10:350])            # 转视角时这些字会一起左右晃
        shift = 0
        if self.kind is None:
            prompt = _picture(PROMPT)
            score, x, _ = _match(white[149:180, 36:328], prompt, (prompt > 0).astype(np.uint8))
            if score < .6:
                return False
            shift = round(x-(prompt.shape[1]-1)/2)-32
        strip = np.maximum(white[:46], 120)
        if self.number is None:
            core = strip[1:45, 37+shift:99+shift]         # 房间号是纯白的，「/12」是灰的
            strokes = (core > .8*core.max()).astype(np.uint8)
            if not 50 < strokes.sum() < 600:              # 没有房间号，或正好和亮墙混在一起
                return self.kind is None
            self.number = core, cv2.dilate(strokes, np.ones((3, 3), np.uint8))
        return _match(strip[:, 4:132], *self.number)[0] > .75

    # ---- 画面动没动 ----
    def _still(self, frame, now):
        """与 0.12 秒以前的画面比，人物以外几乎没变。隔得太近时走动也变得很少，所以不直接比上一张。"""
        gray = cv2.cvtColor(frame[160:800, 480:1680, :3], cv2.COLOR_BGR2GRAY)
        gray = cv2.resize(gray, (150, 80), interpolation=cv2.INTER_AREA).astype('float32')
        tiles = gray.reshape(8, 10, 15, 10).transpose(0, 2, 1, 3).reshape(120, 100)
        before = next((old for t, old in reversed(self.past) if now-t >= .12), None)
        self.past.append((now, tiles))
        if before is None:
            return False
        rich = np.minimum(before.std(axis=1), tiles.std(axis=1)) >= 4
        return bool(rich.sum() >= 30 and np.median(abs(tiles-before).mean(axis=1)[rich]) <= 2.5)
