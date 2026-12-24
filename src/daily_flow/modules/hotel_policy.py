"""免费选卡偏好。牌名和流派核对旅馆资料中的现行表。"""
import re

from src.daily_flow.modules.hotel_catalog import CATALYSTS_BY_NAME, PRIVILEGE_BY_NAME, exact_item

MODE = '旅馆选牌策略'
TRACK = '催化剂流派'
WISHLIST = '优先牌名'
OPTIONS = ('生存优先', '输出优先', '固定中间')
TRACKS = {
    '高频': '发烟硫 斜长晶 绿铜矿 云母铀 生水银 猫眼晶 熔融硫 簇生晶 翠绿铜 粒子碳 熟水银 星光晶'.split(),
    '低频': '沸腾矾 寒水方 斑铜矿 振钴华 变色钴 火彩晶 烟黄晶 炽热矾 棱冰方 雷击铜 交响钴 律钴华 榴尖晶 金晶硫 紫金砂 白柱盐 流银方 金辉盐'.split(),
    '破韧': '橘硫磺 浸水蓝 焦化铜 射气泉 千层山 绯硫磺 冰海纹 雷击灰 沉枢铁 四季石 水坦桑 水绿矾 泪坦桑 玫瑰矾'.split(),
    '持续': '淡红银 钴华晶 透绿柱 萃取钴 暗淡蓝 溶蚀盐 斑驳金 幽影晶 深红银 钴华簇 金绿柱 极钴华 昏星粉 消溶盐 钝光金 彩蝶晶 红玛瑙 雾凇晶 南红石 南极水'.split(),
}
KNOWN = {
    '礼宾卡': frozenset(PRIVILEGE_BY_NAME),
    '催化剂': frozenset(CATALYSTS_BY_NAME),
}
_SURVIVAL = (
    '焰中影 火欧珀 蛇杖石 暖阳石 蛇石灰 日出红 红碧玺 红石髓 车渠贝 水蓝贝 '
    '以身化盾 药用铃兰 苦难与奇迹 奖励小圆饼 以残躯铸盾 密信的指引 青铜圆盾 虔诚的祈祷'
).split()
_DAMAGE = (
    '橘火石 爆裂硝 猛火油 硫黄华 星光晶 猫眼晶 粒子碳 云母铀 熔融硫 发烟硫 翠绿铜 绿铜矿 '
    '榴尖晶 火彩晶 雷击铜 斑铜矿 炽热矾 沸腾矾 彩蝶晶 幽影晶 极钴华 萃取钴 深红银 淡红银 '
    '甲胄洞穿 冰镇潘趣 香槟喷涌 隐秘的成长 挥金如土 高塔的泣声 狩猎的骑士 追猎的印记 '
    '双重奇袭 万物低语 地窖陈酿 地窖新酒 授勋仪式 玻璃人偶 弱点识破 快马加鞭 锋利的兵刃'
).split()


def configure(task):
    task.default_config.update({MODE: OPTIONS[0], TRACK: '通用', WISHLIST: ''})
    task.config_type[TRACK] = {'type': 'drop_down', 'options': ['通用', *TRACKS]}
    task.config_description[TRACK] = '生存优先时先补保命牌，输出优先时先匹配流派。固定中间时忽略流派和优先牌名。'
    task.config_description[WISHLIST] = '礼宾卡和催化剂均可，按先后顺序用逗号分隔。优先于流派和通用策略。'
    task.config_type[MODE] = {'type': 'drop_down', 'options': list(OPTIONS)}
    task.config_description[MODE] = '牌名不全、重复或不在现行表时选中间。'


def priorities(task, kind):
    manual = re.split(r'[,，、\s]+', str((getattr(task, 'config', None) or {}).get(WISHLIST, '')))
    team = getattr(task, 'hotel_card_priority', {}).get(kind, ())
    return list(dict.fromkeys(item.name for name in (*manual, *team)
                              if (item := exact_item(kind, name)) is not None))


def groups(mode, track='通用'):
    """这种策略先后看哪几组牌名。固定中间时没有偏好。"""
    matched = TRACKS.get(track, ())
    preferred = [name for name in _DAMAGE if name in matched] + list(matched)
    return {OPTIONS[0]: (_SURVIVAL, preferred, _DAMAGE), OPTIONS[1]: (preferred, _DAMAGE, _SURVIVAL)}.get(mode, ())


def candidates(kind, names, mode, *, priority=(), track='通用'):
    """返回同一优先级内可供配队策略比较的槽位，首项即未启用配队评分时的选择。"""
    if mode not in OPTIONS[:2] or kind not in KNOWN or not names or len(names) != 3:
        return (1,)
    names = tuple(item.name if (item := exact_item(kind, name)) is not None else None for name in names)
    if None in names or len(set(names)) != 3:
        return (1,)
    for name in priority:
        item = exact_item(kind, name)
        if item is not None and item.name in names:
            return (names.index(item.name),)
    for group in groups(mode, track if kind == '催化剂' else ''):
        slots = tuple(dict.fromkeys(names.index(name) for name in group if name in names))
        if slots:
            return slots
    return (1, 0, 2)


def choose(kind, names, mode, *, priority=(), track='通用'):
    return candidates(kind, names, mode, priority=priority, track=track)[0]
