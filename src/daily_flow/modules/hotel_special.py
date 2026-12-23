"""旅馆特殊页与免费纪念品选择，识别补给商店和退房出口，不购买或领取奖励。"""
from src.daily_flow.ocr import read_region_words as _read

MODAL_TITLE = (466, 262, 626, 326)
BATTLE_TITLE = (815, 207, 1104, 279)
SUMMARY_TITLE = (835, 29, 1078, 86)
ROOM_TITLE = (101, 45, 259, 94)
CHOICE_COST = (1550, 888, 1880, 951)
CHOICE_LABEL = (1660, 955, 1790, 1019)
# 实录按钮金底在 y=960..1015。让指针留在下一页灰按钮检测区下方、文字裁区左侧。
CHOICE_CONFIRM = (1610, 1008)
SHOP_PAGE = '已识别商店，未购买'
SHOP_BUY = (1580, 965, 1743, 1015)
SHOP_EXIT = ('退出补给商店', 'esc')
SOUVENIR_STOP = '未确认免费纪念品选择状态，未选择或确认，请手动处理'

MODALS = {
    '住宿激励': '住宿激励可能消耗 60/120 精力，未领取或放弃，请手动处理',
    '客房寻珍': '这是终止结算确认，未提交，请手动处理',
}


def stop_reason(frame, task) -> str | None:
    """基于实录标题裁区的精确匹配；仅读取，未知画面不猜测。"""
    shape = getattr(frame, 'shape', ())
    if len(shape) != 3 or shape[:2] != (1080, 1920) or shape[2] < 3:
        return None
    if not callable(getattr(task, 'ocr', None)):
        return None

    modal = _read(frame, task, *MODAL_TITLE)
    if reason := MODALS.get(''.join(modal)):
        return reason
    if ''.join(_read(frame, task, *BATTLE_TITLE)) == '战斗失败':
        return '旅馆战斗失败，未终止结算或重新挑战'
    if ''.join(_read(frame, task, *SUMMARY_TITLE)) == '住宿中止':
        return '住宿中止，不视为通关，未退出或重新挑战'
    title = _read(frame, task, *ROOM_TITLE)
    if ''.join(title) in ('商店', '补给商店') and ''.join(_read(frame, task, *SHOP_BUY)) in ('购买','F购买'):
        if modal:
            return '商店有弹窗，未购买或退出'
        return SHOP_PAGE
    if ''.join(title) == '纪念品选择':
        return SOUVENIR_STOP
    return None


def hotel_shop_identity(frame, task):
    """从商店内启动时，通用商店标题和购买按钮不足以确认旅馆。"""
    if ''.join(_read(frame, task, *ROOM_TITLE)) == '补给商店':
        return True
    words = task.ocr(frame=frame[:, :, :3], x=40/1920, y=20/1080,
                     to_x=1880/1920, to_y=940/1080, threshold=.8)
    labels = {str(getattr(word, 'name', '')).strip() for word in words or ()}
    return ('入住招待券' in labels or '希尔伯特旅馆' in labels
            or len(labels & {'催化剂', '礼宾卡', '纪念品'}) >= 2)


SUMMARY_EXIT = ('退出退房结算', (716, 989))


def summary_exit(frame, task, room=None):
    """只点通关结算页左侧退出，避开右侧重新挑战和奖励区。"""
    if getattr(frame, 'shape', ())[:2] != (1080,1920):
        return None
    if ''.join(_read(frame,task,*SUMMARY_TITLE)) != '退房离店':
        return None
    counter = ''.join(_read(frame,task,962,79,1060,131)).split('/')
    if (len(counter)!=2 or counter[0]!=counter[1] or not counter[0].isdecimal()
            or not 1<=len(counter[0])<=2 or int(counter[0])<1):
        return None
    if room and tuple(map(int,counter)) != room:
        return None
    if (not _read(frame,task,*MODAL_TITLE)
            and ''.join(_read(frame,task,730,952,861,1026))=='退出'
            and ''.join(_read(frame,task,1050,952,1220,1026))=='重新挑战'):
        return SUMMARY_EXIT
    return None


def checkout_prompt(frame, task):
    return (getattr(frame, 'shape', ())[:2] == (1080,1920)
            and ''.join(_read(frame,task,72,287,365,328)) == '交互后结算本局')


def checkout_marker(frame):
    """退房蓝色门柱的中心偏差和宽度；多个候选时不移动。"""
    import cv2
    import numpy as np
    b,g,r = cv2.split(frame[55:975,160:1760,:3])
    mask = ((b>90)&(cv2.subtract(b,r)>38)&(cv2.subtract(b,g)>10)).astype('uint8')
    connected = cv2.morphologyEx(mask,cv2.MORPH_CLOSE,np.ones((7,7),np.uint8))
    candidates = []
    for x,y,w,h,n in cv2.connectedComponentsWithStats(connected)[2][1:]:
        x,y,w,h,n = map(int,(x,y,w,h,n))
        if not (30<=w<=420 and 1.45*w<=h<=3.5*w and n>=1750):
            continue
        # 门扇打开后人物会遮住下半部分；顶部拱形和贯通的侧框仍可见。
        body = connected[y:y+h,x:x+w]
        opened = (w>=130 and body[:h//4].mean()>.38
                  and max(body[:,:w//5].any(1).mean(),body[:,-w//5:].any(1).mean())>.8)
        if n>=w*h*.48 or opened:
            candidates.append((x+160+w//2,y+55,w))
    return candidates[0] if len(candidates)==1 else None


def checkout_offset(marker):
    x,_,width = marker
    return x - max(710, 960-round(width*1.05))


def checkout_action(frame, task, *, tracked=False):
    if not checkout_prompt(frame,task):
        return None
    label = ''.join(_read(frame,task,1050,537,1300,590))
    key = ''.join(_read(frame,task,920,540,970,585))
    if key or label:
        if (key=='F' and label=='退房离店'
                and ''.join(_read(frame,task,870,505,1310,610))=='F退房离店'):
            return '退房离店','f'
        return None
    marker = checkout_marker(frame)
    if not marker:
        # 仅在未锁定且末房任务仍然明确时环视。锁定后不因人物遮挡甩镜头。
        return None if tracked else ('寻找退房离店','checkout_scan')
    x,y,width = marker
    if not tracked:
        title = ''.join(_read(frame,task,x-130,max(0,y-170),x+130,y))
        # 钩索会覆盖门名最后一个字。此处只允许靠近已核对的蓝门，
        # 按 F 仍须在中央交互条完整读到「F退房离店」。
        if '退房离店' not in title and title not in ('退房离F钩索','退房离钩索'):
            return None
    offset = checkout_offset(marker)
    if abs(offset)>85:
        if width>=135 and abs(offset)<=320:
            return '横移对准退房点','checkout_a' if offset<0 else 'checkout_d'
        return '对准退房离店','checkout_left' if offset<0 else 'checkout_right'
    return '靠近退房离店','checkout_walk'


def event_target(frame, task):
    """只按当前任务提示接近蓝色目标，不把事件门或商人当交互点。"""
    if getattr(frame, 'shape', ())[:2] != (1080,1920):
        return None
    if ''.join(_read(frame,task,72,287,365,328)) != '与目标交互后进行随机事件':
        return None
    key = ''.join(_read(frame,task,920,540,970,585))
    option = ''.join(_read(frame,task,1050,537,1300,590))
    if key or option:
        if key == 'F' and option == '开启事件' and ''.join(_read(frame,task,870,505,1310,610)) == 'F开启事件':
            return '电话开启随机事件','f'
        return None
    marker = phone_marker(frame)
    if marker is None:
        return None
    offset,width = marker
    if width>=40 and 90<abs(offset)<=360:
        return '横移靠近电话', 'phone_a' if offset<0 else 'phone_d'
    if abs(offset) > 90:
        return '对准事件电话', 'phone_left' if offset < 0 else 'phone_right'
    return '靠近随机事件','event_step'


EVENT_CONTINUE = ('关闭事件增益展示', (960, 950))


def event_continue(frame, task, *, hud_visible=False):
    """仅由电话事件免费选牌确认后的短窗口调用，点击下方空白一次。"""
    if getattr(frame, 'shape', ())[:2] != (1080,1920):
        return None
    if any(_read(frame,task,*box) for box in (MODAL_TITLE, CHOICE_COST, CHOICE_LABEL)):
        return None
    if ''.join(_read(frame,task,*ROOM_TITLE)) in ('纪念品选择','礼宾卡选择','催化剂选择','商店','补给商店'):
        return None
    if ''.join(_read(frame,task,*SUMMARY_TITLE)) in ('退房离店','住宿中止','战斗失败'):
        return None
    bottom = ''.join(_read(frame,task,560,840,1360,1060))
    if any(word in bottom for word in ('购买','确认','消耗','领取','放弃','退出','挑战','兑换')):
        return None
    if any(word in bottom for word in ('点击空白','点击任意','点击屏幕','点击继续','轻触空白')):
        return EVENT_CONTINUE
    # 部分展示不写继续提示。只在 HUD 隐去、中央有内容且落点为空时补点。
    if hud_visible or _read(frame,task,72,287,365,328):
        return None
    title = ''.join(_read(frame,task,825,199,1100,275))
    if title not in ('已获得','获得增益','获得礼宾卡','获得催化剂','获得纪念品','获得效果'):
        return None
    # 留出鼠标悬停时的光标位置，落点左右不能有文字或按钮。
    for x in (840,1000):
        patch = frame[925:975,x:x+80,:3]
        if patch.mean()>125 or (patch.min(axis=2)>170).mean()>.02:
            return None
    return EVENT_CONTINUE


def phone_dialogue(frame, task, room):
    """只处理本房接通电话后的对白，未知选项留给玩家。"""
    if not room or getattr(frame, 'shape', ())[:2] != (1080, 1920):
        return None
    counter = _read(frame, task, 36, 88, 213, 185)
    if sorted(counter) != sorted(('进度', f'{room[0]}/{room[1]}')):
        return None
    speaker = ''.join(_read(frame, task, 565, 816, 840, 868))
    line = ''.join(_read(frame, task, 570, 864, 1390, 990))
    if not speaker or not line or any(w in line for w in ('消耗','支付','购买','扣除','花费','兑换')):
        return None
    advance = (960, 1004)
    if speaker == '地狱厨神' and '食肉者狂欢' in line and '减脂沙拉' in line and '您的选择是' in line:
        # 同一句对白先显示介绍，再显示选项。先核对完整选项区，禁止凭序号猜测。
        rows = ''.join(_read(frame, task, 1000, 400, 1820, 878)).replace('減','减')
        if rows in ('', '米'):
            return '电话对白·显示套餐选项', advance
        if rows == '食肉者狂欢减脂沙拉':
            first = ''.join(_read(frame, task, 1280, 488, 1710, 554))
            second = ''.join(_read(frame, task, 1280, 555, 1710, 630)).replace('減','减')
            if (first, second) == ('食肉者狂欢','减脂沙拉'):
                return '电话对白·食肉者狂欢', (1430, 521)
        return None
    if speaker == '希尔伯特旅馆' and '客房的座机响了' in line:
        return '电话对白·接听', advance
    if speaker == '地狱厨神' and '准备了两种套餐' in line:
        return '电话对白·午餐介绍', advance
    if '我需要充足的能量' in line and '食肉者狂欢' in line:
        return '电话对白·答复', advance
    if speaker == '地狱厨神' and '双份的肉汁' in line:
        return '电话对白·备餐', advance
    if speaker == '希尔伯特旅馆' and '香气扑鼻的烤肉' in line:
        return '电话对白·用餐', advance
    return None


def phone_marker(frame):
    """唯一蓝白图标相对角色前进线的偏差，接近后向左补偿越肩视角。"""
    import cv2
    b,g,r = cv2.split(frame[100:520,200:1700,:3].astype('int16'))
    mask = ((b>135)&(b-r>30)&(b>g)).astype('uint8')
    groups = cv2.morphologyEx(mask,cv2.MORPH_CLOSE,cv2.getStructuringElement(cv2.MORPH_RECT,(7,7)))
    targets = [(int(x+w//2)+200,int(w),int(n)) for x,y,w,h,n in cv2.connectedComponentsWithStats(groups)[2][1:]
               if 18<=w<=78 and 14<=h<=75 and .75*h<=w<=1.65*h and n>=150
               and (r[y:y+h,x:x+w]>145).sum()>90]
    if not targets:
        return None
    if len(targets) > 1:
        targets.sort(key=lambda t: t[2], reverse=True)
        if targets[0][2] < 3 * targets[1][2]:
            return None
    center,width,_ = targets[0]
    return center - max(710,min(845,935-4*width)),width


def choice_button(frame, task, kind: str) -> str | None:
    """三类选卡共用同一按钮。灰色只能选卡，金色必须读全 F 和确认。"""
    if (''.join(_read(frame, task, *ROOM_TITLE)) != kind + '选择'
            or _read(frame, task, *MODAL_TITLE)
            or _read(frame, task, *CHOICE_COST)):
        return None
    wings = [frame[972:1005, x:r, :3] for x, r in ((1580, 1670), (1764, 1848))]
    label = ''.join(_read(frame, task, *CHOICE_LABEL))
    if label == '确认' and all((part > 100).sum() < 20 for part in wings):
        return '选择'
    # 鼠标盖住“确认”时可能只读到 F；即使卡面高亮也不能提交。
    if label != 'F确认':
        return None
    for part in wings:
        b, g, r = part.mean(axis=(0, 1))
        if g <= 170 or r <= b + 8 or (part.max(axis=2) < 150).sum() >= 20:
            return None
    # 悬停时局部金色会变白，落点周围应仍为连续亮底。
    x, y = CHOICE_CONFIRM
    if frame[y-5:y+6, x-6:x+7, :3].min() < 150:
        return None
    key = frame[976:1000, 1677:1703, :3].min(axis=2)
    # 费用栏实录为空暗底，额外图标或 OCR 漏掉的价格也阻止确认。
    x, y, r, b = CHOICE_COST
    if .50 < (key < 98).mean() < .90 and frame[y:b, x:r, :3].max() < 120:
        return '确认'
    return None


SOUVENIR_CENTERS = ((516, 580), (965, 580), (1413, 580))


def souvenir_names(frame, task) -> tuple[str, str, str] | None:
    """读取三张免费纪念品的卡名文本。"""
    if not callable(getattr(task, 'ocr', None)):
        return None
    return tuple(''.join(_read(frame, task, x - 126, 390, x + 126, 485)) for x, _ in SOUVENIR_CENTERS)


def free_souvenir(frame, task, *, selected_x=None, team=None, preferred_tags=(), picked_tags=(), smart=None) -> tuple[str, tuple[int, int]] | None:
    """核实免费三选一页。

    默认兼容原版选择第一张；开启智能选卡或提供当前队伍时，自动规避负面纪念品并按流派打分，
    仅在目标卡高亮且其余两卡未高亮、同时 F 确认按钮有效时确认。
    """
    from src.daily_flow.modules.hotel_strategy import CFG_SMART_CARDS, choose_card_index, remember_selection

    shape = getattr(frame, 'shape', ())
    if (len(shape) != 3 or shape[:2] != (1080, 1920) or shape[2] < 3
            or not hasattr(frame, '__array_interface__') or not callable(getattr(task, 'ocr', None))):
        return None

    def light(x, y, r, b):
        return frame[y:b, x:r, :3].min(axis=2)

    # 三列说明纸面和键帽都已就位，排除进场和单卡飞出动画。
    for x, _ in SOUVENIR_CENTERS:
        key = light(x-24, 774, x+24, 804)
        if (not 55 <= (key > 120).sum() <= 340 or (key < 75).mean() < .20
                or (light(x-100, 530, x+100, 630) > 165).mean() < .60):
            return None
    if ''.join(_read(frame, task, 1345, 29, 1479, 87)) != '查看纪念品':
        return None

    target_idx = 0
    names = None
    strategy = None
    cfg = getattr(task, 'config', None) or {}
    active_team = team if team is not None else getattr(task, '_hotel_team', None)
    use_smart = smart if smart is not None else cfg.get(CFG_SMART_CARDS, active_team is not None)
    if selected_x is not None:
        columns = tuple(x for x, _ in SOUVENIR_CENTERS)
        if selected_x not in columns:
            return None
        target_idx = columns.index(selected_x)
    elif use_smart:
        names = souvenir_names(frame, task)
        if names:
            pref = preferred_tags or getattr(task, '_hotel_preferred_tags', ())
            picked = picked_tags or getattr(task, '_hotel_picked_tags', ())
            choice = choose_card_index('纪念品', names, team=active_team, preferred_tags=pref,
                                       picked_tags=picked, fallback_index=0)
            target_idx = choice.index
            if choice.used_strategy:
                strategy = choice

    # 金色稀有度本身也会亮边，不能单看卡面颜色；同时核对按钮能否确认。
    def lit_edge(x):
        edge = light(x, 270, x+32, 403)
        # 细白光在缩放后只剩几列。核对沿纵向延伸的高光，排除局部金纹。
        return ((edge > 179).sum() > 700 or
                ((edge > 179).any(axis=1).sum() >= 110 and (edge > 220).sum(axis=0).max() >= 55))
    edges = [lit_edge(x) for x in (338, 654, 784, 1111, 1237, 1577)]
    other_edges = [v for i, v in enumerate(edges) if i // 2 != target_idx]
    if any(other_edges):
        return None
    target_edges = edges[target_idx * 2:target_idx * 2 + 2]
    button = choice_button(frame, task, '纪念品')
    if selected_x is None and button == '选择' and not any(target_edges):
        point = SOUVENIR_CENTERS[target_idx]
        remember_selection(task, '纪念品', point[0], names, target_idx)
        info_set = getattr(task, 'info_set', None)
        if strategy is not None and callable(info_set):
            info_set('旅馆选卡策略', strategy.reason)
        return '选择纪念品', point
    if button == '确认' and all(target_edges):
        return '确认纪念品', CHOICE_CONFIRM
    return None
