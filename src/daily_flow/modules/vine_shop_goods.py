"""桌边服务商品与库存，只读当前画面，不生成刷新或账号资源操作。"""
from dataclasses import dataclass, replace
import re

from src.daily_flow.modules.vine_prompt import Line, lettering_confirmed
from src.daily_flow.modules.vine_rules import VALUES
from src.daily_flow.ocr import read_region_words as _read

SLOTS = ((0, 0), (540, 0), (0, 222), (540, 222))
CAPACITY = {'white': 5, 'red': 2}
# 标题下面的深红徽记有镂空又半透明，亮房间的墙会透上来，整块得分随之下降，字不变（#336）。
# 两个按钮仍按原门槛认，所以标题不设整块下限，也不复读文字。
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


def shop_page(frame, hit):
    """「桌边服务」页：标题、刷新和下一回合都在时，返回「下一回合」的位置。牌局循环和购物都问这里。

    标题整块达到原门槛就认，不够时逐字比笔画。"""
    return (hit('vine_refresh', 612, 902, 866, 1020, threshold=.80)
            and (hit('vine_shop', *TITLE.region) or lettering_confirmed(frame, TITLE))
            and hit('vine_next', 1060, 901, 1335, 1037, threshold=.80))


def shop_ready(frame, hit):
    """看得到线索账本且没有确认弹窗时才读商品，是否买卖仍由交易流程核验。"""
    return (shop_page(frame, hit) and hit('vine_shop_ledger', 279, 15, 355, 104)
            and not hit('vine_notice', 870, 355, 1050, 469, threshold=.86))


def stock(frame, task, category):
    if category == 'white':
        text = ''.join(_read(frame, task, 246, 208, 405, 255))
        found = re.fullmatch(r'知情者([0-9])/([1-9])', text)
    elif category == 'red':
        text = ''.join(_read(frame, task, 1534, 413, 1698, 460))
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
                and '已满' in ''.join(_read(frame, task, *box)))


def _category(frame, x, y):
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
    if (frame is None or frame.shape[:2] != (1080, 1920) or not shop_ready(frame, hit)
            or type(clues) is not int or clues < 1):
        return ()
    offers = []
    inventory = {}
    for x, y in SLOTS:
        buy = hit('vine_shop_buy', 851+x, 450+y, 938+x, 500+y)
        if not buy or abs(buy[0]-894-x) > 12 or abs(buy[1]-475-y) > 9:
            continue
        words = _read(frame, task, 821+x, 460+y, 937+x, 496+y)
        price_text = re.fullmatch(r'([1-9])\|?购买', ''.join(words))
        if not price_text:
            continue
        price = int(price_text[1])
        if price > clues:
            continue
        category = _category(frame, x, y)
        if not category:
            continue
        label = _read(frame, task, 589+x, 285+y, 945+x, 430+y)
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
            if '手牌上限+1' in effect:
                if not include_full and getattr(task, 'vine_hand_count', None) != 8:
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
                  and not (name == '同盟' and '同一花色' in effect)):
                continue
        elif not any(word in effect for word in ('传闻', '花色', '印记', '效果')):
            continue
        offers.append(Offer(name, (0, 0), clues, (x, y), buy, price, category,
                            name, owned, special, effect, capacity if category == 'white' else None))
    return tuple(sorted(offers, key=lambda o: (o.category != 'upgrade', o.category == 'red', o.slot)))
