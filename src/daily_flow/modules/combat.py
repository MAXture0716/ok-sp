"""国服 PC 单场战斗。局部视觉判定与独立短按控制。"""
from sys import exc_info
from threading import Event, Lock, Timer

import numpy as np
from src.resolution import supported_size

HUD_NEEDS = tuple('combat_' + k for k in (
    'clock', 'objective', 'boss', 'e_key', 'guard_hint', 'shift', 'lock_hint',
))
NEEDS = HUD_NEEDS + ('combat_e_lit', 'combat_q_key', 'combat_q_lit', 'combat_q_alt')
_Y, _X = np.ogrid[-45:46, -45:46]
_RADIUS = _X**2 + _Y**2
_RING = (_RADIUS > 35**2) & (_RADIUS < 44**2)
RECEIPT_WINDOW = .8
HOTEL_FRAME_SECONDS = .25
HOTEL_HUD_SECONDS = 25
HOTEL_HUD_TIMEOUT = '旅馆战斗画面未恢复，已松键，未确认战斗结果'
DONE_MARKS = ('objective_done', 'objective_done_1', 'objective_done_2',
              'objective_done_3', 'objective_done_4', 'objective_done_5')


def _ultimate_lit(frame, dx, dy):
    x, y = 1694+dx, 975+dy
    icon = frame[y-45:y+46, x-45:x+46, :3].astype(np.int16)
    # 本角色 Q 在演出后会更换图案。须同时命中模板、白色主体及分布在多侧的外环。
    if np.count_nonzero(icon[18:72, 18:72].min(axis=2) > 180) < 260:
        return False
    b, g, r = (icon[:, :, i] for i in range(3))
    orange = _RING & (r > 207) & (r-g > 44) & (g-b > 16)
    if np.count_nonzero(orange) < 120:
        return False
    return sum(np.count_nonzero(orange[a:a+45, b:b+45]) >= 12
               for a in (0, 46) for b in (0, 46)) >= 3


SINGLE = '允许无计时单目标（0/1）'
SINGLE_MARKS = ('single_active', 'single_active_alt', 'single_done', 'single_done_alt')
PARRY_MARKS = ('combat_parry_bright', 'combat_parry_dark')
PARRY_PARTS = ('combat_parry_icon', 'combat_parry_text')
DODGE_PARTS = ('combat_dodge_key', 'combat_dodge_text')
# 中央提示淡入时先以约 0.8 倍出现，数帧内放大到原尺寸（#76 录像逐帧测得）。按键与字样须在同一比例下命中。
PROMPT_SCALES = (1.0, .95, .9, .85, .8)


def _scaled(hit):
    return getattr(hit, 'scaled', False) is True


def _center_prompt(hit, parts, key_box, text_box, key_threshold, text_threshold):
    """中央按键在上、动作字样在下，水平居中对齐。任一部件单独出现都不算提示。

    只有声明 scaled 的 hit（frame_hit）才做多比例匹配；旅馆选门等其他调用方仍只匹配原尺寸。
    """
    for scale in PROMPT_SCALES if _scaled(hit) else (1.0,):
        extra = {} if scale == 1.0 else {'scale': scale}
        key = hit(parts[0], *key_box, threshold=key_threshold, **extra)
        if not key:
            continue
        text = hit(parts[1], *text_box, threshold=text_threshold, **extra)
        if text and abs(key[0]-text[0]) <= 5 and 22 <= text[1]-key[1] <= 37:
            return True
    return False


def center_parry(hit):
    # 仅匹配固定的鼠标右键图标和下方文字，避开两者之间的角色衣服或火光。
    # 战斗循环（frame_hit）：字样在火光和淡入中常只有 0.55～0.75，非提示画面录像最高约 0.34，
    # 故字样门槛取 0.60，图标仍须 0.90。旅馆选门等原尺寸调用方保持修改前的区域和 0.75 门槛。
    text = ((940, 720, 981, 751), .60) if _scaled(hit) else ((940, 723, 981, 751), .75)
    if _center_prompt(hit, PARRY_PARTS, (947, 689, 973, 721), text[0], .90, text[1]):
        return True
    # 保留旧包中已确认的、同时包含图标和文字的亮底和暗底模板。
    return any(hit(name, 920, 668, 1001, 770, threshold=threshold)
               for name, threshold in zip(PARRY_MARKS, (.94, .88)))


HOTEL_DODGE = 'Shift 闪避（时缓中央提示）'


def hotel_center_dodge(frame, task):
    """在已有中央化解提示附近查找上下对齐的 Shift 和闪避，忽略右侧常驻键位。"""
    import cv2
    from unicodedata import normalize
    if not callable(getattr(task, 'ocr', None)):
        return False
    crop = frame[664:790, 880:1040, :3]
    # 先检查中央两行是否都有浅色文字笔画。普通场景无需逐帧跑文字检测。
    gray = cv2.cvtColor(crop[:, 40:120], cv2.COLOR_BGR2GRAY)
    strokes = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, np.ones((7, 7), np.uint8))
    ink = (strokes > 45) & (gray > 145)
    if min(ink[20:56].sum(), ink[56:94].sum()) < 24:
        return False
    zoom = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    words = task.ocr(frame=zoom, threshold=.85, log=False, screenshot=False) or ()
    if len(words) != 2:
        return False
    key, label = sorted(words, key=lambda w: w.y)
    def text(word):
        return ''.join(normalize('NFKC', word.name).split()).casefold()
    if text(key) != 'shift' or text(label) != '闪避':
        return False
    x, y = key.x + key.width/2, key.y + key.height/2
    u, v = label.x + label.width/2, label.y + label.height/2
    return (abs(x-160) <= 28 and abs(u-160) <= 28 and abs(x-u) <= 20
            and 42 <= y <= 122 and 106 <= v <= 190 and 32 <= v-y <= 100)


def center_dodge(hit):
    # 中央「Shift」键帽与下方「闪避」。常驻说明「闪避 [Shift]」在右侧 HUD、字样在键帽左侧，
    # 靠中央搜索区和「字样在下方」排除。居中出现「键帽在上、闪避在下」的其他界面（如教程）会被误认，未验证。
    # 非提示画面录像中键帽最高约 0.47、字样约 0.49。只在战斗循环（frame_hit）中启用，旅馆选门不参与。
    return _scaled(hit) and _center_prompt(hit, DODGE_PARTS, (922, 686, 998, 724), (936, 721, 985, 750), .80, .60)


def frame_hit(frame, features):
    """run_combat 与回放共用的局部匹配。scale 仅供中央提示的淡入缩放，仍交给 OK 的 find_feature。"""
    from src.daily_flow.template_match import Feature, unique_hit, valid_point

    def hit(name, x, y, r, b, threshold=.90, scale=1.0):
        feature = Feature('sp_auto_'+name, (x/1920, y/1080, r/1920, b/1080))
        if scale == 1.0:
            return unique_hit(frame, features, feature, threshold)
        if scale not in PROMPT_SCALES or not features.check_size(frame) or not features.feature_exists(feature.name):
            return None
        import cv2
        template = cv2.resize(features.feature_dict[feature.name].mat, None, fx=scale, fy=scale,
                              interpolation=cv2.INTER_AREA)
        h, w = frame.shape[:2]
        if (template.shape[0] > (b-y)*h/1080 or template.shape[1] > (r-x)*w/1920
                or max(v[0] for v in cv2.meanStdDev(template)[1]) < 5):
            raise RuntimeError('无效视觉模板')
        hits = features.find_feature(frame, feature.name, threshold=threshold, x=x/1920, y=y/1080,
                                     to_x=r/1920, to_y=b/1080, limit=2, template=template) or ()
        # 与 unique_hit 相同：同一区域多处命中属于冲突画面，越界命中不算。
        if len(hits) > 1:
            raise RuntimeError('视觉目标存在多个匹配')
        if not hits:
            return None
        box = hits[0]
        if (box.width <= 0 or box.height <= 0 or not (x*w/1920 <= box.x and box.x+box.width <= r*w/1920
                                                         and y*h/1080 <= box.y and box.y+box.height <= b*h/1080)):
            return None
        point = (round((box.x+box.width/2)*1920/w), round((box.y+box.height/2)*1080/h))
        return point if valid_point(point) else None
    hit.scaled = True
    return hit


def _timed_objective(hit):
    # 同一行的字在浅色天空前会加深描边。两种底色均须同时看到计时器。
    return (hit('combat_objective', 54, 235, 275, 308, threshold=.67)
            or hit('combat_objective_light', 54, 235, 275, 308, threshold=.78))


def training_visible(frame, hit):
    """历练入口和战斗循环共享同一套限时目标条件。"""
    return bool(hit('combat_clock', 870, 140, 999, 214, threshold=.74)
                and _timed_objective(hit)
                and hit('combat_e_key', 1740, 870, 1855, 928, threshold=.71))


class Player:
    def __init__(self, prompts=None, *, extra_objective=None, timed_only=False, read_dodge=False):
        self.read_dodge = read_dodge and timed_only
        self.extra_objective = extra_objective
        self.timed_only = timed_only
        # 只接受另行确认过的短时预警模板及其局部搜索区，不把常驻操作说明当成时机。
        self.prompts = {}
        for name, box in (prompts or {}).items():
            x, y, right, bottom = box
            if (name not in ('parry', 'dodge') or not all(type(n) is int for n in box)
                    or not (0 <= x < right <= 1920 and 0 <= y < bottom <= 1080)
                    or (right-x)*(bottom-y) > 256000):
                raise ValueError('战斗预警需指定已核实的局部区域')
            self.prompts[name] = tuple(box)

    def step(self, frame, task, hit):
        unknown = dict(page='unknown', label='未确认限时战斗', ultimate_ready=False,
                       skill_ready=False, parry=False, dodge=False)
        if (frame is None or len(frame.shape) != 3 or frame.shape[:2] != (1080, 1920)
                or frame.shape[2] < 3):
            return unknown

        def find(name, x, y, r, b, threshold):
            return hit('combat_'+name, x, y, r, b, threshold=threshold)

        # Optional local proof; this bundle does not invent these assets.
        for key, label in (('settlement', '已识别结算'), ('error', '已识别异常页'),
                           ('cinematic', '已识别技能演出')):
            if find(key, 700, 120, 1220, 600, .95):
                return dict(unknown, page=key, label=label)

        # Matched locally against a verified completion mark, not generic HUD text.
        if any(find(key, 54, 235, 395, 308, .97) for key in DONE_MARKS):
            return dict(unknown, page='settlement', label='已识别目标完成')

        # 单目标仅接受已观察到的完整标题和数字；不能从常驻按键提示推断正在战斗。
        timed = bool(find('clock', 870, 140, 999, 214, .74))
        if timed:
            if not (_timed_objective(hit)
                    or find('boss', 54, 235, 275, 308, .80)
                    or (self.extra_objective and self.extra_objective(frame))):
                return unknown
        else:
            if self.timed_only or getattr(task, 'config', {}).get(SINGLE) is not True:
                return unknown
            def count_mark(keys):
                return any(find(k, 200, 243, 291, 298, .89) for k in keys)
            if count_mark(SINGLE_MARKS[2:]):
                return dict(unknown, page='settlement', label='单目标已完成，停止战斗')
            if not find('objective', 54, 235, 275, 308, .67) or not count_mark(SINGLE_MARKS[:2]):
                return unknown
        key = find('e_key', 1740, 870, 1855, 928, .71)
        if not key:
            return unknown
        dx, dy = key[0]-1768, key[1]-897
        if min(abs(dx), abs(dx-60)) > 8 or abs(dy) > 5:
            return unknown

        def right(name, box, threshold):
            x, y, r, b = box
            return find(name, x+dx, y+dy, min(1920, r+dx), b+dy, threshold)

        # 同步平移的两种 HUD 布局。右侧说明只能证明所处场景。
        lock_hint = right('lock_hint', (1780, 528, 1859, 571), .76)
        config = getattr(task, 'config', {})
        center = config.get(OPTIONAL['parry']) is True and center_parry(hit)
        if self.timed_only:
            center_shift = self.read_dodge and not center and hotel_center_dodge(frame, task)
        else:
            center_shift = config.get(OPTIONAL['dodge']) is True and center_dodge(hit)
        if not (center or center_shift or right('shift', (1767, 614, 1856, 655), .67)
                or right('shift_key', (1789, 608, 1860, 660), .80)
                or right('guard_hint', (1780, 568, 1859, 616), .73)
                or lock_hint):
            return unknown
        parry, dodge = (bool(name in self.prompts and find(name+'_prompt', *self.prompts[name], .94))
                         for name in ('parry', 'dodge'))
        # 简化模式时缓：必须是居中鼠标右键图案和「化解」，或居中 Shift 键帽和「闪避」。背景闪光不参与判断。
        parry |= center
        dodge |= center_shift
        if parry and dodge:
            return unknown
        state = dict(page='combat', label='限时战斗' if timed else '单目标战斗', timed=timed,
                     layout=(0 if abs(dx) <= 8 else 60), lock_hint=bool(lock_hint),
                     parry=parry, dodge=dodge)
        # 旅馆使用简化模式。保留 E 键布局核验，跳过每帧手动技能亮暗检测。
        if self.timed_only:
            return dict(state, ultimate_ready=False, skill_ready=False,
                        ultimate_dim=False, skill_dim=False)
        e = right('e_lit', (1775, 834, 1844, 909), .77)
        lit = frame[845+dy:899+dy, 1781+dx:1835+dx, :3].min(axis=2) > 180
        white = np.count_nonzero(lit)
        skill = bool(e and white > 220)
        # 图标漏检不等于冷却。较低阈值只用于交叉确认暗态，不能触发输入。
        skill_dim = bool(white <= 160 and (e or right('e_lit', (1775, 834, 1844, 909), .62)))
        alternate = right('q_alt', (1656, 922, 1738, 1019), .76)
        ultimate = bool(not alternate and _ultimate_lit(frame, dx, dy)
                        and right('q_key', (1639, 951, 1683, 1003), .76)
                        and right('q_lit', (1656, 922, 1738, 1019), .84))
        return dict(state, ultimate_ready=ultimate, skill_ready=skill,
                    skill_dim=skill_dim, ultimate_dim=bool(alternate))


ATTACK = '左键长按普攻'
LOCK_ONCE = '开场按一次中键锁敌（请从未锁定开始）'
OPTIONAL = {'parry': '右键格挡（时缓中央化解提示）', 'dodge': 'Shift 闪避（需本地预警模板）'}
# 选项名是已保存配置的键，沿用旧名；是否改名由维护者决定。界面说明写清现状。
DODGE_DESCRIPTION = ('识别画面中央「Shift」键帽与下方「闪避」字样后短按一次 Shift。识别模板已随包提供，'
                     '无需本地预警模板；如另有本地预警模板，两者任一命中即响应。闪避是否成功未核验。')
KEYS = {'lock': ('middle', .05), 'parry': ('right', .045), 'dodge': ('shift', .045), 'ultimate_ready': ('q', .05),
        'skill_ready': ('e', .05), 'attack': ('left', .10)}


def prompt_regions(features, config):
    regions = {}
    for name, option in OPTIONAL.items():
        key = 'sp_auto_combat_'+name+'_prompt'
        if config.get(option) is not True:
            continue
        if name == 'parry' and any(all(features.feature_exists('sp_auto_'+k) for k in group)
                                   for group in (PARRY_PARTS, PARRY_MARKS)):
            continue
        # 随包闪避模板齐全时不再要求本地模板；用户自备的本地模板仍会加入，两者任一命中即可。
        if (name == 'dodge' and not features.feature_exists(key)
                and all(features.feature_exists('sp_auto_'+k) for k in DODGE_PARTS)):
            continue
        if not features.feature_exists(key):
            raise RuntimeError('缺少已核验的预警模板：'+key)
        mark = features.feature_dict[key]
        x, y = round(mark.x), round(mark.y)
        if mark.width < 12 or mark.height < 12:
            raise RuntimeError('战斗预警模板过小')
        regions[name] = (max(0, x-18), max(0, y-18),
                         min(1920, x+round(mark.width)+18), min(1080, y+round(mark.height)+18))
    return regions


# 化解/闪避提示时序。均为 AI 默认值，真实可格挡时间窗待录像或实机核对。
PROMPT_PAIR = .15   # 两次看到同一提示的最大间隔；容许中间漏检一两帧，单帧闪光不触发
PROMPT_CLEAR = .10  # 已响应的提示至少连续消失两帧且达到该时长，才算本段结束并恢复普攻
PROMPT_STALE = .50  # 超过该时长未见提示（如断帧、演出），旧段落作废，与旅馆断帧阈值一致


class Decision:
    """每个确认过的亮起状态仅触发一次。过场丢失 HUD 不视作技能重新就绪。"""
    def __init__(self):
        self.previous = None
        self.consumed = {}
        self.locked_until = {}
        self.until = 0
        self.opening = True
        # 提示 -> [最近看到的时间, 本段是否已派发, 已响应后连续消失的帧数]
        self.prompts = {}

    def attempted(self, flag, now):
        if flag in SkillEvidence.FLAGS:
            self.locked_until[flag] = now + RECEIPT_WINDOW

    def interrupt(self):
        self.previous = None
        # 中断不能作为连续暗态的证据，也不能解除已派发技能的锁定。
        self.consumed = dict.fromkeys(self.consumed, 0)
        # 未确认的单次提示不跨越中断配对；已响应的段落保留，交由超时作废。
        self.prompts = {k: [seen, True, 0] for k, (seen, answered, _) in self.prompts.items() if answered}

    def _prompt(self, flag, state, now):
        """返回 'fire'、'hold'（暂停其他动作等待确认或消失）或 None。"""
        record = self.prompts.get(flag)
        if record and now - record[0] > PROMPT_STALE:
            del self.prompts[flag]
            record = None
        if state[flag]:
            if record and (record[1] or now - record[0] <= PROMPT_PAIR):
                fire = not record[1]
                self.prompts[flag] = [now, True, 0]
                return 'fire' if fire else 'hold'
            self.prompts[flag] = [now, False, 0]
            return 'hold'
        if not record:
            return None
        if not record[1]:
            if now - record[0] <= PROMPT_PAIR:
                return 'hold'
            del self.prompts[flag]
            return None
        record[2] += 1
        if record[2] >= 2 and now - record[0] >= PROMPT_CLEAR:
            del self.prompts[flag]
            return None
        return 'hold'

    def next_action(self, state, config, now):
        if state['page'] != 'combat' or all(state.get(k) for k in OPTIONAL):
            # 化解与闪避同时出现属于矛盾画面，不能作为任一提示的证据。
            self.interrupt()
            return None
        previous, self.previous = self.previous, state
        changed = previous and any(state.get(k) != previous.get(k) for k in ('layout', 'timed'))
        if changed:
            # 旧布局的未确认提示不拼到新布局；本帧作为新布局的首个样本，下一帧一致才响应。
            # 已派发的同段提示保留，避免切换后重复响应。
            self.consumed = dict.fromkeys(self.consumed, 0)
            self.prompts = {k: v for k, v in self.prompts.items() if v[1]}
        for flag in () if changed else tuple(self.consumed):
            dim = state.get(flag.replace('_ready', '_dim')) is True
            if state[flag] or not dim or now < self.locked_until.get(flag, 0):
                self.consumed[flag] = 0
                continue
            self.consumed[flag] += 1
            if self.consumed[flag] >= 3:
                del self.consumed[flag]
        # 提示每帧都要记录，按 OPTIONAL 顺序优先化解；关闭的选项不留证据。
        # 两种提示同帧出现已在上面按矛盾处理，故一帧至多派发一种。
        # 相邻帧交替出现两种提示也属矛盾：看到一种时，另一种尚未确认的证据作废。已派发的段落不受影响。
        for flag, other in (('parry', 'dodge'), ('dodge', 'parry')):
            record = self.prompts.get(flag)
            if state.get(other) and record and not record[1]:
                del self.prompts[flag]
        fire, hold = None, False
        for flag, option in OPTIONAL.items():
            if config.get(option) is not True:
                self.prompts.pop(flag, None)
                continue
            result = self._prompt(flag, state, now)
            if result == 'fire':
                fire = flag
            hold |= result is not None
        if changed or not previous:
            return None
        # 常驻提示不能证明玩家尚未锁定。只响应用户显式要求的单次开场动作。
        if self.opening:
            self.opening = False
            if (config.get(LOCK_ONCE) is True and state.get('lock_hint') and previous.get('lock_hint')
                    and not hold and not any(state[k] for k in OPTIONAL)):
                self.until = now + .16
                return 'lock'
        if fire:
            self.until = now + .16
            return fire
        if hold:
            # 提示待确认或尚未确认消失：普攻和技能都让位，run_combat 会先松开左键。
            return None
        for flag, option in (('ultimate_ready', '大招 Q'), ('skill_ready', '技能 E')):
            if config.get(option) is not True or not state[flag]:
                continue
            if flag in self.consumed:
                continue
            if not previous[flag] or now < self.until:
                return None
            self.consumed[flag] = 0
            self.attempted(flag, now)
            self.until = now + (.40 if flag == 'ultimate_ready' else .16)
            return flag
        if config.get(ATTACK) is True and now >= self.until:
            return 'attack'
        return None


class SkillEvidence:
    """Dispatch and receipt are different. No release proof exists in this bundle."""
    FLAGS = {'ultimate_ready': '大招 Q', 'skill_ready': '技能 E'}

    def __init__(self):
        self.pending = {}
        self.attempts = dict.fromkeys(self.FLAGS, 0)
        self.unknown = dict.fromkeys(self.FLAGS, 0)

    def attempted(self, flag, now):
        if flag not in self.FLAGS:
            return
        if flag in self.pending:
            raise RuntimeError('同一技能仍在等待回执，未重复提交')
        self.attempts[flag] += 1
        self.pending[flag] = now

    def close(self, flag):
        if flag in self.pending:
            del self.pending[flag]
            self.unknown[flag] += 1

    def observe(self, state, now):
        for flag, started in tuple(self.pending.items()):
            if state['page'] != 'combat' or now-started >= RECEIPT_WINDOW:
                self.close(flag)

    def finish(self):
        for flag in tuple(self.pending):
            self.close(flag)

    def report(self):
        return '；'.join(f'{label}：尝试{self.attempts[flag]}，回执不明{self.unknown[flag]}，'
                         f'待核{int(flag in self.pending)}'
                         for flag, label in self.FLAGS.items())


def _controller(native, guard, on_attempt=None):
    # OK 的 _key_controller('left') 表示键盘左方向，左右鼠标复用其鼠标映射。
    # The child-session adapter performs foreground, cursor and manual-key checks
    # inside the child session; host Win32 helpers must not be called for it.
    guard()
    native.point = None
    if hasattr(native, '_wait_keys_clear'):
        native._wait_keys_clear(guard)
    else:
        native.clickable()
    if getattr(native, 'is_child_session', False):
        def child_controller(button):
            pair = native._key_controller(button)
            guard()
            if on_attempt:
                on_attempt()
            return pair
        native.manual_keys_pressed()
        return child_controller
    import win32api
    import win32gui
    if any(win32api.GetAsyncKeyState(k) & 0x8000 for k in (69, 81)):
        raise RuntimeError('检测到手动技能按键，停止战斗任务')
    def controller(button):
        if button not in ('left', 'right', 'middle'):
            pair = native._key_controller(button)
        else:
            from pynput import mouse
            import time
            pair = mouse.Controller(), native.get_mouse_button(button)
            for attempt in range(4):
                pos = win32gui.GetCursorPos()
                x, y = win32gui.ScreenToClient(native.target, pos)
                in_client = 0 <= x < native.size[0] and 0 <= y < native.size[1]
                if in_client:
                    if win32gui.WindowFromPoint(pos) != native.target:
                        raise RuntimeError('鼠标所在位置被其他窗口遮挡，停止战斗任务')
                    break
                if attempt < 3 and hasattr(native, 'move'):
                    cx, cy = native.size[0] // 2, native.size[1] // 2
                    center = win32gui.ClientToScreen(native.target, (cx, cy))
                    get_abs = getattr(getattr(native, 'capture', None), 'get_abs_cords', None)
                    if ((get_abs is None or tuple(get_abs(cx, cy)) == center)
                            and win32gui.WindowFromPoint(center) == native.target):
                        native.point = None
                        native.move(cx, cy)
                        time.sleep(.2)
                        guard()
                        continue
                raise RuntimeError('鼠标不在游戏客户区，停止战斗任务')
        guard()
        if on_attempt:
            on_attempt()
        return pair
    return controller


def send_action(native, flag, guard, *, on_attempt=None):
    from src.daily_flow.key_runtime import hold_keys
    key, seconds = KEYS[flag]
    hold_keys(_controller(native, guard, on_attempt), (key,), seconds, guard)


class AttackHold:
    """仅在新帧持续确认普攻时延长按住时间。失去新帧时由独立计时器松键。"""
    def __init__(self, timer_factory=Timer):
        self.timer_factory = timer_factory
        self.lock = Lock()
        self.release_call = None
        self.timer = None
        self.error = None
        self.starting = False
        self.restart_at = 0
        self.renew_until = 0

    def start(self, native, guard):
        from time import monotonic
        guard()
        with self.lock:
            if self.error:
                raise RuntimeError('普攻释放失败，停止战斗任务') from self.error
            if self.starting or monotonic() < self.restart_at:
                return False
            if self.release_call is not None:
                self.renew_until = monotonic() + KEYS['attack'][1]
                return False
            self.renew_until = 0
            device, code = _controller(native, guard)('left')
            release = lambda: device.release(code)
            expired = Event()
            def expire():
                expired.set()
                with self.lock:
                    if self.release_call is not release:
                        return
                    remaining = self.renew_until - monotonic()
                    if remaining > 0 and not self.starting:
                        try:
                            follow = self.timer_factory(remaining, expire, args=())
                            follow.daemon = True
                            self.timer = follow
                            follow.start()
                            return
                        except Exception as error:
                            self.error = error
                    self._release_locked(release)
            timer = self.timer_factory(KEYS['attack'][1], expire, args=())
            timer.daemon = True
            self.timer = timer
            self.starting = True
        dispatched = completed = False
        try:
            timer.start()
            guard()
            with self.lock:
                if expired.is_set() or self.timer is not timer:
                    return False
                self.release_call = release
                dispatched = True
            # 后端可能阻塞。不要持锁调用，否则计时线程也无法尝试松键。
            device.press(code)
            completed = True
            return True
        finally:
            with self.lock:
                self.starting = False
                if not dispatched:
                    if self.timer is timer:
                        self.timer = None
                        timer.cancel()
                elif not completed or self.release_call is None:
                    # 若按下调用晚于计时器的松键返回，需在调用结束后再次确保松键。
                    self.release_call = release
                    self._release_locked(release)

    def _release_locked(self, expected=None):
        from time import monotonic
        if self.release_call is None or (expected is not None and expected is not self.release_call):
            return
        release = self.release_call
        timer, self.timer = self.timer, None
        try:
            release()
        except Exception as error:
            self.error = error
        else:
            self.release_call = None
            # 太快重按会被游戏吞掉；用户实机反馈的部分角色不普攻。
            # 留出可感知的间隔后仍保持“只在新帧确认时续按”。
            self.restart_at = monotonic() + .12
        finally:
            if timer is not None:
                timer.cancel()

    def stop(self):
        with self.lock:
            if self.starting and self.release_call is None:
                self.timer = None
            self._release_locked()
            if self.release_call is not None:
                # Retry only the same owned release, never another press.
                self._release_locked()
        self.check()

    def check(self):
        with self.lock:
            if self.error:
                raise RuntimeError('普攻释放失败，停止战斗任务') from self.error


def _hotel_handoff(frame, task):
    """仅提示外层重新采样。战斗横幅、选卡标题都不能证明整趟旅馆已通关。"""
    from src.daily_flow.ocr import read_region_words as _read
    from src.daily_flow.modules.hotel_special import BATTLE_TITLE, ROOM_TITLE, checkout_prompt
    from src.daily_flow.modules.hotel_door import room_prompt
    if not callable(getattr(task, 'ocr', None)):
        return None
    if _read(frame, task, 790, 225, 1160, 373) == ('战斗胜利',):
        return '看到战斗胜利横幅'
    if _read(frame, task, *BATTLE_TITLE) == ('战斗失败',):
        return '看到战斗失败提示'
    if _read(frame, task, 1345, 29, 1479, 87) in (('查看催化剂',), ('查看礼宾卡',)):
        return '看到战后选卡标题'
    if _read(frame, task, *ROOM_TITLE) == ('纪念品选择',):
        return '看到纪念品选择标题'
    if checkout_prompt(frame,task):
        return '看到交互后结算本局提示'
    if room_prompt(frame, task):
        return '看到旅馆房号和选门提示'
    return None


def should_hold_training_attack(training, entered, action, clock_visible):
    """历练限时战斗：计时仍在的新帧已证实战斗未结束，不因其它 HUD 短失而松键。"""
    return bool(training and entered and action is None and clock_visible)


def run_combat(task, native, lease, journal, *, training=False, extra_objective=None,
               allow_manual_skills=True, hotel=False):
    """旅馆由外层先核实简化模式；此处仅处理本房限时战斗，不操作战后页面。"""
    from time import monotonic
    from src.daily_flow.key_runtime import check_key_runtime
    from src.daily_flow.frame_gate import FrameGate
    gate, decision, evidence = FrameGate(), Decision(), SkillEvidence()
    features = task.executor.feature_set
    player = None
    deadline = monotonic() + min(900, max(10, int(task.config['总超时（秒）'])))
    last_pair = last_seen = last_clock = monotonic()
    stale_frames = capture_gaps = 0
    next_handoff_check = 0
    entered = False
    first_mode = None
    total = 0
    parries = dodges = dodge_prompts = 0
    previous_dodge = False
    attacks = held_frames = 0
    lost = False
    prompts = 0
    previous_prompt = False

    def guard():
        exit_policy = getattr(task, 'check_exit_policy', None)
        if exit_policy is not None:
            exit_policy()
        lease.assert_valid()
        check_key_runtime(task)
        if monotonic() >= deadline:
            raise RuntimeError('限时战斗任务达到总超时')
        native.check()

    attack_hold = AttackHold()
    # 历练寻敌实验：默认关闭；开启也只记录意图，不发送任何输入。旅馆和独立战斗不创建。
    nav = None
    if training and not hotel:
        from src.daily_flow.modules import training_combat_nav
        if task.config.get(training_combat_nav.OPTION) is True:
            nav = training_combat_nav.ShadowRecorder(task)
    previous_frame = None
    last_report = None
    try:
        while True:
            guard()
            attack_hold.check()
            raw = task.next_frame()
            recognition_start = monotonic()
            if raw is not None and raw is previous_frame:
                raise RuntimeError('重复的画面对象，停止输入')
            previous_frame = raw
            frame = gate.accept(raw, task.executor, client_size=native.size)
            guard()
            if (frame.shape[:2] != (1080, 1920) or not supported_size(native.size)
                    or task.executor.method.hwnd_window is not native.hwnd_window
                    or native.hwnd_window.hwnd != native.target):
                raise RuntimeError('战斗窗口或客户区发生变化')
            if player is None:
                required = HUD_NEEDS if hotel else NEEDS
                if not features.check_size(frame) or not all(features.feature_exists('sp_auto_'+k) for k in required):
                    raise RuntimeError('缺少本地限时战斗模板')
                if not hotel and task.config.get(SINGLE) is True and not all(
                        features.feature_exists('sp_auto_combat_'+k) for k in SINGLE_MARKS):
                    raise RuntimeError('单目标战斗模板不完整')
                regions_config = task.config
                read_dodge = False
                if hotel:
                    regions_config = dict(task.config)
                    enabled = task.config.get(HOTEL_DODGE, task.config.get(OPTIONAL['dodge'])) is True
                    template = enabled and features.feature_exists('sp_auto_combat_dodge_prompt')
                    regions_config[OPTIONAL['dodge']] = template
                    read_dodge = enabled and not template
                    if enabled:
                        task.info_set('闪避提示', '本地预警模板' if template else '中央 Shift + 闪避文字识别')
                prompts_config = prompt_regions(features, regions_config)
                player = Player(prompts_config, extra_objective=extra_objective, timed_only=hotel,
                                read_dodge=read_dodge)

            hit = frame_hit(frame, features)

            state = player.step(frame, task, hit)
            guard()
            now = monotonic()
            if hotel and state['page'] == 'combat' and now - recognition_start > HOTEL_FRAME_SECONDS:
                # OCR 冷启动或阻塞期间画面已过期。松键，重新等待相邻新帧。
                attack_hold.stop()
                decision.interrupt()
                stale_frames += 1
                if stale_frames == 1:
                    task.info_set('旅馆战斗识别耗时', f'{now-recognition_start:.3f} 秒，已松键等待新帧')
                if now - last_pair > HOTEL_HUD_SECONDS:
                    return HOTEL_HUD_TIMEOUT
                task.sleep(.02)
                continue
            evidence.observe(state, now)
            if nav is not None:
                nav.record(state, now)
            if state['page'] in ('settlement', 'error'):
                return state['label'] + '，已停止单场任务'
            if state['page'] == 'combat':
                if hotel:
                    # 与 main 的 Decision.prompts 对齐：短时漏检仍属同一段，已结束或超时的旧记录才另起一段。
                    enabled = {
                        'parry': task.config.get(OPTIONAL['parry']) is True,
                        'dodge': regions_config[OPTIONAL['dodge']] or read_dodge,
                    }
                    for flag, label, counter in (('parry', '化解提示段数', 'prompts'),
                                                 ('dodge', '闪避提示段数', 'dodge_prompts')):
                        if not enabled[flag] or not state.get(flag):
                            continue
                        record = decision.prompts.get(flag)
                        if record is not None and now - record[0] <= PROMPT_STALE:
                            continue
                        if flag == 'parry':
                            prompts += 1
                            task.info_set(label, prompts)
                        else:
                            dodge_prompts += 1
                            task.info_set(label, dodge_prompts)
                elif state['parry'] and not previous_prompt:
                    prompts += 1
                    task.info_set('化解提示段数', prompts)
                previous_prompt = state['parry']
                if not hotel and state['dodge'] and not previous_dodge:
                    dodge_prompts += 1
                    task.info_set('闪避提示段数', dodge_prompts)
                previous_dodge = state['dodge']
            options = task.config
            if hotel or not allow_manual_skills:
                options = dict(options, **{'大招 Q': False, '技能 E': False})
            if hotel:
                options[OPTIONAL['dodge']] = regions_config[OPTIONAL['dodge']] or read_dodge
            # OK 的 sleep/next_frame 可能等到恢复后才返回。长时间断帧前的识别不能作第二帧依据。
            if hotel and entered and now - last_seen > HOTEL_FRAME_SECONDS:
                if state['page'] == 'combat' and decision.previous is not None:
                    capture_gaps += 1
                decision.interrupt()
            if hotel and state['page'] == 'combat':
                # 单帧持续可见也可能始终无法派发。仅同布局的相邻新帧续期。
                previous = decision.previous
                if previous and all(previous.get(k) == state.get(k) for k in ('layout', 'timed')):
                    last_pair = now
                elif now - last_pair > HOTEL_HUD_SECONDS:
                    return HOTEL_HUD_TIMEOUT
            action = decision.next_action(state, options, now)
            # 长时缓期间背景变化会让化解文字短暂漏检。与防御重置共用三帧消失条件，
            # 避免在同一提示中插入普攻，同时允许切换到另一种已确认的防御提示。
            if hotel and action == 'attack' and any(k in decision.consumed for k in OPTIONAL):
                action = None
            # 实机 21:44–21:45：限时战斗的计时仍连续可见，但其它 HUD 模板短暂缺失时，
            # state 会降为 unknown 并返回 None，旧逻辑随即松开普攻 5–7 秒。
            # 计时器是新帧上的正向战斗证据；此时对已进入的战斗保持普攻（不发送技能或新目标）。
            clock_visible = bool(training and entered and hit('combat_clock', 870, 140, 999, 214, .74))
            if should_hold_training_attack(training, entered, action, clock_visible):
                action = 'attack'
            if action != 'attack':
                attack_hold.stop()
            if state['page'] == 'combat':
                if not entered:
                    first_mode = state.get('timed')
                    task.info_set('状态', state.get('label', '限时战斗'))
                elif first_mode != state.get('timed'):
                    return '战斗目标类型发生变化，停止当前场次'
                entered = True
                last_seen = last_clock = now
                if lost:
                    task.info_set('战斗识别', '已恢复')
                    lost = False
            elif hotel:
                # 外层已确认过本房战斗；进入子循环时也可能恰好在演出或已切到战后页。
                clock_visible = hit('combat_clock', 870, 140, 999, 214, .74)
                if clock_visible:
                    last_clock = now
                # 短暂丢帧优先恢复战斗。单独残留的时钟不能长期阻止战后交接。
                if now >= next_handoff_check and (not clock_visible or now - last_seen >= .5):
                    next_handoff_check = now + .4
                    reason = _hotel_handoff(frame, task)
                    guard()
                    if reason:
                        return reason + '，已松键，交回旅馆复核'
                if now - last_seen > HOTEL_HUD_SECONDS or now - last_clock > 12:
                    return HOTEL_HUD_TIMEOUT
                if not lost:
                    task.info_set('战斗识别', '已松键，等待旅馆战斗恢复或战后画面')
                    lost = True
            elif clock_visible:
                # 此帧没有足够信息操作，但倒计时仍在，不可提前去找奖励。
                last_seen = now
                if not lost:
                    task.info_set('战斗识别', '计时仍在但战斗提示缺失，保持普攻等候恢复')
                    lost = True
            elif now-last_seen > ((12 if training else 6) if entered else 45):
                return f'战斗画面消失，已停止。共操作 {total} 次' if entered else '未确认战斗，未发送输入'
            if action:
                journal.assert_clear()
                started = False
                if action == 'attack':
                    started = attack_hold.start(native, guard)
                    attacks += int(started)
                    held_frames += 1
                    total += int(started)
                else:
                    def attempted():
                        stamp = monotonic()
                        evidence.attempted(action, stamp)
                        decision.attempted(action, stamp)
                    send_action(native, action, guard, on_attempt=attempted)
                    total += 1
                    if action == 'parry':
                        parries += 1
                        task.info_set('右键派发次数', parries)
                    elif action == 'dodge':
                        dodges += 1
                        task.info_set('Shift 派发次数', dodges)
                if action != 'attack' or (total == 1 and started):
                    task.info_set('上次操作意图', {'lock': '中键锁敌', 'attack': '左键普攻', 'parry': '右键格挡', 'dodge': 'Shift 闪避',
                                             'ultimate_ready': '大招 Q', 'skill_ready': '技能 E'}[action])
            report = evidence.report()
            if report != last_report:
                last_report = report
                task.info_set('技能回执', report)
            task.sleep(.02 if state['page'] == 'combat' else .065)
    finally:
        had_error = exc_info()[0] is not None
        try:
            attack_hold.stop()
        except RuntimeError:
            task.info_set('普攻释放', '曾发生释放异常，已停止后续输入；请核对按键状态')
            if not had_error:
                raise
        finally:
            evidence.finish()
            task.info_set('普攻统计', f'左键按下 {attacks} 次，长按请求 {held_frames} 帧，未核验伤害')
            task.info_set('技能回执', evidence.report())
            if hotel:
                task.info_set('旅馆战斗帧统计', f'识别过期 {stale_frames} 帧，连续战斗帧间隔超限 {capture_gaps} 次')
                task.info_set('闪避统计', f'提示 {dodge_prompts} 段，Shift 派发 {dodges} 次，闪避结果未核验')
            task.info_set('格挡统计', f'提示 {prompts} 段，右键派发 {parries} 次，格挡结果未核验')
            if not hotel and task.config.get(OPTIONAL['dodge']) is True:
                task.info_set('闪避统计', f'提示 {dodge_prompts} 段，Shift 派发 {dodges} 次，闪避结果未核验')
