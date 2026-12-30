"""桌边服务商品与库存，只读当前画面，不生成刷新或账号资源操作。"""
from contextvars import ContextVar
from dataclasses import dataclass, replace
import re
from types import FunctionType, GetSetDescriptorType, MemberDescriptorType, MethodType

from src.daily_flow.modules.vine_prompt import Line, lettering_confirmed
from src.daily_flow.modules.vine_recog import _full_frame, template_image
from src.daily_flow.modules.vine_rules import VALUES
from src.daily_flow.ocr import read_region_words as _read
from src.daily_flow.vine_engine.market import matches_effect
from src.resolution import BASE, source_size

SLOTS = ((0, 0), (540, 0), (0, 222), (540, 222))
REFRESH_TEXT = (615, 944, 802, 990)
MISREAD_NAMES = {
    '李生之冠': ('孪生之冠', '打出的传闻包含成对类型+50传闻'),
    '血薔之冠': ('血蔷之冠', '蔷薇花色传闻计分时+3可信度'),
}
# 标题下面的深红徽记有镂空又半透明，亮房间的墙会透上来，整块得分随之下降，字不变（#336）。
# 标题整块不够时逐字核对笔画。
TITLE = Line('桌边服务', ('shop', (421, 225), (52, 168, 3)), (4, 44), ((11, 50), (49, 88), (88, 126), (126, 164)),
             (342, 192, 677, 298), (508, 249), 0, .70, ())


@dataclass(frozen=True)
class Offer:
    kind: str
    delta: tuple[int, int]
    clues: int
    slot: tuple[int, int]
    point: tuple[int, int]
    price: int = 3
    category: str = 'upgrade'
    name: str = ''
    owned: int | None = None
    effect: str = ''
    description: str = ''
    capacity: int | None = None

    def matches(self, other):
        # 悬停、缩放会让按钮检测中心略移。按格位、商品、价格和库存复核。
        return other is not None and replace(other, point=self.point) == self


# 仅交易流程在单次取帧期间提供缓存。单独读商品不加载交易模块。
_frame_cache = ContextVar('vine_shop_frame_cache', default=None)
_PRIMITIVE_TYPES = (type(None), bool, int, float, str, bytes)
_REAL_MRO = type.__dict__['__mro__'].__get__
_REAL_DICT = type.__dict__['__dict__'].__get__


def _is_exact_type(kind, allowed):
    for candidate in allowed:
        if kind is candidate:
            return True
    return False


def _callable_id(fn):
    if fn is None:
        return None, ()
    if type(fn) is MethodType:
        return ('method', id(fn.__self__), id(fn.__func__)), (fn.__self__, fn.__func__)
    return ('obj', id(fn)), (fn,)


def _typed(value):
    kind = type(value)
    if _is_exact_type(kind, _PRIMITIVE_TYPES):
        return id(kind), value
    if kind is tuple:
        return id(tuple), tuple(_typed(item) for item in value)
    if kind is Line:
        return id(Line), tuple(_typed(v) for v in (
            value.text, value.template, value.rows, value.columns,
            value.region, value.centre, value.near, value.edge, value.ocr))
    raise TypeError('untrusted cache key type')


def _class_attr(cls, name):
    # 直接通过 type 的原生描述符读取真实 MRO 与类字典，防止自定义元类伪装。
    for base in _REAL_MRO(cls, type):
        cls_dict = _REAL_DICT(base, type)
        if name in cls_dict:
            return True, base, cls_dict[name]
    return False, None, None


def _task_ocr_id(task):
    if task is None:
        return True, None, ()
    cls = type(task)
    has_ga, _, ga = _class_attr(cls, '__getattribute__')
    if not has_ga or ga is not object.__getattribute__:
        return False, None, ()
    has_dict, dict_owner, dict_desc = _class_attr(cls, '__dict__')
    if has_dict:
        if (not _is_exact_type(type(dict_desc), (GetSetDescriptorType, MemberDescriptorType))
                or dict_desc.__name__ != '__dict__' or dict_desc.__objclass__ is not dict_owner):
            return False, None, ()
    has_cls, _, cls_attr = _class_attr(cls, 'ocr')
    if has_cls:
        cls_attr_type = type(cls_attr)
        # 数据描述符优先于实例属性；直接查描述符类型的真实类字典，避免元类隐藏或哨兵碰撞。
        has_get = _class_attr(cls_attr_type, '__get__')[0]
        has_data = _class_attr(cls_attr_type, '__set__')[0] or _class_attr(cls_attr_type, '__delete__')[0]
        if has_get and has_data:
            return False, None, ()
    if has_dict:
        inst_dict = dict_desc.__get__(task, cls)
        if type(inst_dict) is not dict or not all(type(k) is str for k in inst_dict):
            return False, None, ()
        if 'ocr' in inst_dict:
            ident, anchors = _callable_id(inst_dict['ocr'])
            return True, ('inst', ident), anchors
    if has_cls:
        cls_attr_type = type(cls_attr)
        if cls_attr_type is FunctionType:
            return True, ('bound', id(task), id(cls_attr)), (task, cls_attr)
        if cls_attr_type is staticmethod and type(cls_attr.__func__) is FunctionType:
            fn = cls_attr.__func__
            return True, ('static', id(fn)), (fn,)
        if cls_attr_type is classmethod and type(cls_attr.__func__) is FunctionType:
            fn = cls_attr.__func__
            return True, ('classmethod', id(cls), id(fn)), (cls, fn)
        if _class_attr(cls_attr_type, '__get__')[0]:
            return False, None, ()
        ident, anchors = _callable_id(cls_attr)
        return True, ('cls_val', ident), anchors
    if _class_attr(cls, '__getattr__')[0]:
        return False, None, ()
    return True, None, ()


def _vision(frame, box, key, compute, anchors=()):
    cache = _frame_cache.get()
    if cache is None or cache.closed or frame is not cache.frame:
        return compute()
    return cache.lookup(box, key, compute, anchors)


def _region(reader, frame, task, *box):
    cache = _frame_cache.get()
    if cache is None or cache.closed or frame is not cache.frame:
        return reader(frame, task, *box)
    ok, ocr_id, ocr_anchors = _task_ocr_id(task)
    if not ok:
        return reader(frame, task, *box)
    reader_id, reader_anchors = _callable_id(reader)
    try:
        typed_box = _typed(box)
    except TypeError:
        return reader(frame, task, *box)
    key = 'ocr', reader_id, id(task), ocr_id, typed_box
    return cache.lookup(box, key, lambda: reader(frame, task, *box), (*reader_anchors, task, *ocr_anchors))


def _letters(reader, frame, line):
    # lettering 在 region 外多取一圈计算边缘。
    x, y, r, b = line.region
    reader_id, reader_anchors = _callable_id(reader)
    try:
        typed_line = _typed(line)
    except TypeError:
        return reader(frame, line)
    return _vision(frame, (x-1, y-1, r+1, b+1), ('letters', reader_id, typed_line),
                   lambda: reader(frame, line), reader_anchors)


def join_refresh_words(words):
    """拼接更换按钮文字；容忍标价与「更换」的识别顺序对调或竖线单独成框。"""
    if len(words) == 2 and words[0] in ('更换', '|更换', '｜更换'):
        return words[1] + words[0]
    if len(words) == 3 and words[0] == '更换' and words[1] in ('|', '｜'):
        return words[2] + words[1] + words[0]
    return ''.join(words)


def parse_buy_price(words):
    """解析商品购买按钮标价（1~18），容忍「购买」与标价顺序对调及全角竖线。"""
    text = words[1] + words[0] if len(words) == 2 and words[0] in ('购买', '|购买', '｜购买') else ''.join(words)
    price = re.fullmatch(r'([1-9]|1[0-8])[|｜]?购买', text)
    if price:
        return int(price[1])


def shop_page(frame, hit, task=None):
    """标题、更换和下一回合都在时，只返回「下一回合」的位置。"""
    point = hit('vine_next', 1060, 901, 1335, 1037, threshold=.80)
    if not point or not (hit('vine_shop', *TITLE.region) or _letters(lettering_confirmed, frame, TITLE)):
        return None
    if hit('vine_refresh', 612, 902, 866, 1020, threshold=.80):
        return point
    # 线索不够时按钮变灰，悬停又会变亮。只核对原位置的标价和文字，不能据此点击更换。
    shape = getattr(frame, 'shape', ())
    if len(shape) == 3 and shape[:2] == (1080, 1920) and shape[2] >= 3 and callable(getattr(task, 'ocr', None)):
        if re.fullmatch(r'[^0-9]?[0-9]{1,2}[|｜]?更换', join_refresh_words(_region(_read, frame, task, *REFRESH_TEXT))):
            return point


def _small_mark(frame, key, at, shape, box):
    """低于 1080p 放大后账本和「购买」的细线较糊。原区域内把两边同样平滑后再比，仍须达到 .90。"""
    size = source_size()
    match_id, match_anchors = _callable_id(_match_mark)
    tpl_id, tpl_anchors = _callable_id(template_image)
    try:
        typed_args = _typed((key, at, shape, box, size))
    except TypeError:
        return _match_mark(frame, key, at, shape, box, size)
    return _vision(frame, box, ('mark', match_id, tpl_id, typed_args),
                   lambda: _match_mark(frame, key, at, shape, box, size),
                   (*match_anchors, *tpl_anchors))


def _match_mark(frame, key, at, shape, box, size):
    import cv2
    if size[0] >= BASE[0] or not _full_frame(frame):
        return None
    image = template_image(key, at, shape)
    if image is None:
        return None
    x, y, r, b = box
    area = cv2.GaussianBlur(frame[y:b, x:r, :3], (0, 0), .75)
    mark = cv2.GaussianBlur(image, (0, 0), .75)
    _, score, _, (i, j) = cv2.minMaxLoc(cv2.matchTemplate(area, mark, cv2.TM_CCOEFF_NORMED))
    if score >= .90:
        return round(x+i+shape[1]/2), round(y+j+shape[0]/2)


def buy_button(frame, hit, x, y):
    box = 851+x, 450+y, 938+x, 500+y
    return hit('vine_shop_buy', *box) or _small_mark(frame, 'shop_buy', (865, 460), (30, 57, 3), box)


def buy_price(frame, task, x, y):
    # 带强化的知情者标价会到两位数，按钮位置不变（实机 10、11）。上限同 market.affordable。
    return parse_buy_price(_region(_read, frame, task, 821+x, 460+y, 937+x, 496+y))


def shop_ready(frame, hit, task=None):
    """看得到线索账本且没有确认弹窗时才读商品，是否买卖仍由交易流程核验。"""
    box = 279, 15, 355, 104
    return (shop_page(frame, hit, task)
            and (hit('vine_shop_ledger', *box) or _small_mark(frame, 'shop_ledger', (298, 40), (47, 41, 3), box))
            and not hit('vine_notice', 870, 355, 1050, 469, threshold=.86))


def stock(frame, task, category):
    if category == 'white':
        text = ''.join(_region(_read, frame, task, 246, 208, 405, 255))
        found = re.fullmatch(r'知情者([0-9])/([1-9])', text)
    elif category == 'red':
        text = ''.join(_region(_read, frame, task, 1534, 413, 1698, 460))
        found = re.fullmatch(r'火漆印章([0-2])/(2)', text)
    else:
        return None
    if found:
        owned, capacity = map(int, found.groups())
        if owned <= capacity:
            return owned, capacity


def owned_count(frame, task, category):
    pair = stock(frame, task, category)
    return pair[0] if pair else None


def full_notice(frame, task, category):
    # 173503 录像：提示只在相应库存格闪现约一秒，不是中央确认弹窗。
    box = {'white': (273, 371, 391, 436), 'red': (1550, 324, 1677, 386)}.get(category)
    pair = stock(frame, task, category) if box else None
    return bool(pair and pair[0] == pair[1]
                and '已满' in ''.join(_region(_read, frame, task, *box)))


def _category(frame, x, y):
    border_id, border_anchors = _callable_id(_border)
    try:
        typed_xy = _typed((x, y))
    except TypeError:
        return _border(frame, x, y)
    return _vision(frame, (449+x, 290+y, 463+x, 470+y), ('category', border_id, typed_xy),
                   lambda: _border(frame, x, y), border_anchors)


def _border(frame, x, y):
    # 同一位置的瓶身/知情者/印章边框。避开商品文字和价格。
    a = frame[290+y:470+y, 449+x:463+x, :3].astype('int16')
    b, g, r = (a[:, :, i] for i in range(3))
    votes = sorted((int(mask.sum()), name) for name, mask in (
        ('red', (r-g > 35) & (r-b > 35)),
        ('upgrade', (g-b > 20) & (r-b > 30) & (r-g < 70)),
        ('white', (abs(r-g) < 15) & (abs(g-b) < 15) & (r > 70)),
    ))
    return votes[-1][1] if votes[-1][0] >= 500 and votes[-1][0] > 1.5*votes[-2][0] else None


def read_offers(frame, task, hit, clues, *, include_full=False):
    if (frame is None or frame.shape[:2] != (1080, 1920) or not shop_ready(frame, hit, task)
            or type(clues) is not int or clues < 1):
        return ()
    offers = []
    inventory = {}
    for x, y in SLOTS:
        buy = buy_button(frame, hit, x, y)
        if not buy or abs(buy[0]-894-x) > 12 or abs(buy[1]-475-y) > 9:
            continue
        price = buy_price(frame, task, x, y)
        if price is None or price > clues:
            continue
        category = _category(frame, x, y)
        if not category:
            continue
        label = _region(_read, frame, task, 589+x, 285+y, 945+x, 430+y)
        if len(label) < 2:
            continue
        name, effect = label[0], ''.join(label[1:])
        if not re.fullmatch(r'[\u4e00-\u9fff]{2,9}', name):
            continue
        if category == 'upgrade':
            # 只按画面明确写出的牌型和两个增量购买，不靠瓶子名称猜效果。
            found = re.fullmatch(r'提升(.{2,4})等级,?\+([1-9][0-9]?)传闻\+([1-9][0-9]?)可信度', effect)
            if not found or found[1] not in VALUES or price != 3:
                continue
            offers.append(Offer(found[1], (int(found[2]), int(found[3])), clues,
                                (x, y), buy, price, category, name, description=effect))
            continue
        if category not in inventory:
            inventory[category] = stock(frame, task, category)
        pair = inventory[category]
        if pair is None or (not include_full and pair[0] >= pair[1]):
            continue
        owned, capacity = pair
        special = ''
        if category == 'white':
            if name in MISREAD_NAMES:
                name, expected = MISREAD_NAMES[name]
                if expected not in effect:
                    continue
            if not matches_effect(name, effect):
                continue
            if '手牌上限+1' in effect:
                if getattr(task, 'vine_hand_count', None) != 8:
                    continue
                special = 'hand_limit'
            elif (name in ('节俭', '苦修', '穷途之冠', '最后一战')
                  and '剩余' in effect and '次数' in effect
                  and not re.search(r'(?:手牌|出牌次数|弃牌次数)(?:上限)?[+-]', effect)
                  and any(word in effect for word in ('传闻', '可信度'))):
                # 条件引用剩余次数，没有增加或减少操作次数。
                pass
            elif any(word in effect for word in ('手牌', '出牌次数', '弃牌次数')):
                # 只放行已有读牌/计数能力覆盖的知情者，避免买后改变操作规则。
                continue
            elif (not any(word in effect for word in ('传闻', '可信度'))
                  and name != '白银生长' and not (name == '同盟' and '同一花色' in effect)):
                continue
        elif not any(word in effect for word in ('传闻', '花色', '印记', '效果')):
            continue
        offers.append(Offer(name, (0, 0), clues, (x, y), buy, price, category,
                            name, owned, special, effect, capacity if category == 'white' else None))
    return tuple(sorted(offers, key=lambda o: (o.category != 'upgrade', o.category == 'red', o.slot)))
