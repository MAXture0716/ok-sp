"""旅馆选门只读导航；只靠近已确认的房门，不触发钩索、购买或事件选项。"""
import re
from math import isfinite
from time import monotonic
from unicodedata import normalize

from src.daily_flow.ocr import read_region_words as _read

TURN_CENTER_PX = 36
_HARD = re.compile(r'辉煌岁月层级难度(III|II|IV|V)(?![IV])')
_EASY = '辉煌岁月层级难度I'


def parse_progress(words):
    """Read exactly one consistent hotel counter; enemy objectives are not counters."""
    if '辉煌岁月层级' not in ''.join(words):
        return None
    # 半透明 HUD 背景亮点常被 OCR 误识别为前导圆点（如 ·进度 / ·5/8）。
    cleaned = [w.strip('·•・.,:;-_ ') for w in words]
    # 原生 OCR 可能先返回数值，也可能先返回「进度」。不把远处的目标计数配给它。
    values = set()
    for i, word in enumerate(cleaned):
        match = re.fullmatch(r'(?:进度)?([1-9][0-9]*)/([1-9][0-9]*)', word)
        if not match:
            continue
        if not word.startswith('进度') and '进度' not in cleaned[max(i-1, 0):i+2]:
            return None
        values.add(tuple(map(int, match.groups())))
    if len(values) != 1:
        return None
    current, total = values.pop()
    return (current, total) if current <= total else None


def single_tier_bar(frame):
    import numpy as np
    band = frame[248:265, 241:288, :3]
    # 半透明 HUD 后的亮柱会产生竖线。保留浅金色字形及白色高光。
    bright = ((band.min(axis=2) > 145) & (band[:,:,1] >= 205)).sum(axis=0)
    columns = np.flatnonzero(bright >= 11)
    return bool(1 <= len(columns) <= 5 and columns[-1]-columns[0] < 5
                and 249 <= 241+columns.mean() <= 255 and (bright[19:] < 5).all())


def room_evidence(frame, task):
    if frame is None or frame.shape[:2] != (1080, 1920):
        return None, None
    words = _read(frame, task, 30, 108, 395, 281)
    progress = parse_progress(words)
    if progress is None:
        # 背景亮线可使宽裁区丢失分子。只补缺失值，不覆盖冲突的完整计数。
        text = ''.join(words)
        if ('辉煌岁月层级' not in text or '进度' not in text or text.count('/') > 1
                or any(re.search(r'\d+/\d+', word) for word in words)):
            return None, None
        detail = _read(frame, task, 38,108,329,278)
        progress = parse_progress(detail)
        if not progress:
            return None, None
        counter = _read(frame, task, 40,110,162,217)
        expected = f'{progress[0]}/{progress[1]}'
        if sorted(counter) != sorted(('进度',expected)) and tuple(counter) != ('进度'+expected,):
            return None, None
        for word in words:
            if '/' in word:
                left,right = word.removeprefix('进度').split('/')
                if (left and left!=str(progress[0])) or (right and right!=str(progress[1])):
                    return None, None
        if hard := _HARD.search(''.join(detail)):
            return progress, hard[1]

    # 强制保留明确的高难度；不能因后面有其他文字而降为局部残缺读数 I。
    wide = ''.join(words)
    if hard := _HARD.search(wide):
        return progress, hard[1]
    line = ''.join(_read(frame, task, 28, 235, 410, 280))
    if hard := _HARD.search(line):
        return progress, hard[1]
    # 靠近门时两处宽裁区都可能只读到「难度」。窄裁区仅用于拦截，不能授权。
    tight = ''.join(_read(frame, task, 30, 240, 290, 275))
    if hard := _HARD.fullmatch(tight):
        return progress, hard[1]
    # 720p 时 OCR 经常漏掉孤立的 I。两处完整标题加独立竖线及两侧空白复核。
    easy_reads = (_EASY, _EASY[:-1], _EASY[:-1]+'1', _EASY[:-1]+'|', _EASY[:-1]+'「', _EASY[:-1]+'!')
    if (line in easy_reads and tight in easy_reads
            and wide.endswith(easy_reads) and single_tier_bar(frame)):
        return progress, 'I'
    # I 可能是 III 的残缺读数。只有两处明确为 I 且大块读数无冲突才允许接手。
    if line == _EASY and (wide.endswith(_EASY) or (
            wide.endswith(('辉煌岁月层级', '辉煌岁月层级难度'))
            and ''.join(_read(frame, task, 50, 238, 370, 276)) == _EASY)):
        return progress, 'I'
    return progress, None


def read_progress(frame, task):
    return room_evidence(frame, task)[0]


def room_prompt(frame, task, *, progress=None):
    """Require the current frame's hotel counter and explicit next-room prompt."""
    if frame is None or frame.shape[:2] != (1080, 1920):
        return False
    prompt = '选择一扇门进入下一房间'
    words = _read(frame, task, 20, 280, 510, 335)
    if ''.join(words) != prompt:
        # 门名或浮动的 F 钩索会落进宽裁区。用任务栏本身独立复核，
        # 不把钩索当门标，也不允许单凭钩索开始扫视。
        if prompt not in ''.join(words) and not any(w in _DOOR_NAMES for w in words):
            return False
        if ''.join(_read(frame, task, 65, 284, 340, 332)) != prompt:
            return False
    progress = progress or read_progress(frame, task)
    return bool(progress and progress[0] < progress[1])


def _battle_marker(frame, x, y):
    # 录像中“战斗”正上方为浅色双剑和红色中心。文字和图标须同时存在。
    patch = frame[max(0,y-55):y-5, x-30:x+30, :3].astype('int16')
    b, g, r = (patch[:, :, i] for i in range(3))
    pale = (patch.min(axis=2) > 155) & (patch.max(axis=2)-patch.min(axis=2) < 70)
    # 排除金色门框和暖色墙面；图标中心偏紫红。
    red = (r > g+15) & (r > b+15) & (r > 100) & (b >= g-4)
    return pale.sum() >= 50 and red.sum() >= 25


def _supply_marker(frame, x, y):
    # 第三房出口的蓝色天平旁有紫色菱形。房内商人也叫补给商店，但无此门标。
    patch = frame[max(0,y-52):y-3,x-22:x+22,:3].astype('int16')
    b,g,r = (patch[:,:,i] for i in range(3))
    icon = (b > 110) & (b > r+28) & (b > g+10)
    if icon.sum() < 60 or (patch.min(axis=2)>155).sum() < 65:
        return False
    if y < 55:
        return _lit_portal(frame,x) is not None
    # 钩索菱形与天平在不同深度，经过仓库中心时会换侧。
    for start in (x+32,x-85):
        side = frame[y-54:y+6,start:start+53,:3].astype('int16')
        b,g,r = (side[:,:,i] for i in range(3))
        purple = (b > 85) & (b > g+24) & (r > g+8)
        if purple.sum() >= 35:
            return True
    # 钩索离屏后仍有天平和门槛。要求光带正对门名，中间为暗门洞，
    # 光带下方仍有暗边，避免把灯和仓库地板当成入口。
    import cv2
    import numpy as np
    area = frame[y+35:965,x-155:x+155,:3]
    b,g,r = cv2.split(area)
    gold = ((r>145)&(g>110)&(cv2.subtract(r,b)>50)&(cv2.subtract(g,b)>20)).astype('uint8')
    bars = cv2.morphologyEx(gold,cv2.MORPH_OPEN,np.ones((1,12),np.uint8))
    for u,v,w,h,n in cv2.connectedComponentsWithStats(bars)[2][1:]:
        u,v,w,h,n = map(int,(u,v,w,h,n))
        if (28 <= w <= 290 and 3 <= h <= .36*w and n >= 2*w
                and abs(u+w//2-155) <= max(22,.32*w) and 1.35*w <= v <= 5.5*w
                and v+h+15 < len(g) and (g[v-w:v-5,u:u+w]<90).mean()>.60
                and (g[v+h+5:v+h+15,u:u+w]<105).mean()>.55):
            return True
    return False


def _event_marker(frame, x, y):
    # 随机事件门上方为蓝白图标，下方门洞常被暗芯分成上下两块金光（上沿拱光+下沿门槛光）。
    # 若 [F] 钩索紫色菱形遮挡了上方蓝白图标，仍允许靠下方同轴金光+暗芯复核。
    patch = frame[max(0, y-55):y-5, max(0, x-25):min(frame.shape[1], x+25), :3].astype('int16')
    if patch.size == 0:
        return False
    b, g, r = (patch[:, :, i] for i in range(3))
    pale = (patch.min(axis=2) > 155) & (patch.max(axis=2) - patch.min(axis=2) < 70)
    blue = (b > 110) & (b > r + 15) & (b > g + 5)
    icon_ok = pale.sum() >= 60 and blue.sum() >= 60
    if not icon_ok:
        hook = frame[max(0, y-130):y+10, max(0, x-140):min(frame.shape[1], x+140), :3].astype('int16')
        if hook.size == 0:
            return False
        hb, hg, hr = (hook[:, :, i] for i in range(3))
        purple = (hb > 85) & (hb > hg + 24) & (hr > hg + 8)
        if purple.sum() < 40:
            return False
    import cv2
    left = max(0, x-180)
    area = frame[y+18:950, left:min(frame.shape[1], x+180), :3]
    if area.size == 0:
        return False
    cx0 = x - left
    b, g, r = cv2.split(area)
    glow = ((r > 135) & (g > 100) & (cv2.subtract(r, b) > 38) & (cv2.subtract(g, b) > 15)).astype('uint8')
    blobs = [
        tuple(map(int, row))
        for row in cv2.connectedComponentsWithStats(glow)[2][1:]
        if row[2] >= 30 and row[4] >= 220 and abs(row[0] + row[2] // 2 - cx0) <= max(45, int(row[2] * 0.45))
    ]
    tops = [bl for bl in blobs if bl[1] <= 180]
    bottoms = [bl for bl in blobs if bl[1] >= 90]
    for top in tops:
        for bot in bottoms:
            if bot[1] <= top[1] + top[3] // 2:
                continue
            if bot[1] - top[1] < max(75, int(0.75 * max(top[2], bot[2]))):
                continue
            core = g[top[1] + top[3] // 2:bot[1],
                     max(0, bot[0] + bot[2] // 4):min(area.shape[1], bot[0] + 3 * bot[2] // 4)]
            if core.size and (core < 90).mean() >= 0.55:
                return True
    # 单开门从侧面斜看时，门板会遮住一半光幕，只剩一条窄而高的竖向金光。
    if icon_ok:
        for row in cv2.connectedComponentsWithStats(glow)[2][1:]:
            u, v, w, h, n = map(int, row)
            if (14 <= w <= 80 and h >= max(65, int(1.8 * w)) and n >= 450
                    and v <= 120 and abs(u + w // 2 - cx0) <= 35):
                margin_x0, margin_x1 = max(0, u - 35), min(area.shape[1], u + w + 35)
                strip = g[v:min(area.shape[0], v + h), margin_x0:margin_x1]
                if strip.size and (strip < 90).mean() >= 0.65:
                    return True
    return False


def _lit_portal(frame, x):
    """已知入口中轴附近，复核暗门扇两侧的灯、上沿亮度突变和脚下光雾。"""
    import cv2
    import numpy as np
    if not 480 <= x <= 1440:
        return None
    b,g,r = cv2.split(frame[:960,x-460:x+460,:3])
    gold = (r>135)&(g>100)&(cv2.subtract(r,b)>38)&(cv2.subtract(g,b)>15)
    if min(gold[95:390,:290].sum(),gold[95:390,630:].sum()) < 350:
        return None
    # 两盏壁灯同高且跨在门两侧。灯距随接近而增大，可估计门心和距离。
    lights = ((r[:420]>204)&(g[:420]>160)&(b[:420]>80)&(r[:420]>b[:420])).astype('uint8')
    lamps = [(int(u+w//2),int(v+h//2)) for u,v,w,h,n in cv2.connectedComponentsWithStats(lights)[2][1:]
             if 16 <= w <= 85 and 9 <= h <= 65 and n >= 145]
    pairs = [((l+rgt)//2,(y+z)//2,rgt-l) for l,y in lamps for rgt,z in lamps
             if 440<=rgt-l<=900 and abs(y-z)<=42 and abs((l+rgt)//2-460)<=80]
    if len(pairs)>1 and all(abs(px-pairs[0][0])<=22 and abs(py-pairs[0][1])<=40
                            for px,py,_ in pairs):
        pairs = [min(pairs,key=lambda p:p[1])]
    if len(pairs)==1:
        cx,cy,span = pairs[0]
        floor = gold[max(460,cy+int(.45*span)):940,cx-115:cx+115]
        dark = g[cy+60:cy+170,cx-40:cx+40]
        if (floor.sum(axis=1)>35).sum()>=12 and (dark<85).mean()>.65:
            return x+cx-460,cy,round(span/3)
    line = g[:450,415:520].mean(axis=1)
    rise = line[125:330]-line[113:318]
    top = int(rise.argmax())+125
    if rise.max()<22 or line[top:top+8].mean()<58 or line[top+50:top+110].mean()>60:
        return None
    rows = np.flatnonzero(gold[515:940,375:590].sum(axis=1)>38)
    if len(rows)<15 or rows[0]+515-top < 300:
        return None
    return x,top,210


def _gold_openings(frame, left, top, right, bottom, min_width, max_width):
    """双开门的门板可能遮住木框。核对金色上沿、暗门洞和同轴的底部光雾。"""
    import cv2
    import numpy as np
    area = frame[top:bottom, left:right, :3]
    if area.size == 0:
        return
    b,g,r = cv2.split(area)
    gold = ((r > 135) & (g > 100) & (cv2.subtract(r,b) > 38)
            & (cv2.subtract(g,b) > 15)).astype('uint8')
    joined = cv2.morphologyEx(gold, cv2.MORPH_CLOSE, np.ones((3, 9), np.uint8))
    _, _, stats, _ = cv2.connectedComponentsWithStats(joined, connectivity=8)
    for x,y,w,h,_ in stats[1:]:
        x,y,w,h = map(int,(x,y,w,h))
        if not min_width <= w <= max_width or not 2 <= h <= .45*w:
            continue
        if gold[y:y+h,x:x+w].any(axis=0).mean() < .70:
            continue
        lo,hi = x+w//6, x+w-w//6
        # 顶沿下方两侧都要有暗部，避免单个角色或灯柱误识别。
        mid = g[y+h:y+h+int(.7*w),lo:hi]
        if len(mid) < .6*w or any((p < 85).mean() < .65 for p in np.array_split(mid, 2, axis=1)):
            continue
        floor = gold[y+int(1.25*w):y+int(3.3*w),lo:hi]
        if len(floor) < 3 or (floor.mean(axis=1) > .34).sum() < max(3, w//30):
            continue
        yield left+x+w//2, top+y, w


def _curtain_under_label(frame, x, y):
    """仓库出口没有连续亮顶沿。核对门底横光带及上方分布在不同高度的光纹。"""
    import cv2
    import numpy as np
    area = frame[y+18:min(950,y+510), x-145:x+145,:3]
    if not area.size:
        return False
    b,g,r = cv2.split(area)
    mask = ((r>145) & (g>110) & (cv2.subtract(r,b)>50) & (cv2.subtract(g,b)>20)).astype('uint8')
    # 红毯延伸到门内时仅门底发光。核对同轴光带、其上暗芯和左右立柱。
    for u,v,w,h,n in cv2.connectedComponentsWithStats(mask)[2][1:]:
        u,v,w,h,n = map(int,(u,v,w,h,n))
        cx = u+w//2
        if not (60<=w<=205 and 8<=h<=.35*w and n>=5*w and 1.8*w<=v<=3.6*w
                and abs(cx-145)<=w*.26 and cx-w//2>=12 and cx+w//2+12<290):
            continue
        core = g[v-int(1.5*w):v-w//4,cx-w//4:cx+w//4]
        sides = [(g[v-w:v,k:k+10]<75).mean() for k in (u-12,u+w+2)]
        core_dark = (core<90).mean()
        if core_dark > .75 and (all(s > .8 for s in sides) or (max(sides) > .85 and core_dark > .85)):
            return True
    # 单侧门板遮住入口时，光幕上下沿和竖边连成一块，核对两端亮带与暗芯。
    glow = ((r>135)&(g>100)&(cv2.subtract(r,b)>38)&(cv2.subtract(g,b)>15)).astype('uint8')
    for u,v,w,h,n in cv2.connectedComponentsWithStats(glow)[2][1:]:
        u,v,w,h,n = map(int,(u,v,w,h,n))
        if not (28 <= w <= 260 and 1.55*w <= h <= 3.8*w and v <= 95
                and abs(u+w//2-145) <= max(24,w*.35) and n >= w*6):
            continue
        strip = glow[v:v+h,u:u+w]
        core = g[v+h//4:v+3*h//4,u+w//5:u+4*w//5]
        if ((core<85).mean()>.70 and all((part.sum(1)>.45*w).sum()>=3
                for part in (strip[:h//5],strip[-h//5:]))):
            return True
    # 仓库远门常有左右两盏灯，门底横带与两边灯分开，门内是暗底多段金纹。
    if 210 <= y <= 370:
        fog = frame[y+18:y+210,x-110:x+110,:3]
        bb,gg,rr = cv2.split(fog)
        warm = ((rr>135)&(gg>100)&(cv2.subtract(rr,bb)>38)&(cv2.subtract(gg,bb)>15)).astype('uint8')
        bars = cv2.morphologyEx(warm,cv2.MORPH_OPEN,np.ones((1,10),np.uint8))
        for u,v,w,h,n in cv2.connectedComponentsWithStats(bars)[2][1:]:
            u,v,w,h,n = map(int,(u,v,w,h,n))
            if not (28 <= w <= 95 and 2 <= h <= 12 and n >= 2*w
                    and 95 <= v <= 165 and abs(u+w//2-110) <= 22):
                continue
            marks = warm[v-80:v-5,u:u+w]
            if (all(.003 <= part.mean() < .35 for part in np.array_split(marks,3))
                    and (gg[v-80:v-5,u:u+w]<90).mean()>.55
                    and warm[v-95:v-45,10:70].sum()>40 and warm[v-95:v-45,155:215].sum()>40):
                return True
    lines = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((1,15),np.uint8))
    for u,v,w,h,n in cv2.connectedComponentsWithStats(lines)[2][1:]:
        u,v,w,h,n = map(int,(u,v,w,h,n))
        if not (28 <= w <= 210 and 3 <= h <= .24*w and n >= w*2
                and abs(u+w//2-145) <= max(18,w*.28) and 1.3*w <= v <= 5.5*w):
            continue
        top = max(0, v-round(w*1.8))
        marks = mask[top:v-5,u:u+w]
        if (all(.012 <= part.mean() <= .4 for part in np.array_split(marks,3))
                and (g[top:v-5,u:u+w] < 95).mean() > .50):
            return True
    return False


def _opening_under_label(frame, x, y):
    return any(abs(cx-x) <= max(22, width//4) and cy-y <= 160
               for cx,cy,width in _gold_openings(frame, x-175, y+16, x+175, 1030, 40, 305))


_DOOR_NAMES = {'战斗':'战斗门', '精英战斗':'精英门', '菁英战斗':'精英门',
               '首领战斗':'首领门', '补给商店':'补给门', '随机事件':'事件门'}


# Normal battle is always preferred. Otherwise preserve the pre-existing
# elite/boss/shop/event order rather than inventing a new route preference.
_DOOR_PRIORITY = ('战斗门', '精英门', '首领门', '补给门', '事件门')
_FIGHT_ICONS = ('战斗门', '精英门')


def _choose_door(groups, *, preferred_kind=None, preferred_x=None):
    candidates = [(kind, x, y) for kind in _DOOR_PRIORITY for x,y in groups[kind]]
    if preferred_x is not None:
        # 后退重找时不能降级成首次选门，包括只读到一扇别的门时。
        near = [p for p in candidates if abs(p[1]-preferred_x) <= 220]
        if len(near) != 1 or preferred_kind not in (None, '光幕', near[0][0]):
            return None
        return near[0]
    if not candidates:
        return None
    return min(candidates, key=lambda p: (_DOOR_PRIORITY.index(p[0]), abs(p[1]-960), p[1], p[2]))


def _marker(frame, x, y, kind):
    # 钩索菱形可能完全盖住双剑。门名或已锁定的文字模板仍在时，
    # 允许下方同轴的门楣、暗芯和门槛光雾复核；钩索本身不提供通行依据。
    if kind in _FIGHT_ICONS and _battle_marker(frame, x, y):
        return True
    if kind == '补给门' and _supply_marker(frame, x, y):
        return True
    # 电话旁角色可能挡住一半门槛。首领冠徽也有红白配色，须同时有同轴发光入口。
    if kind == '首领门' and _battle_marker(frame,x,y) and _lit_portal(frame,x):
        return True
    if kind == '事件门' and _event_marker(frame, x, y):
        return True
    return _opening_under_label(frame, x, y) or _curtain_under_label(frame,x,y)


# 主裁区从 320 开始，左侧补读从 240 开始。跟踪须接受补读到的同一门。
MIN_LABEL_X = 300


def _lateral_thresholds(frame):
    """检测偏移到画面左右两侧、未跨入中央常规检测区的完整强金光门洞。"""
    import cv2
    import numpy as np
    if getattr(frame, 'shape', ())[:2] != (1080, 1920):
        return ()
    hits = []
    for side, view in (('left_small', frame), ('right_small', frame[:, ::-1])):
        b, g, r = cv2.split(view[540:940, :660, :3].astype(np.int16))
        sgold = ((r > 155) & (g > 110) & (r - b > 65) & (g - b > 28)).astype('uint8')
        local = []
        for x, y, w, h, area in cv2.connectedComponentsWithStats(sgold)[2][1:]:
            x, y, w, h, area = map(int, (x, y, w, h, area))
            t = 540 + y
            bot = t + h
            cx = x + w // 2
            if not (x >= 10 and 160 <= w <= 420 and 90 <= h <= 300 and t <= 700
                    and area >= 10000 and area >= w * h * 0.25):
                continue
            upper = view[max(340, t - 180):max(341, t - 10), max(0, cx - 60):min(660, cx + 60), 1]
            if upper.size < 1000 or (upper < 85).mean() < 0.85:
                continue
            below = view[bot + 10:min(1040, bot + 50), max(0, x):min(660, x + w), 1]
            if below.size >= 200 and (below < 105).mean() < 0.70:
                continue
            outer_l = view[360:min(t, 760), max(0, x - 65):max(0, x - 5), 1]
            outer_r = view[360:min(t, 760), min(660, x + w + 5):min(660, x + w + 65), 1]
            if outer_l.size < 400 or outer_r.size < 400:
                continue
            if (outer_l < 85).mean() < 0.75 or (outer_r < 85).mean() < 0.75:
                continue
            real_cx = cx if side == 'left_small' else 1920 - cx
            local.append((real_cx, max(610, t), min(380, max(210, w)), area))
        if local:
            if max(p[0] for p in local) - min(p[0] for p in local) > 90:
                return None
            best_local = max(local, key=lambda p: (p[3], p[2]))
            hits.append((side, best_local[:3]))
    return hits


def displaced_exit_side(frame):
    """退后仍贴在门侧时，用斜向金边和门底亮带提供转头方向，不授权前进。"""
    import cv2
    import numpy as np
    if getattr(frame, 'shape', ())[:2] != (1080, 1920):
        return None
    sides = []
    for side, view in (('left_small', frame), ('right_small', frame[:, ::-1])):
        b,g,r = cv2.split(view[340:940, :660, :3].astype(np.int16))
        warm = ((r>95)&(g>64)&(r-b>36)&(g-b>12)).astype('uint8')
        bright = (r>135)&(g>100)&(r-b>38)&(g-b>15)
        joined = cv2.morphologyEx(warm,cv2.MORPH_CLOSE,np.ones((13,7),np.uint8))
        edges = [(int(x),int(y),int(w),int(h)) for x,y,w,h,n in
                 cv2.connectedComponentsWithStats(joined)[2][1:]
                 if 120 <= x <= 480 and 5 <= w <= 65 and h >= max(140, 3*w) and n >= 600]
        for x,y,w,h in edges:
            if y > 75 or (g[y:y+h,x-60:x-10]<80).mean() < .75:
                continue
            for u,v,width,height in edges:
                if not (y+h-30 <= v <= y+h+65 and 12 <= u-x <= 95
                        and 340 <= v+height <= 510):
                    continue
                base = bright[v+height-15:v+height+110,u-25:u+115]
                if (bright[v:v+height,u:u+width].sum() >= 300
                        and (base.sum(axis=1) >= 22).sum() >= 14):
                    sides.append(side)
    lateral = _lateral_thresholds(frame)
    if len(sides) == 1:
        if lateral is None or (len(lateral) == 1 and lateral[0][0] != sides[0]) or len(lateral) > 1:
            return None
        return sides[0]
    if sides:
        return None
    return lateral[0][0] if lateral and len(lateral) == 1 else None


def left_curtain(frame):
    """只提供一次左转复核线索，不推断门型，也不授权行走。"""
    import cv2
    import numpy as np
    if getattr(frame, 'shape', ())[:2] != (1080, 1920):
        return None
    b,g,r = cv2.split(frame[330:580,180:650,:3])
    mask = ((r>145) & (g>110) & (cv2.subtract(r,b)>50) & (cv2.subtract(g,b)>20)).astype('uint8')
    lines = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((1,15),np.uint8))
    found = []
    for u,v,w,h,n in cv2.connectedComponentsWithStats(lines)[2][1:]:
        u,v,w,h,n = map(int,(u,v,w,h,n))
        if not (45 <= w <= 115 and 3 <= h <= .24*w and n >= w*2 and v >= 1.35*w):
            continue
        top = v-round(1.35*w)
        marks = mask[top:v-5,u:u+w]
        if (all(.012 <= part.mean() <= .4 for part in np.array_split(marks,3))
                and (g[top:v-5,u:u+w] < 95).mean() > .65):
            found.append((180+u+w//2,330+v))
    # 任务栏下缘可能只露出门楣、暗芯和门底。复用完整门洞校验，排除单条地板反光。
    openings = [(x,y) for x,y,w in _gold_openings(frame, 0, 330, 630, 690, 75, 200)
                if 120 <= x <= 410 and y <= 415]
    if len(openings) == 1 and all(abs(px-openings[0][0]) <= 45 for px,_ in found):
        return openings[0]
    if openings:
        return None
    if len(found) == 1 and 260 <= found[0][0] <= 410:
        return found[0]
    return None


def _read_doors(frame, task, left, top, right, groups, *, near=False, seen=None):
    boxes = task.ocr(frame=frame[:, :, :3], x=left/1920, y=top/1080,
                     to_x=right/1920, to_y=(230 if near else 500)/1080, threshold=.80)
    for word in boxes or ():
        name = getattr(word, 'name', None)
        if not isinstance(name, str):
            continue
        name = ''.join(normalize('NFKC', name).split())
        if name not in _DOOR_NAMES:
            continue
        values = tuple(getattr(word, key, None) for key in ('x','y','width','height'))
        if any(not isinstance(value, (int,float)) or not isfinite(value) for value in values):
            continue
        center = word.center()[0]
        label_y = word.y
        if not (20 <= word.width <= 130 and 10 <= word.height <= 75
                and max(MIN_LABEL_X,left+45) <= center <= min(1780, right-45) and (65 if near else 145) <= label_y <= 485):
            continue
        if near and label_y >= 170:
            continue
        kind = _DOOR_NAMES[name]
        if seen is not None:
            seen.add((kind, center, label_y))
        if not _marker(frame, center, label_y, kind):
            continue
        positions = groups[kind]
        if not any(abs(center-u) <= 12 and abs(label_y-v) <= 15 for u,v in positions):
            positions.append((center,label_y))


def door_action(frame, task, *, verified_prompt=False, track=None):
    """先核对门标；多门时选可区分的目标，直到确认换房才解锁。"""
    if frame is None or frame.shape[:2] != (1080, 1920):
        return None
    if not verified_prompt and not room_prompt(frame, task):
        return None
    # 已锁定入口后只复核同一光幕，避免门标重读干扰最后几步。
    light_checked = False
    if (track is not None and track.compensate and track.close_approach and track.portal and track.kind == '光幕'
            and not track.prompt_missing and not track.block_search):
        light_checked = True
        action = track.follow_portal(frame)
        if action:
            track.door_counts = track.other_counts = (0,0)
            track.door_stage = '光幕连续跟踪'
            return action
    groups = {kind: [] for kind in _DOOR_PRIORITY}
    seen = set()
    picking = track is None or not track.kind or track.review_choice

    def read(left,top,right,**kw):
        _read_doors(frame, task, left, top, right, groups, seen=seen, **kw)

    def needs_more():
        if track is not None and track.recovering_lock:
            return True
        if picking:
            return not groups['战斗门']
        return not any(abs(x-track.x) <= 80 and abs(y-track.y) <= 55
                       for x,y in groups.get(track.kind, ()))

    read(320, 140, 1880)
    if needs_more():
        read(350, 120, 1550)
    if needs_more():
        read(320, 65, 1880, near=True)
    if needs_more() and (picking or (not track.close_approach and track.x < 400)):
        # Even if a central boss/shop/elite/event is already readable, check
        # the left HUD edge before treating it as the only confirmed route.
        read(240, 140, 620)
    if track is not None and track.in_shop_room:
        # A merchant may carry the same label as a real shop door.
        groups['补给门'] = [(x,y) for x,y in groups['补给门'] if _supply_marker(frame,x,y)]
        seen = {p for p in seen if p[0] != '补给门' or (p[1],p[2]) in groups['补给门']}
    if track is not None:
        track.block_search = False
        track.door_counts = len(groups['战斗门']) + len(groups['精英门']), len(groups['补给门'])
        track.other_counts = len(groups['首领门']), len(groups['事件门'])
        track.door_stage = '未识别到经图标核对的门'
    # 重叠裁区对同一个标记读出了不同门型，禁止转向、扫视和移动。
    if any(abs(x-u) <= 24 and abs(y-v) <= 20
           for k, points in groups.items() for x,y in points
           for other, rivals in groups.items() if other != k for u,v in rivals):
        if track is not None:
            track.block_search = True
            track.door_stage = '同一门标类型冲突'
        return None
    # A separately located readable door name without matching visual
    # evidence is not a proven exit, but neither is the other door proven
    # unique. Re-read before committing to a non-normal route or bare glow.
    unresolved = {k for k,x,y in seen
                  if not any(abs(x-u) <= 36 and abs(y-v) <= 25 for u,v in groups[k])}
    use_memory = track is not None and track.recovering_lock and not track.review_choice
    preferred_kind = track.last_seen_kind if use_memory else None
    preferred_x = track.last_seen_x if use_memory else None
    choice = _choose_door(groups, preferred_kind=preferred_kind, preferred_x=preferred_x)
    if use_memory and choice is None and (seen or any(groups.values())):
        track.block_search = True
        track.door_stage = '退后未确认原门，拒绝改选其他门'
        return None
    if (picking and unresolved and not groups['战斗门'] and
            (choice is None or any(_DOOR_PRIORITY.index(k) <= _DOOR_PRIORITY.index(choice[0])
                                   for k in unresolved))):
        if track is not None:
            track.block_search = True
            detail = '、'.join(
                f'{k}@({x},{y})' for k, x, y in sorted(seen)
                if not any(abs(x-u) <= 36 and abs(y-v) <= 25 for u, v in groups[k])
            )
            track.door_stage = f'候选门标未复核（{detail}），等待重读' if detail else '候选门标未复核，等待重读'
        return None

    # The outer flow checks two frames before sending input. On that second
    # frame, let a newly confirmed normal fight supersede a tentative route;
    # never switch to a different door once movement has been confirmed.
    prefer_normal = (track is not None and track.review_choice and bool(groups['战斗门']))
    if prefer_normal:
        track.close_approach = False
    if track is not None and track.kind and not prefer_normal:
        if track.portal and track.close_approach:
            # 门槛坐标不能作为文字模板坐标，也不能凭新出现的其他门解锁。
            track.block_search = any(groups.values())
            track.door_stage = '近门等待门洞复核'
            if (sum(map(len,groups.values())) == 1 and groups.get(track.kind)
                    and not track.prompt_missing and track.compensate):
                lx,ly = groups[track.kind][0]
                # 横移后门标可能移出旧窗口，必须与本帧门槛相互印证。
                shifted = track.side_steps > 0 and not unresolved
                if ly <= 215 and abs(lx-track.portal[0]) <= (150 if shifted else 95):
                    track.door_stage = '同轴门标复核门洞'
                    follow = track.follow_portal(frame, marker_x=lx) if shifted else track.follow_portal(frame)
                    if follow:
                        track.review_choice = False
                        track.block_search = False
                        return follow
                    if shifted:
                        track.door_stage = f'横移复核失败，门标x={lx}，原门洞x={track.portal[0]}，{track.reason}'
                        return None
                    if (not track.side_steps and abs(lx-track.portal[0]) <= 95
                            and track.reason == '近门不再可见'):
                        track.portal = None
                        track.portal_until = 0.
                        track.close_approach = False
                        track.block_search = False
                        track.lock(frame, lx, ly, track.kind)
                        track.door_stage = '门洞消失，回退门标跟踪'
                        return track.direction()
                    return follow
                track.door_stage = f'门标超出近门范围，门标=({lx},{ly})，原门洞x={track.portal[0]}'
            if (track.kind == '光幕' and track.compensate and not track.prompt_missing
                    and not track.side_steps):
                if not light_checked:
                    follow = track.follow_portal(frame)
                    if follow:
                        track.door_counts = track.other_counts = (0, 0)
                        track.door_stage = '光幕连续跟踪'
                        return follow
                if track.reason == '光幕偏离原锁定门' or (
                        track.reason == '近门不再可见' and track.checked_side
                        and (sum(map(len, groups.values())) == 1
                             or find_near_portal(frame, threshold=True) is not None)):
                    if sum(map(len, groups.values())) == 1 and not unresolved:
                        k, (lx, ly) = next((k, pts[0]) for k, pts in groups.items() if pts)
                        track.portal = None
                        track.portal_until = 0.
                        track.close_approach = False
                        track.block_search = False
                        track.lock(frame, lx, ly, k)
                        track.door_stage = '光幕转向后重锁门标'
                        return track.direction()
                    if not any(groups.values()) and find_near_portal(frame, threshold=True) is not None:
                        snap = (track.portal, track.portal_until, track.close_approach,
                                track.block_search, track.door_stage)
                        track.portal = None
                        track.portal_until = 0.
                        track.close_approach = False
                        track.block_search = False
                        resumed = track.resume_threshold(frame, task)
                        if resumed:
                            return resumed
                        (track.portal, track.portal_until, track.close_approach,
                         track.block_search, track.door_stage) = snap
            return None
        positions = groups.get(track.kind, ())
        x_reach = 95 if track.close_approach else 80
        y_up = 115 if track.close_approach else 55
        nearby = [q for q in positions
                  if abs(q[0]-track.x) <= x_reach and track.y-y_up <= q[1] <= track.y+55]
        if len(nearby) != 1:
            # 贴门前进时门标常骤升超出旧 y-55 局部窗；唯一同轴近门标可直接试接力门洞，不误置 block_search。
            if (track.close_approach and track.compensate and not track.prompt_missing
                    and len(positions) == 1 and sum(map(len, groups.values())) == 1
                    and positions[0][1] <= 165 and abs(positions[0][0]-track.x) <= 105):
                track.door_stage = '同轴门标复核门洞'
                follow = track.follow_portal(frame)
                if follow:
                    track.review_choice = False
                    return follow
                track.block_search = False
                return None
            any_door = any(groups.values())
            track.block_search = any_door
            track.door_stage = ('原锁定门附近有多个候选' if len(nearby) > 1 else
                                '只看到其他门，原锁定门不在局部' if any_door else '原锁定门未被识别')
            if (not any_door and track.kind in _FIGHT_ICONS and track.template_reads < 2
                    and not track.portal):
                track.template_reads += 1
                recovered = track.follow(frame)
                if recovered:
                    track.block_search = True
                    track.door_stage = '局部补读找回同门'
                    # 模板单独补回中线时继续等文字，不能从静止开始按 W。
                    return recovered if recovered[1].endswith('_small') else None
            return None
        # 用已锁定的门标模板确认同一对象，不能只靠另一次 OCR 坐标。
        previous = track.x, track.y, track.scale
        follow = track.follow(frame)
        if follow and max(abs(track.x-nearby[0][0]), abs(track.y-nearby[0][1])) <= (45 if track.close_approach else 30):
            track.template_reads = 0
            track.door_stage = '同一门已续跟'
            track.review_choice = False
            return follow
        track.x, track.y, track.scale = previous
        # 近门时门标可能被顶边裁半或被角色帽檐压住，若仍为唯一同轴门标则尝试用门槛光雾接力续跟。
        if (track.compensate and not track.prompt_missing and sum(map(len, groups.values())) == 1
                and (track.close_approach or nearby[0][1] <= 165)):
            portal_follow = track.follow_portal(frame)
            if portal_follow:
                track.template_reads = 0
                track.door_stage = '同轴门标复核门洞'
                track.review_choice = False
                return portal_follow
            track.block_search = False
            track.door_stage = track.reason or '近门等待门洞复核'
            return None
        track.door_stage = track.reason or 'OCR 与原门跟踪位置不一致'
        track.block_search = True
        return None
    # 同类双门按距中线、横坐标稳定排序，锁定后不随 OCR 返回顺序切换。
    if choice is None:
        if (track is not None and track.compensate and not track.prompt_missing
                and not track.block_search):
            if track.recovering_lock and track.last_seen_x is not None:
                portal = find_near_portal(frame, threshold=True)
                if portal and abs(portal[0]-track.last_seen_x) <= 220:
                    snapshot = track.kind, track.x, track.y, track.portal, track.close_approach, track.recovering_lock
                    track.kind = track.last_seen_kind or '光幕'
                    track.x, track.y = portal[:2]
                    track.portal = portal
                    track.close_approach = True
                    track.recovering_lock = False
                    follow = track.follow_portal(frame)
                    if follow:
                        track.door_stage = '脱遮后重见原门洞'
                        return follow
                    track.kind, track.x, track.y, track.portal, track.close_approach, track.recovering_lock = snapshot
                    return None
                if not (portal and not (seen or any(groups.values())) and track.checked_side):
                    return None
            return track.resume_threshold(frame, task)
        return None
    kind, x, y = choice
    if track is not None:
        was_recovering = track.recovering_lock
        track.lock(frame, x, y, kind)
        track.recovering_lock = False
        track.review_choice = not was_recovering and kind != '战斗门'
        if (track.compensate and not track.prompt_missing and y <= 165
                and not unresolved and sum(map(len,groups.values())) == 1):
            portal = find_near_portal(frame, threshold=True)
            if not portal:
                portal = _lit_portal(frame,x)
            if portal and abs(portal[0]-x) <= 80:
                track.close_approach = True
                track.door_stage = '同轴门标复核门洞'
                return track.follow_portal(frame)
        track.door_stage = '脱遮后重锁原门标' if was_recovering else '首次锁定门标'
    return track.direction() if track is not None else _direction(x, kind)


def _direction(x, kind):
    offset = x-960
    # 门已靠近时也只微调，不因一次 OCR 偏差大幅甩过头。
    if abs(offset) <= 90:
        return '靠近'+kind, 'w'
    side = 'left' if offset < 0 else 'right'
    return '对准'+kind, side+'_small' if abs(offset) <= 300 else side


def aim_x_for(y, *, portal_width=0):
    """右越肩视角+左开实体门板补偿：越近越要把门标/光幕拉到人物正前方（屏幕偏左），避免撞左门板。"""
    if isinstance(portal_width, (int, float)) and not isinstance(portal_width, bool) and portal_width > 0:
        shift = min(210, max(100, round(portal_width * 0.65)))
        return 960 - shift
    if not isinstance(y, (int, float)) or isinstance(y, bool):
        return 932
    t = max(0.0, min(1.0, (280 - y) / 200.0))
    # 第 2 房起步目标原为 880，抵门时门洞只在 669。向画面中心收 32px。
    return round(932 - t * 140)


def _floor_portals(frame, *, after_side=False):
    """不依赖房型的近景金色光幕。先跨越头发、衣摆造成的窄间断，再核对暗门洞和地面。"""
    import cv2
    import numpy as np
    b,g,r = cv2.split(frame[420:950,320:1560,:3])
    gold = ((r>135)&(g>100)&(cv2.subtract(r,b)>38)&(cv2.subtract(g,b)>15)).astype('uint8')
    joined = cv2.morphologyEx(gold,cv2.MORPH_CLOSE,np.ones((5,91),np.uint8))
    for u,v,w,h,n in cv2.connectedComponentsWithStats(joined)[2][1:]:
        u,v,w,h,n = map(int,(u,v,w,h,n))
        if not (125 <= w <= 395 and 35 <= h <= 155 and w >= 1.65*h and n>=4200):
            continue
        x,y = 320+u+w//2,420+v
        raw = gold[v:v+h,u:u+w]
        # 棋盘地砖也有暖色反光，必须有成片饱和金光才能作为独立门槛。
        strong = cv2.subtract(r[v:v+h,u:u+w],b[v:v+h,u:u+w]) > 75
        if (strong & (raw>0)).sum() < 850:
            continue
        if raw.sum()<2800 or (raw.sum(axis=1)>w*.28).sum()<18:
            continue
        dark = (frame[y-305:y-160,x-60:x+60,1]<85).mean()>.66
        if after_side and 490 <= y <= 630:
            # 远侧门槛上方可能叠有门标和 HUD，改用 HUD 下方的暗门洞和连续竖边。
            wall = frame[345:y-8, x-60:x+60, 1]
            def has_edge(cx):
                edge = frame[345:y-8,cx-48:cx+48,1].astype(np.int16)
                return (np.abs(edge[:,4:] - edge[:,:-4]) > 14).mean(axis=0).max() >= .52
            dark = ((wall < 100).mean() >= .60
                    and any(has_edge(cx) for cx in (320+u,320+u+w)))
        if (dark
                and (frame[y+h+8:y+h+50,x-w//2-45:x+w//2+45,1]<100).mean()>.55
                and all((frame[y-150:y,l:l+30,1]<95).mean()>.6
                        for l in (320+u-35,320+u+w+5))):
            yield x,max(610,y),max(210,w)


def _panel_openings(frame):
    """双开门上沿与流光相连时，用水平开运算分离门楣，复核竖边及脚下光雾。"""
    import cv2
    import numpy as np
    b,g,r = cv2.split(frame[:950,320:1480,:3])
    gold = ((r>135) & (g>100) & (cv2.subtract(r,b)>38) & (cv2.subtract(g,b)>15)).astype('uint8')
    lintels = cv2.morphologyEx(gold[:330],cv2.MORPH_OPEN,np.ones((1,15),np.uint8))
    for x,y,w,h,n in cv2.connectedComponentsWithStats(lintels)[2][1:]:
        x,y,w,h,n = map(int,(x,y,w,h,n))
        if not (160 <= w <= 450 and 3 <= h <= .32*w and n >= 4*w and x>=45 and x+w+45<1160):
            continue
        bottom = y+h
        wall = g[bottom:bottom+130,x+25:x+w-25]
        if (wall<85).mean()<.67:
            continue
        if not any(gold[bottom:bottom+230,u-42:u+42].any(axis=1).mean()>.65 for u in (x,x+w)):
            continue
        floor = gold[610:910,x-30:x+w+30]
        rows = np.flatnonzero(floor.sum(axis=1) >= 32)
        if len(rows)>=30 and floor.sum()>=3000:
            yield 320+x+w//2, 610+int(rows[0]), max(210,w)


def _threshold_openings(frame, *, floor_only=False):
    """门楣被遮住时，用一侧金边、门槛光雾和两扇暗门板交叉定位。返回门槛的 y。"""
    import cv2
    import numpy as np

    if not floor_only:
        panels = list(_panel_openings(frame))
        if panels:
            yield from panels
            return
    floor_glows = []
    fragments = []
    strong_fragments = []
    split_glows = []
    slits = []
    tall_edges = []

    def regions(top, bottom, floor):
        b, g, r = cv2.split(frame[top:bottom, 320:1540, :3].astype(np.int16))
        red, green, rb, gb = (155,110,65,28) if floor else (110,76,48,19)
        mask = (r > red) & (g > green) & (r-b > rb) & (g-b > gb)
        for x, y, w, h, area in cv2.connectedComponentsWithStats(mask.astype('uint8'))[2][1:]:
            if floor:
                if (72 <= w <= 260 and 75 <= h <= 250 and .45*h <= w <= 2.3*h
                        and area >= 4400 and area >= w*h*.40):
                    # 贴门后竖边常被人物完全挡住。金光必须集中在下方，
                    # 两侧都是暗部，且上方不是一整面同色地板。
                    l, t, width, height = int(x)+320, int(y)+top, int(w), int(h)
                    rgt = l+width
                    sides = (frame[t:t+height, start:start+45, 1] for start in (l-50,rgt+5))
                    if (all((s < 75).mean() >= .55 for s in sides)
                            and frame[t-65:t-5,l:rgt,1].mean() < 105):
                        floor_glows.append((l+width//2, t, max(210, min(380, 2*width))))
                # 双开门右半侧光幕被手臂切断时，不能拿剩余亮块的中心当门心。
                # 保留候选，待同帧另一侧缝隙和门板竖沿共同验证。
                if 55 <= w <= 155 and 80 <= h <= 210 and area >= max(3000, w*h*.38):
                    split_glows.append((int(x)+320, int(y)+top, int(w), int(h)))
                if 8 <= w <= 32 and 18 <= h <= 110 and area >= max(165, w*h*.35):
                    slits.append((int(x+w//2)+320, int(y)+top))
                if 8 <= w <= 55 and 25 <= h <= 110 and area >= 165 and area >= w*h*.24:
                    fragments.append((int(x+w//2)+320, int(y)+top))
                    if area >= 500:
                        strong_fragments.append((int(x+w//2)+320, int(y)+top))
                if not (25 <= w <= 430 and h >= (35 if w >= 120 else 65) and area >= 1800 and area >= w*h*.24):
                    continue
            else:
                if h >= 185 and 3 <= w <= 48 and h >= 5*w and area >= 600:
                    tall_edges.append(int(x+w//2)+320)
                if not (h >= 85 and 2 <= w <= 32 and h >= 4*w and area >= 175):
                    continue
            yield int(x)+320, int(y)+top, int(w)

    lights = list(regions(610, 980, True))
    # 补给房出口为单扇木门，横向光带较扁。整条光带可见时直接使用两端中点。
    for left,top,width in lights:
        if not 120 <= width <= 350 or not 610 <= top <= 830:
            continue
        center = left+width//2
        b,g,r = cv2.split(frame[top:top+65,left:left+width,:3].astype(np.int16))
        band = (r>155)&(g>110)&(r-b>65)&(g-b>28)
        if ((band.sum(axis=1)>.55*width).sum() >= 15
                and (frame[260:440,center-60:center+60,1]<75).mean()>.75
                and all((frame[375:top,u:u+38,1]<80).mean()>.70 for u in (left-40,left+width))
                and (frame[top+88:top+115,left:left+width,1]<95).mean()>.70):
            floor_glows.append((center,top,max(width,210)))
    for left, top, width, height in split_glows:
        right = left + width
        gaps = [(x,y) for x,y in slits if 45 <= left-x <= 115
                and 115 <= right-x <= 220 and abs(y-top) <= 55]
        if len(gaps) != 1:
            continue
        if right-gaps[0][0] < 135 and height < max(120, 1.6*width):
            continue
        # 内沿须自上而下连续且右侧为暗门板，排除地面反光和单点特效。
        panel = frame[370:top, right+15:right+80, 1]
        edge = frame[370:top, right-10:right+45, 1].astype(np.int16)
        if ((panel < 65).mean() < .8 or frame[top-65:top-5,left:right,1].mean() >= 105
                or (np.abs(edge[:,4:] - edge[:,:-4]) > 14).mean(axis=0).max() < .55):
            continue
        # 左缝为可见下界，右沿为上界。仅使用可见通道的中点，不外推被遮挡的边。
        center = (gaps[0][0]+right)//2
        floor_glows = [p for p in floor_glows if p[0] != left+width//2]
        floor_glows.append((center, top, 210))
    if floor_only:
        yield from floor_glows
        return
    if not lights and len(fragments) < 2:
        return
    edges = list(regions(336, 610, False))

    def dark_panels(left, right, y):
        # 门槛下的亮地面不属于门板。人物衣摆也会遮挡门板下段。
        return all((frame[445:min(y,805), start:start+50, 1] < 65).mean() >= .55
                   for start in (left-65, right+5))

    if not lights:
        # 近距离人物遮住了大部分门槛。只有一条长金边及门内两处独立光斑
        # 同时成立才估计中心，避免单个特效被当作出口。
        found_edge_pair = False
        for edge in tall_edges:
            local = [(x,y) for x,y in fragments if 35 <= abs(x-edge) <= 235]
            if len(local) != 2:
                continue
            (a, y), (b, z) = sorted(local)
            if not (45 <= b-a <= 135 and abs(y-z) <= 65 and (a-edge)*(b-edge) > 0):
                continue
            center = (a+b)//2
            width = 2*abs(center-edge)
            if 170 <= width <= 340 and dark_panels(center-width//2, center+width//2, min(y,z)):
                found_edge_pair = True
                yield center, min(y,z), width
        # 贴在玻璃格双开门前时，门板与人物将底光切为两道高饱和竖缝且顶部金边常不可见。
        # 严格校验：恰好两块强金光竖缝 + 避开顶栏的暗门洞 + 至少一侧暗门扇与强竖直门框边。
        if not found_edge_pair and len(strong_fragments) == 2:
            (a, y1), (b, y2) = sorted(strong_fragments)
            top = min(y1, y2)
            if 45 <= b-a <= 135 and abs(y1-y2) <= 75 and top > 480:
                upper = frame[max(380, top-240):top, max(0, a-10):min(1920, b+10), 1]
                if upper.size and (upper < 85).mean() >= .72:
                    def _has_jamb_side(p_lo, p_hi, e_lo, e_hi):
                        panel = frame[445:min(top, 805), max(0, p_lo):min(1920, p_hi), 1]
                        edge = frame[400:min(top+60, 780), max(0, e_lo):min(1920, e_hi), 1].astype(np.int16)
                        if panel.shape[0] < 120 or panel.shape[1] < 50 or (panel < 75).mean() < .75:
                            return False
                        if edge.shape[0] < 150 or edge.shape[1] < 80:
                            return False
                        return float((np.abs(edge[:, 4:] - edge[:, :-4]) > 18).mean(axis=0).max()) >= .60
                    if (_has_jamb_side(b+15, b+85, b+15, b+240)
                            or _has_jamb_side(a-85, a-15, a-240, a-15)):
                        yield (a+b)//2, top, 210
        return

    yield from floor_glows
    if not floor_glows and not any(sh >= 1.2 * sw for _, _, sw, sh in split_glows):
        # 角色压住单侧光雾时，另一侧仍露出成片强金光（可能跨过 y=610 线）。
        # 严格校验：强金光面积 >=2500 + 光块上方暗门洞 + 下方暗地面 + 外侧暗墙垛 + 锐利门框竖沿。
        sb, sg, sr = cv2.split(frame[540:920, 420:1480, :3].astype(np.int16))
        sgold = ((sr > 155) & (sg > 110) & (sr - sb > 65) & (sg - sb > 28)).astype('uint8')
        for sx, sy, sw, sh, sa in cv2.connectedComponentsWithStats(sgold)[2][1:]:
            sx, sy, sw, sh, sa = map(int, (sx, sy, sw, sh, sa))
            if not (65 <= sw <= 155 and 65 <= sh <= 200 and sa >= 2500):
                continue
            l, t = 420 + sx, 540 + sy
            rgt, bot = l + sw, t + sh
            if bot + 40 >= 1060 or t < 550:
                continue
            if (frame[max(380, t-180):t-5, l:rgt, 1] < 95).mean() < .80:
                continue
            if (frame[bot+5:bot+40, l:rgt, 1] < 95).mean() < .75:
                continue
            for side_sign, p_lo, p_hi, e_lo, e_hi in (
                (1, rgt+4, rgt+70, rgt-20, rgt+35),
                (-1, l-70, l-4, l-35, l+20),
            ):
                if p_lo < 0 or p_hi > 1920 or e_lo < 0 or e_hi > 1920:
                    continue
                panel = frame[400:bot, p_lo:p_hi, 1]
                edge = frame[370:min(bot, 760), e_lo:e_hi, 1].astype(np.int16)
                if panel.size < 2000 or edge.shape[0] < 160 or edge.shape[1] < 30:
                    continue
                if ((panel < 75).mean() >= .78
                        and float((np.abs(edge[:, 4:] - edge[:, :-4]) > 14).mean(axis=0).max()) >= .60):
                    cx = rgt - 68 if side_sign == 1 else l + 68
                    yield cx, max(610, t), 210
                    break
    for x, _, w in edges:
        edge = x + w//2
        for a, y, size in lights:
            # 整块光雾已足够宽时，不拿远处壁灯的细反光去外推门宽。
            if size >= 140 and max(a-edge, edge-(a+size)) > 110:
                continue
            # 人物可能将光雾分成两块。取远离可见金边的那一端。
            for left, right in ((edge, a+size), (a, edge)):
                width = right-left
                if not (170 <= width <= 460 and left-25 <= a and a+size <= right+25):
                    continue
                if not dark_panels(left, right, y):
                    continue
                yield (left+right)//2, y, width


def portal_aim(portal, *, compensate=True):
    # 已看到脚下门槛时人物位于画面左侧。避免按远处门楣的宽度将镜头拉过头。
    if compensate and portal[1] < 330 and portal[2] <= 300:
        return aim_x_for(65)
    return 720 if portal[1] >= 610 else aim_x_for(None, portal_width=portal[2])


def _occluded_threshold(frame):
    """横移后人物挡住门心时，用近门金色竖边、对侧门框与残留底光交叉定位。"""
    import cv2
    import numpy as np
    area = frame[340:870,300:1320,:3]
    b,g,r = cv2.split(area)
    gold = ((r>155)&(g>110)&(cv2.subtract(r,b)>65)&(cv2.subtract(g,b)>28))
    patches = [(int(x+w//2),int(y+h//2)) for x,y,w,h,n in
               cv2.connectedComponentsWithStats(gold.astype('uint8'))[2][1:]
               if 250 <= y <= 460 and 25 <= w <= 125 and 26 <= h <= 135 and n >= 850]
    if not patches:
        return None
    lines = cv2.createLineSegmentDetector().detect(g)[0]
    if lines is None:
        return None
    warm = (r>90)&(g>60)&(cv2.subtract(r,b)>32)&(cv2.subtract(g,b)>12)
    edges = []
    for x,y,u,v in lines.reshape(-1,4):
        if v < y:
            x,y,u,v = u,v,x,y
        if y > 105 or v-y < 160 or abs(u-x) > .18*(v-y) or min(x,u)<16 or max(x,u)>1003:
            continue
        rows = np.arange(int(y)+1,int(v))
        cols = np.rint(x+(u-x)*(rows-y)/(v-y)).astype(int)
        for sign in (-1,1):
            dark = g[rows,cols-6*sign]
            light = g[rows,cols+4*sign]
            if ((dark<65)&(light.astype(int)-dark>22)).mean() < .65:
                continue
            lit = np.any([warm[rows,cols+k*sign] for k in (2,3,4,5)],axis=0).mean() >= .55
            edges.append((float(u),float(v),float((u-x)/(v-y)),lit))
    candidates = []
    for px,py in patches:
        for u,v,slope,lit in edges:
            if not lit or not -35 <= py-v <= 140:
                continue
            a = u+(py-v)*slope
            if abs(px-a)>85:
                continue
            for t,z,other_slope,_ in edges:
                if abs(z-py)>70 or abs(slope-other_slope)>.14:
                    continue
                b_edge = t+(py-z)*other_slope
                width = abs(b_edge-a)
                if 175 <= width <= 365 and min(a,b_edge)-10 <= px <= max(a,b_edge)+10:
                    candidates.append((300+round((a+b_edge)/2),340+py,round(width)))
    if not candidates or max(p[0] for p in candidates)-min(p[0] for p in candidates)>45:
        return None
    return min(candidates,key=lambda p:p[2])


def find_near_portal(frame, *, threshold=False, after_side=False):
    """门标飞出顶边时的近门金色光幕严格检测：需同时具备亮顶沿、暗门洞、双侧木框及底部金色光雾。"""
    if frame is None or frame.shape[:2] != (1080, 1920):
        return None
    best = None
    for cx in range(520, 1481, 80):
        for top in (70, 120, 180, 240, 300):
            portal = _portal(frame, cx, top)
            if not portal:
                continue
            px, py, pw = portal
            if pw < 190:
                continue
            y1 = min(1000, py + round(pw * 1.2))
            y2 = min(1020, py + round(pw * 2.7))
            x1 = max(0, px - pw // 2 + 20)
            x2 = min(1920, px + pw // 2 - 20)
            if y2 <= y1 + 20 or x2 <= x1 + 40:
                continue
            sub = frame[y1:y2, x1:x2, :3].astype('int16')
            b, g, r = sub[:, :, 0], sub[:, :, 1], sub[:, :, 2]
            fog = ((r > 135) & (g > 105) & (r - b > 38) & (g - b > 18)).sum()
            if fog / max(1, sub.shape[0] * sub.shape[1]) >= 0.08:
                if best is not None and abs(px - best[0]) > 90:
                    return None  # 两扇不同的光幕，不能只凭宽度选门
                if best is None or pw > best[2]:
                    best = portal
    # 双开门的深色门板缺少连续棕色边线，改由上沿和门底光雾交叉定位。
    for candidate in _gold_openings(frame, 320, 12, 1680, 1020, 170, 500):
        cx, cy, width = candidate
        if cy > 330:
            continue
        if best is not None and abs(cx-best[0]) > 90:
            return None
        if best is None:
            best = candidate
    if threshold:
        floors = list(_floor_portals(frame, after_side=after_side))
        if floors and max(p[0] for p in floors)-min(p[0] for p in floors)>90:
            return None
        if floors and best and abs(floors[0][0]-best[0]) > 90:
            return None
        if floors:
            best = floors[0]
        for candidate in _threshold_openings(frame):
            if best is not None and abs(candidate[0]-best[0]) > 90:
                # 同一门槛金雾可能因单侧遮挡/边缘外推产生重叠宽度估计；
                # 仅当两者区间基本不重叠（真正的两扇分离门洞）时判为多门竞争。
                if floors and abs(candidate[1]-best[1]) <= 90:
                    bl, br = best[0]-best[2]//2, best[0]+best[2]//2
                    cl, cr = candidate[0]-candidate[2]//2, candidate[0]+candidate[2]//2
                    overlap = max(0, min(br, cr) - max(bl, cl))
                    if overlap >= .5 * min(best[2], candidate[2]):
                        continue
                return None
            if best is None or best[1] < 610 or candidate[2] > best[2]:
                best = candidate
        lateral = _lateral_thresholds(frame)
        if lateral is None or len(lateral) > 1:
            return None
        if len(lateral) == 1:
            lat = lateral[0][1]
            if best is not None:
                if abs(lat[0] - best[0]) > 90:
                    return None
                if best[1] < 610:
                    best = lat
            elif lat[0] < 660 or lat[0] > 1260:
                best = lat
    if best is None and threshold and after_side:
        return _occluded_threshold(frame)
    return best


def _portal(frame, x, top):
    """只在已确认的近门下方找发光横沿、暗色门洞及两侧木框。"""
    import numpy as np
    area = frame[:440,x-320:x+320,:3]
    line = area[:,280:360,1].mean(axis=1)
    lo, hi = max(0,top-64), min(len(line)-12, top+32)
    if lo >= hi:
        return None
    rise = line[lo+12:hi+12] - line[lo:hi]
    y = int(rise.argmax())+lo+6
    if y+110 > len(line) or rise.max() < 35 or line[y+80:y+110].mean() > 65:
        return None
    band = area[y+65:y+125].mean(axis=0)
    wood = band[:,2]-band[:,0] > 42
    edges = np.flatnonzero(np.convolve(wood.astype('int16'), np.ones(10), 'same') >= 9)
    left, right = edges[edges<320], edges[edges>=320]
    if not left.size or not right.size:
        return None
    l, r = int(left[-1]), int(right[0])
    if l > 265 or r < 375 or not 170 <= r-l <= 500:
        return None
    glow = area[y+6:y+20,l+35:r-35].mean(axis=(0,1))
    if glow[1] < 60 or glow[2]-glow[0] < 32:
        return None
    return x+(l+r)//2-320, y, r-l


class DoorTrack:
    """沿用刚确认的房号、选门提示和门标。持键时只比对局部画面，不等待 OCR。"""
    kind = None
    in_shop_room = False
    prompt_missing = False
    review_choice = False
    reason = ''
    block_search = False
    door_counts = (0, 0)
    other_counts = (0, 0)
    door_stage = ""

    def __init__(self, *, compensate=False):
        self.compensate = compensate
        self.close_approach = False
        self.commit_until = 0.
        self.cross_until = 0.
        self.wait_room_until = 0.
        self.retry_reason = ''
        self.checked_side = False
        self.last_side = None
        self.side_steps = 0
        self.stalls = 0
        self.correct_stall = False
        self.midpoint_check = False
        self.portal = None
        self.portal_until = 0.
        self.crossing = False
        self.direct_cross_tried = False
        self.last_seen_x = None
        self.last_seen_y = None
        self.last_seen_kind = None
        self.last_portal = None
        self.last_portal_at = 0.
        self.recovering_lock = False

    def hud_matches(self, frame):
        import cv2
        if frame is None or frame.shape[:2] != (1080, 1920):
            return False
        if not getattr(self, 'hud', None):
            return True
        for original, current in zip(self.hud, self._hud(frame)):
            if original.std() < 10 or cv2.matchTemplate(current, original, cv2.TM_CCOEFF_NORMED).max() < .82:
                return False
        return True

    def _remember(self, x, y, kind=None, *, portal=None):
        if isinstance(x, (int, float)) and not isinstance(x, bool):
            self.last_seen_x = int(x)
        if isinstance(y, (int, float)) and not isinstance(y, bool):
            self.last_seen_y = int(y)
        if kind and kind != '光幕':
            self.last_seen_kind = kind
        if isinstance(portal, tuple) and len(portal) == 3:
            self.last_portal = portal
            self.last_portal_at = monotonic()

    def remember_from(self, other, *, recovering=False):
        if other is None:
            return
        self.last_seen_x = getattr(other, 'last_seen_x', None)
        if self.last_seen_x is None and isinstance(getattr(other, 'x', None), (int, float)):
            self.last_seen_x = int(other.x)
        self.last_seen_y = getattr(other, 'last_seen_y', None)
        if self.last_seen_y is None and isinstance(getattr(other, 'y', None), (int, float)):
            self.last_seen_y = int(other.y)
        other_kind = getattr(other, 'last_seen_kind', None) or getattr(other, 'kind', None)
        if other_kind and other_kind != '光幕':
            self.last_seen_kind = other_kind
        self.last_portal = getattr(other, 'last_portal', None) or getattr(other, 'portal', None)
        self.last_portal_at = float(getattr(other, 'last_portal_at', 0.) or 0.)
        if recovering and self.last_seen_x is not None:
            self.recovering_lock = True

    def refresh_room_hud(self, frame):
        """外层已用本帧房号、难度和选门提示确认，重采样近门光照下的 HUD。"""
        if not getattr(self, 'hud', None) or self.hud_matches(frame):
            return
        lines = tuple(line[4:-4,4:-4] for line in self._hud(frame))
        if all(line.std() >= 10 for line in lines):
            self.hud = lines

    def begin_backup_reobserve(self):
        """后退脱遮后保留原门槽坐标与门型记忆，清掉瞬时遮挡状态以便重新锁定原门。"""
        if self.kind and self.kind != '光幕':
            self.last_seen_kind = self.kind
        if isinstance(getattr(self, 'x', None), (int, float)) and not isinstance(self.x, bool):
            self.last_seen_x = int(self.x)
        if isinstance(getattr(self, 'y', None), (int, float)) and not isinstance(self.y, bool):
            self.last_seen_y = int(self.y)
        self.wait_room_until = 0.
        self.retry_reason = ''
        self.checked_side = False
        self.last_side = None
        self.side_steps = self.stalls = 0
        self.correct_stall = False
        self.midpoint_check = True
        self.last_portal = None
        self.last_portal_at = 0.
        self.kind = None
        self.x = None
        self.y = None
        self.portal = None
        self.portal_until = 0.
        self.cross_until = 0.
        self.commit_until = 0.
        self.crossing = False
        self.direct_cross_tried = False
        self.close_approach = False
        self.block_search = False
        self.review_choice = False
        self.template_reads = 0
        self.recovering_lock = True
        self.reason = ''
        self.door_stage = '脱遮后退后重新观察门标'

    def direction(self, *, walking=False):
        if not self.compensate:
            return _direction(self.x, self.kind)
        # 起步、转向和持键使用同一越肩目标。持键时扩大容差，避免边缘反复松键。
        offset = self.x - aim_x_for(self.y)
        tolerance = 22 if self.midpoint_check else TURN_CENTER_PX
        if abs(offset) <= (125 if walking else tolerance):
            return '靠近' + self.kind, 'w'
        side = 'left' if offset < 0 else 'right'
        return '对准' + self.kind, side + '_small' if abs(offset) <= 300 else side

    @staticmethod
    def _hud(frame):
        import cv2
        # 取亮字，减少走动时墙面、光照对透明 HUD 的影响。
        for l,t,r,b in ((49,149,127,183), (52,243,267,270), (76,293,302,321)):
            yield cv2.threshold(cv2.cvtColor(frame[t:b,l:r,:3], cv2.COLOR_BGR2GRAY),
                                 135, 255, cv2.THRESH_TOZERO)[1]

    def lock(self, frame, x, y, kind):
        import cv2
        self.kind = kind
        self.hud = tuple(line[4:-4,4:-4] for line in self._hud(frame))
        # 战后或补给房已由房号和带图案门名确认。空提示行不能作模板，
        # 两条独立的房号、难度模板仍须逐帧匹配。
        if self.prompt_missing and self.hud[2].std() < 10:
            self.hud = self.hud[:2]
        self.x, self.y = x, y
        self.mark = cv2.cvtColor(frame[y-54:y+25,x-34:x+34,:3], cv2.COLOR_BGR2GRAY)
        # 远处战斗门逐渐放大，钩索光圈会独立移动。只缩放初次 OCR 确认的字样，
        # 各门型均可按字样缩放，独立复核图标或门洞，字样不清时匹配整块门标。
        text = cv2.GaussianBlur(self.mark, (5,5), 1)[54:78,11:-11]
        self.labels = []
        if text.std() >= 15:
            for i in range(-1, 19):
                scale = 1 + i*.08
                self.labels.append(cv2.resize(text, None, fx=scale, fy=scale))
        self.scale = 1
        self.template_reads = 0
        self.portal = None
        self.portal_until = 0.
        self.crossing = False
        self.direct_cross_tried = False
        self.recovering_lock = False
        self._remember(x, y, kind)

    def _locate(self, frame, reach):
        import cv2
        # 相邻帧只在当前尺寸附近搜索，不允许另一个相似目标接管跟踪。
        labels = self.labels[max(0,self.scale-1):self.scale+3]
        width = 64 if labels else 34
        left, right = max(240, self.x-reach-width), min(1880, self.x+reach+width)
        top = max(0, self.y-(80 if labels else 134))
        bottom = min(500, self.y+(130 if labels else 105))
        if bottom <= top or right <= left:
            return None
        area = cv2.cvtColor(frame[top:bottom,left:right,:3], cv2.COLOR_BGR2GRAY)
        if labels:
            area = cv2.GaussianBlur(area, (5,5), 1)
        threshold = .82 if labels else .72
        found = None
        for index, template in enumerate(labels or [self.mark], max(0,self.scale-1)):
            if area.shape[0] < template.shape[0] or area.shape[1] < template.shape[1]:
                continue
            scores = cv2.matchTemplate(area, template, cv2.TM_CCOEFF_NORMED)
            _, best, _, (u,v) = cv2.minMaxLoc(scores)
            if best < threshold:
                continue
            scores[max(0,v-16):v+17,max(0,u-16):u+17] = 0
            x = left+u+template.shape[1]//2
            y = top+v+(0 if labels else 54)
            if scores.max() >= threshold or (found and (abs(x-found[1]) > 16 or abs(y-found[2]) > 16)):
                self.reason = '门标不唯一'
                return None
            if not found or best > found[0]:
                found = best, x, y, index
        return found

    def begin_crossing(self):
        self.review_choice = False
        # 仅外层多帧确认 W 后进入。短时遮挡不重置计时，HUD、失焦与停止检查照常。
        self.commit_until = 0.
        self.crossing = False
        if (self.compensate and self.close_approach and self.portal
                and self._portal_direction()[1] == 'w'):
            self.commit_until = monotonic() + 1.35
            self.crossing = True

    def _threshold_direction(self, frame):
        action = self._portal_direction(walking=True)
        if action and not self.crossing and self.close_approach:
            # 仅在已锁定的门口、已按住 W 且宽光幕与前进线重合时记录穿门状态。
            # 不在这里重新按键或续期。房号、难度、停止键与焦点仍逐帧检查。
            glows = list(_threshold_openings(frame, floor_only=True))
            if len(glows) == 1 and abs(glows[0][0]-self.x) <= 60 and abs(glows[0][0]-720) <= 72:
                self.crossing = True
        return action

    def _continue_threshold(self, frame):
        """HUD 刚复核过。只允许近门已持有的 W 延续到唯一、位置相符的门槛。"""
        if not self.compensate or not self.close_approach or self.block_search:
            return None
        matches = [*_threshold_openings(frame), *_floor_portals(frame)]
        if not matches or max(p[0] for p in matches)-min(p[0] for p in matches) > 70:
            return None
        threshold = max(matches, key=lambda p: p[2])
        if abs(threshold[0]-self.x) > 90:
            return None
        if not self.portal:
            self.portal_until = monotonic() + 2.2
        self.portal = threshold
        self.x, self.y = threshold[:2]
        self._remember(self.x, self.y, self.kind, portal=threshold)
        self.reason = ''
        if (threshold[1] >= 610 and not getattr(self, 'direct_cross_tried', False)
                and not self.correct_stall and not self.side_steps and not self.cross_until):
            aim = portal_aim(threshold, compensate=self.compensate)
            direct_margin = min(210, max(130, round(threshold[2] * .90)))
            if abs(threshold[0] - aim) <= direct_margin:
                self.cross_until = monotonic() + 1.6
                self.portal_until = max(self.portal_until, self.cross_until)
                self.crossing = True
                return '靠近'+self.kind, 'w'
        return self._threshold_direction(frame)

    def follow(self, frame, *, turning=False, walking=False):
        import cv2
        if turning or walking:
            self.review_choice = False
        self.reason = '画面无效'
        if not self.kind or frame is None or frame.shape[:2] != (1080,1920):
            return None
        self.reason = '房号、难度或选门提示变化'
        for original, current in zip(self.hud, self._hud(frame)):
            if original.std() < 10 or cv2.matchTemplate(current, original, cv2.TM_CCOEFF_NORMED).max() < .82:
                return None
        # 近门字样会从顶部移出。仅持键中可延续同一门洞，不能用门框起步或转向。
        if walking and self.portal:
            self.reason = '近门不再可见'
            x, top, width = self.portal
            if monotonic() > self.portal_until:
                return None
            if top >= 610:
                openings = list(_threshold_openings(frame))
                if openings and max(p[0] for p in openings)-min(p[0] for p in openings) > 70:
                    self.reason = '门槛不唯一'
                    return None
                matches = [p for p in openings
                           if abs(p[0]-x) <= (135 if self.crossing else 90) and abs(p[1]-top) <= 110
                           and width-35 <= p[2] <= width+120]
                if not matches:
                    # 人物贴门遮挡可能让门槛消失或碎成局部偏移块；直冲窗口内仅对消失或仍与原门
                    # 水平重叠的近邻碎片保持 W，出现与原门明显冲突的远处开口时立即松键复核。
                    if self.crossing and monotonic() < self.cross_until:
                        near_fragment = all(
                            min(x + width / 2, cx + cw / 2) > max(x - width / 2, cx - cw / 2)
                            and abs(cx - x) <= 180
                            and abs(cy - top) <= 110
                            and cw <= width + 120
                            for cx, cy, cw in openings
                        )
                        if near_fragment:
                            self.reason = ''
                            return '靠近'+self.kind, 'w'
                        self.reason = '光幕偏离原锁定门'
                    return None
                self.portal = max(matches, key=lambda p: p[2])
                self.x, self.y = self.portal[:2]
                self._remember(self.x, self.y, self.kind, portal=self.portal)
                self.reason = ''
                return self._threshold_direction(frame)
            current = _portal(frame, x, top)
            if not current and self.compensate:
                current = _lit_portal(frame,x)
            if not current:
                local = [p for p in _gold_openings(frame, max(0,x-370), max(0,top-100),
                                                   min(1920,x+370), 1020, 170, 510)
                         if abs(p[0]-x) <= 90 and p[1] <= top+20]
                if len(local) > 1:
                    return None
                current = local[0] if local else None
            if not current:
                return self._continue_threshold(frame)
            cx, cy, size = current
            if (not 520 <= cx <= 1300 or abs(cx-x) > 90 or cy > top+20
                    or not width-25 <= size <= width+120):
                return None
            self.portal = current
            if (self.compensate and size >= 235 and not self.crossing
                    and abs(cx-aim_x_for(65)) <= 52):
                self.crossing = True
            self.x, self.y = cx, cy
            self._remember(cx, cy, self.kind, portal=current)
            self.reason = ''
            return self._portal_direction(walking=True)
        reach = 420 if turning else 80
        self.reason = '门标失配'
        found = self._locate(frame, reach)
        if not found:
            if walking and self.y <= 110 and self.reason == '门标失配':
                return self._continue_threshold(frame)
            return None
        _, x, y, index = found
        if abs(x-self.x) > reach or abs(y-self.y) > 80:
            return None
        self.reason = '门标图案未确认'
        if not (MIN_LABEL_X <= x <= 1780 and 55 <= y <= 485 and _marker(frame, x, y, self.kind)):
            if walking and self.y <= 110:
                return self._continue_threshold(frame)
            return None
        self.x, self.y, self.scale = x, y, index
        self._remember(x, y, self.kind)
        if walking:
            self.close_approach = y <= 165 and 620 <= x <= 1220
        if walking and self.close_approach:
            # 门标仍在顶边时就交接，避免下一帧文字出界、人物动画又遮住门槛。
            # 一旦接管，以门洞偏差决定保持 W 或松键，禁止退回门标继续转镜头。
            if self.compensate and y <= 110:
                transition = self._continue_threshold(frame)
                if self.portal:
                    return transition
            for offset_y in (110, 135):
                portal = _portal(frame, x, y + offset_y)
                if portal and 640 <= portal[0] <= 1280 and abs(portal[0]-x) <= 70:
                    self.portal = portal
                    self.portal_until = monotonic() + 2.2
                    if self.compensate:
                        return self._portal_direction(walking=True)
                    break
        self.reason = ''
        if not walking:
            self.portal = None
        if self.compensate:
            return self.direction(walking=walking)
        # Enter at the original +/-90. Only extend the margin for an already
        # tracked battle door while W is held (left margin allows parallax aim).
        if walking and self.kind in _FIGHT_ICONS:
            low_x = min(835, aim_x_for(y) - 125)
            if low_x <= x <= 1085:
                return '靠近'+self.kind, 'w'
        return _direction(x, self.kind)

    def _portal_direction(self, *, walking=False):
        cx, top, width = self.portal
        aim = portal_aim(self.portal, compensate=self.compensate)
        offset = cx - aim
        if self.compensate:
            # 先直冲光幕：首次近门且仍在门宽合理范围内时，直接按住 W 尝试进门；
            # 若冲刺超时/卡墙未换房（direct_cross_tried=True），再回退到横移与微调判定。
            if (top >= 610 and not getattr(self, 'direct_cross_tried', False)
                    and not self.correct_stall and not self.side_steps):
                direct_margin = min(210, max(130, round(width * .90)))
                if abs(offset) <= direct_margin:
                    if not walking:
                        self.portal_until = monotonic() + 2.5
                    return '靠近'+self.kind, 'w'
            # 门槛近似人物前进线在门平面的投影。起步保持严格对准；按住 W 穿门时放大滞回死区
            # （最高 100px），避免门标(aim≈792)交接门槛(aim=720)因 1~20px 视差跳变就强制松键重试。
            margin = min(110 if top >= 610 else 70, max(35, round(width * .30)))
            if walking:
                margin = min(100, margin + 35) if top >= 610 else margin + 14
            if self.kind == '光幕' and not self.correct_stall:
                # 短横移存在滑行。入口边缘之外先把镜头转正，穿门时只保持 W。
                if abs(offset) > max(margin, 90):
                    if walking:
                        self.reason = '偏离已确认光幕'
                        return None
                    return '对准近门光幕', 'left_small' if offset < 0 else 'right_small'
                margin = max(margin,90)
            # 卡住后只在最新门洞仍能给出明确方向时小步横移。居中则仅复走一次。
            if self.correct_stall and not walking:
                margin = min(margin, 24)
            if abs(offset) > margin:
                self.portal_until = 0.
                if walking:
                    self.reason = '偏离门洞中线，松开前进重新对齐'
                    return None
                if top >= 610 and abs(offset) <= min(220,width*.98):
                    side = 'a' if offset < 0 else 'd'
                    if self.last_side and self.last_side != side:
                        # 横移越过中心后只微调镜头，避免反向横移来回跨过门心。
                        return '对准近门光幕', 'left_small' if offset < 0 else 'right_small'
                    return '横移对准门洞', side
                return '对准近门光幕', 'left_small' if offset < 0 else 'right_small'
        elif abs(offset) > 75 and not walking:
            return '对准近门光幕', 'left_small' if offset < 0 else 'right_small'
        if not walking:
            self.portal_until = monotonic() + 2.5
        return '靠近'+self.kind, 'w'

    def resume_threshold(self, frame, task):
        # 已复核选门提示、当前房号且未发现其他门标。唯一近景光幕即可接手，
        # 不猜门型，不进入商店交互。外层仍需两帧同向和执行前新帧复核。
        portal = find_near_portal(frame, threshold=True)
        limit = 480 if (self.recovering_lock or self.checked_side) else (min(210, portal[2]) if portal else 0)
        if not portal or portal[1] < 610 or abs(portal[0]-720) > limit:
            return None
        attrs = ('kind', 'x', 'y', 'portal', 'close_approach',
                 'scale', 'template_reads', 'door_stage', 'recovering_lock')
        missing = object()
        snapshot = tuple(getattr(self, name, missing) for name in attrs)
        self.kind = '光幕'
        self.x,self.y = portal[:2]
        self.portal = portal
        self.close_approach = True
        self.scale = 1
        self.template_reads = 0
        self.door_stage = '选门页唯一近景光幕'
        follow = self.follow_portal(frame)
        if not follow:
            for name, val in zip(attrs, snapshot):
                if val is missing:
                    if hasattr(self, name):
                        delattr(self, name)
                else:
                    setattr(self, name, val)
            return None
        return follow

    def follow_portal(self, frame, *, marker_x=None):
        """已贴近门且文字移出顶边时，在确认 HUD 不变的前提下跟踪金色光幕中心并对齐人物正前方。"""
        import cv2
        self.reason = '画面无效'
        if frame is None or frame.shape[:2] != (1080, 1920):
            return None
        if not getattr(self, 'hud', None):
            self.hud = tuple(line[4:-4, 4:-4] for line in self._hud(frame))
        else:
            self.reason = '房号、难度或选门提示变化'
            for original, current in zip(self.hud, self._hud(frame)):
                if original.std() < 10 or cv2.matchTemplate(current, original, cv2.TM_CCOEFF_NORMED).max() < .82:
                    return None
        self.crossing = False
        threshold = bool(self.compensate and self.kind and self.close_approach)
        after_side = bool(threshold and (self.side_steps or self.checked_side) and self.portal and self.kind in _DOOR_PRIORITY)
        portal = find_near_portal(frame, threshold=threshold, after_side=after_side)
        if not portal and self.kind and self.close_approach and self.compensate and not after_side:
            portal = _lit_portal(frame,self.x)
        if not portal:
            self.reason = '近门不再可见'
            return None
        cx, cy, width = portal
        if marker_x is not None and abs(cx-marker_x) > 120:
            self.reason = f'本帧门洞x={cx}与门标x={marker_x}不一致'
            return None
        if self.compensate and self.kind and abs(cx-self.x) > 150:
            self.reason = '光幕偏离原锁定门'
            return None
        if self.compensate and not self.kind:
            self.reason = '没有原门锁定'
            return None
        self.kind = self.kind or '战斗门'
        self.portal = portal
        self.close_approach = True
        self.recovering_lock = False
        self.x, self.y = cx, cy
        self._remember(cx, cy, self.kind, portal=portal)
        self.reason = ''
        return self._portal_direction()
