"""希尔伯特旅馆 · 辉煌岁月。仅操作已识别的入口、战斗、免费选卡和战斗门。"""
import re
from time import monotonic

from src.daily_flow import battle_mode
from src.daily_flow.char_catalog import zh_name as _char_zh
from src.daily_flow.char_recog import CharacterRecognizer
from src.daily_flow.key_runtime import check_key_runtime
from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.modules import (
    combat,
    fight_icon,
    hotel_cards,
    hotel_difficulty,
    hotel_door,
    hotel_entry,
    hotel_roster,
    hotel_special,
    hotel_strategy,
)
from src.daily_flow.modules.hotel_progress import HotelProgress
from src.daily_flow.ocr import read_region_words as _read
from src.daily_flow.template_match import Feature, unique_hit

MOVE_TARGETS = ('left', 'right', 'left_small', 'right_small', 'w', 'a', 'd', 's')
ROOM_WALK_SECONDS = 14.
WALK_SECONDS = 6.
# 两次日志从起步到门标消失约 4 秒。按实际按住 W 的累计时长估计半程。
FIRST_LEG_SECONDS = 2.
MAX_TURNS = 40
MAX_STEPS = 45
MAX_SCANS = 18
MAX_RELOCKS = 8
MAX_CLOSE_BACKUPS = 2
CLOSE_BACKUP_SECONDS = .90
SECOND_BACKUP_SECONDS = .90
TURN_MIN_STEP = 30
TURN_FIRST_MAX_STEP = 320
TURN_MAX_STEP = 760
TURN_MAX_SHIFT_PX = 260.0
TURN_CENTER_PX = hotel_door.TURN_CENTER_PX
STEER_DEADBAND_PX = 25
STEER_MAX_STEP = 55
STEER_INTERVAL = .055
SCAN_SHIFT_PX = 520.0
SCAN_MIN_STEP = 320
SCAN_MAX_STEP = 1500
_STALE_LOCK_STAGES = frozenset({
    '房号、难度或选门提示变化',
    '只看到其他门，原锁定门不在局部',
    'OCR 与原门跟踪位置不一致',
    '门标失配',
    '门标图案未确认',
    '退后未确认原门，拒绝改选其他门',
})


def _is_stale_lock_stage(stage):
    return stage in _STALE_LOCK_STAGES or (
        isinstance(stage, str)
        and stage.startswith(('门标超出近门范围', '横移复核失败'))
    )
_BOSS_TITLE = re.compile(r'击败[\u4e00-\u9fffA-Za-z0-9·・\-]{2,16}')


class _TurnController:
    """自适应比例视角转向控制器：按门标像素偏差换算相对步长并在线校准灵敏度。"""

    def __init__(self, px_per_unit=0.32):
        self.px_per_unit = px_per_unit
        self.calibrated = False

    def compute_step(self, offset_px, *, overshot=False):
        if offset_px == 0:
            return 0
        sign = 1 if offset_px > 0 else -1
        damping = 0.60 if overshot else 0.82
        desired = min(abs(offset_px) * damping, TURN_MAX_SHIFT_PX)
        cap = TURN_MAX_STEP if self.calibrated else TURN_FIRST_MAX_STEP
        step = max(TURN_MIN_STEP, min(cap, round(desired / self.px_per_unit)))
        return sign * step

    def observe(self, old_x, new_x, sent_step):
        if not sent_step:
            return
        dx = new_x - old_x
        # 鼠标右移 (sent_step > 0) 时画面门标左移 (dx < 0)，方向相反才视为有效反馈。
        if dx * sent_step >= 0 or abs(dx) < 10:
            return
        measured = abs(dx) / abs(sent_step)
        if 0.12 <= measured <= 3.0:
            weight = 0.6 if not self.calibrated else 0.5
            self.px_per_unit = max(0.22, min(1.5, (1.0 - weight) * self.px_per_unit + weight * measured))
            self.calibrated = True

    def scan_step(self):
        return max(SCAN_MIN_STEP, min(SCAN_MAX_STEP, round(SCAN_SHIFT_PX / self.px_per_unit)))


class _ChangedBeforeClick(Exception):
    """鼠标移到目标后画面改变，尚未点击。"""


class _PortalMotion:
    """只比较人物两侧的静态场景。光幕粒子、衣摆、固定 HUD 不作为前进依据。"""
    def __init__(self):
        self.anchor = None

    def stalled(self, frame, portal, now):
        import cv2
        x, y, _ = portal
        if frame is None or frame.shape[:2] != (1080, 1920) or y < 610 or not 430 <= x <= 1490:
            self.anchor = None
            return False
        if self.anchor is not None:
            start, old, reference = self.anchor
            if now-start < 1.1:
                return False
            if max(abs(a-b) for a,b in zip(old, portal)) > 12:
                self.anchor = None
            else:
                x = old[0]
        strips = [cv2.resize(frame[370:600, l:l+160, 1], (40, 58), interpolation=cv2.INTER_AREA)
                  for l in (x-410, x+250)]
        if self.anchor is not None:
            if all(a.std() >= 8 and cv2.absdiff(a,b).mean() < 3
                   for a,b in zip(reference, strips)):
                return True
        self.anchor = now, portal, strips
        return False


def _walk(native, guard, track, action, seconds, *, turn_ctrl=None, side=None):
    """按住 W 时只取有时限的新帧；边走边轻量微调抵抗越肩视差，任何异常都由 hold_keys 退出栈松键。"""
    gate = FrameGate()
    reason = '达到本段时限'
    steer = getattr(native, 'hotel_steer', None)
    can_steer = callable(steer)
    last_steer = -1.
    motion = _PortalMotion()

    def release():
        nonlocal reason, last_steer
        live = native.capture.get_frame_for_probe(.080)
        if live is None:
            reason = '取帧超时'
            return True
        frame = gate.accept(live, client_size=native.size)
        if side:
            if not track.hud_matches(frame):
                reason = '横移中房号、难度或选门提示变化'
                return True
            return False
        if track.follow(frame, walking=True) != action:
            offset = getattr(track, 'x', None)
            aim = hotel_door.aim_x_for(getattr(track, 'y', None)) if turn_ctrl else 960
            reason = track.reason or (
                f'门标偏离（{offset-aim:+d}px）' if offset is not None else '门标偏离')
            return True
        if isinstance(getattr(track, 'portal', None), tuple) and motion.stalled(frame, track.portal, monotonic()):
            track.stalls += 1
            track.correct_stall = True
            reason = '门槛与两侧场景未移动，疑似卡墙'
            return True
        # 已认出门洞后只直走，偏出中线由 follow 松键，再单独横移。
        if can_steer and not getattr(track, 'portal', None):
            now = monotonic()
            if now - last_steer >= STEER_INTERVAL:
                center_x = getattr(track, 'x', None)
                target_x = hotel_door.aim_x_for(getattr(track, 'y', None))
                if isinstance(center_x, (int, float)) and not isinstance(center_x, bool):
                    err = center_x - target_x
                    if abs(err) >= STEER_DEADBAND_PX:
                        px_per_unit = turn_ctrl.px_per_unit if turn_ctrl is not None else 0.32
                        raw = round(err * 0.55 / px_per_unit)
                        delta = max(-STEER_MAX_STEP, min(STEER_MAX_STEP, raw))
                        if abs(delta) >= 12:
                            steer(delta, guard)
                            last_steer = now
        return False

    if side:
        # 向门的中垂线靠时按偏移量控制单步 0.09~0.12s，遵守短横移安全上限。
        portal = getattr(track, 'portal', None)
        if isinstance(portal, tuple) and len(portal) == 3:
            aim = hotel_door.portal_aim(portal, compensate=bool(getattr(track, 'compensate', False)))
            err = abs(portal[0] - aim)
            target_side_s = min(.12, max(.09, err / 900.0))
        else:
            target_side_s = .09
        seconds = min(seconds, target_side_s)
        reason = '横移后松键重新定位'
    native.activity_keys(('w',side) if side else ('w',), seconds, guard, release_when=release)
    return reason


def _reacquire(task, sample, track, action, reason):
    """松键后短暂等待特效消退；只有连续两帧重新确认原目标才能恢复。"""
    transient = ('门标失配', '门标图案未确认')
    if reason not in (*transient, '取帧超时') or track.portal:
        return False
    start = monotonic()
    matched = False
    while monotonic()-start < .65:
        task.sleep(.03)
        current = track.follow(sample()[0])
        if current == action:
            if matched and (reason == '取帧超时' or monotonic()-start >= .32):
                return monotonic()-start < .7
            matched = True
        elif current or track.reason not in transient:
            return False
        else:
            matched = False
    return False


_ENTRY_JITTER_LABELS = frozenset({'打开待办事项', '切换希尔伯特旅馆页签', '点击希尔伯特旅馆卡片'})
_ENTRY_STAGE = {
    '打开主菜单': 1,
    '打开待办事项': 2,
    '切换希尔伯特旅馆页签': 3,
    '点击希尔伯特旅馆卡片': 4,
    '进入希尔伯特旅馆': 5,
    '选择辉煌岁月层级': 6,
}


def _entry_stage_for(label):
    if label in _ENTRY_STAGE:
        return _ENTRY_STAGE[label]
    if label.startswith(('选择难度', '登记入住难度')):
        return 7
    return None


def _same_step(old, new):
    if not old or old[:2] != new[:2]:
        return False
    if old[3:] != new[3:]:
        return False
    a, b = old[2], new[2]
    if a == b:
        return True
    # 允许待办事项入口动态 OCR 框微浮动，最终使用最新帧坐标。
    return (a and b and a[0] == b[0] and a[0] in _ENTRY_JITTER_LABELS
            and isinstance(a[1], tuple) and isinstance(b[1], tuple)
            and all(abs(x-y) <= 8 for x,y in zip(a[1], b[1])))


class BossObjective:
    """只有已见计时器且普通目标都未命中时，才核对旅馆首领文字。"""
    def __init__(self, task):
        self.task = task
        self.last = None
        self.checked = -1.

    def __call__(self, frame):
        import cv2
        now = monotonic()
        line = frame[249:291, 72:260, :3]
        if self.last is not None and now - self.checked < 2:
            if cv2.matchTemplate(line, self.last, cv2.TM_CCOEFF_NORMED)[0,0] > .78:
                return True
        if now - self.checked < .4:
            return False
        self.checked = now
        self.last = None
        title = ''.join(_read(frame, self.task, 45,238,390,315))
        if _BOSS_TITLE.fullmatch(title):
            self.last = line.copy()
            return True
        return False


def run_hotel(task, native, lease, journal):
    gate = FrameGate()
    features = task.executor.feature_set
    boss = BossObjective(task)
    detector = combat.Player(extra_objective=boss, timed_only=True)

    def guard():
        lease.assert_valid()
        check_key_runtime(task)
        task.check_exit_policy()
        native.check()
        journal.assert_clear()

    def sample():
        guard()
        frame = gate.accept(task.next_frame(), task.executor, client_size=native.size)
        if (task.executor.method.hwnd_window is not native.hwnd_window
                or native.hwnd_window.hwnd != native.target):
            raise RuntimeError('旅馆任务窗口发生变化')
        def hit(key,x,y,r,b,threshold=.90):
            spec = Feature('sp_auto_'+key, (x/1920,y/1080,r/1920,b/1080))
            return unique_hit(frame,features,spec,threshold)
        return frame, hit

    run = HotelProgress()
    prepared = authorized = registered = roster_registered = False
    expected = hotel_difficulty.target(task.config, None)
    last_tier_room = None
    previous = last_entry = last_problem = None
    turns = seeks = steps = misses = door_misses = scans = 0
    card_teleporting = card_left_todo = False
    wagon_entering = wagon_left_prompt = False
    entry_sent = set()
    entry_stage = 0
    last_entry_reject = None
    relocks = lock_misses = 0
    close_backups = 0
    side_hint_dir = None
    side_hint_hits = side_hint_misses = 0
    turn_ctrl = _TurnController()
    step_turn = getattr(native, 'hotel_turn_step', None)
    use_step_turn = callable(step_turn)
    track = hotel_door.DoorTrack(compensate=use_step_turn)
    remaining_walk = ROOM_WALK_SECONDS
    first_leg_left = FIRST_LEG_SECONDS
    task.info_set('旅馆寻路版本', '左侧出口复核 + 双开门卡墙检测，首段上限 2 秒' if use_step_turn else '兼容转向，未启用半程校正')
    search_anchor = None
    stale_turns = 0
    retries = {}
    last_sent = {}
    missing_mode = False
    changed = monotonic()
    diagnostic_key = None
    last_diagnostic = ''
    char_recog = None
    wheel_learned = False
    roster_ready_msg = None
    shop_wait = False
    checkout_steps = checkout_scans = 0
    phone_miss_since = None
    phone_nudges = 0
    in_shop_room = False
    picked_tags = []
    task._hotel_team = None
    task._hotel_preferred_tags = hotel_roster.parse_style_pref(task.config.get(hotel_roster.CFG_STYLE, '自动'))
    task._hotel_picked_tags = picked_tags
    task._hotel_last_choice = None

    def get_char_recog():
        nonlocal char_recog
        if char_recog is None:
            char_recog = CharacterRecognizer()
        return char_recog

    def update_team(team):
        if team is None or not team.active:
            return
        prev = getattr(task, '_hotel_team', None)
        task._hotel_team = team
        if prev != team:
            members_text = ' / '.join(_char_zh(m) for m in team.members if m)
            task.info_set('旅馆队伍', f'主控={_char_zh(team.active)}（{members_text}，来源={team.source}）')

    def sync_team_from_frame(cur_frame):
        nonlocal wheel_learned
        shape = getattr(cur_frame, 'shape', ())
        if len(shape) != 3 or shape[:2] != (1080, 1920) or shape[2] < 3 or not hasattr(cur_frame, '__array_interface__'):
            return
        team = getattr(task, '_hotel_team', None)
        if team is not None and not wheel_learned and run.room:
            recog = get_char_recog()
            saved = recog.learn_wheel_from_frame(cur_frame, team.members)
            if saved:
                wheel_learned = True
        elif team is None and run.room:
            recog = get_char_recog()
            detected = recog.recognize_wheel(cur_frame)
            if detected is not None:
                update_team(detected)

    def diagnose(stage, raw, *, detail='', tier=None):
        nonlocal diagnostic_key, last_diagnostic
        lock = (f'{track.kind}@({track.x},{track.y})'
                if track.kind else '无')
        text = (f'{stage}；确认房号={run.room}，本帧={raw}，本帧难度={tier or "未读到"}，'
                f'锁定门={lock}；{detail}')
        last_diagnostic = text
        key = run.room, stage, detail
        if key != diagnostic_key:
            task.info_set('旅馆定位', text)
            diagnostic_key = key

    def stop(message):
        if run.room and last_diagnostic:
            task.info_set('旅馆停止前证据', last_diagnostic)
        task.info_set('旅馆停止', message)
        save = getattr(task, 'screenshot', None)
        if callable(save):
            guard()
            # ok-script 保存时经 screenshot_processor 遮挡一次，这里交原始帧。
            save(name='旅馆待接手', frame=frame)
        return message

    def free_choice(frame, reason):
        souvenir = reason == hotel_special.SOUVENIR_STOP
        if reason and not souvenir:
            return None
        reader = hotel_special.free_souvenir if souvenir else hotel_cards.cards_action
        if run.pending_card:
            kind, slot = run.pending_card
            if souvenir != (kind == '纪念品'):
                return None
            if souvenir:
                cards = reader(frame, task, selected_x=slot)
            else:
                cards = reader(frame, task, selected_x=slot, pending_kind=kind)
                # 游戏已跳到另一种已核实的未选页（例如用户手动确认了旧卡）。
                # 只能重新选新卡；不补发旧确认、不把旧卡算作获得。
                if cards and cards[0].startswith('选择') and cards[0][2:] in hotel_cards.BUFF_KINDS - {kind}:
                    return cards
            return cards if cards and cards[0] == '确认' + kind else None
        cards = reader(frame, task)
        return cards if cards and cards[0].startswith('选择') else None

    def can_check_exit(raw):
        # 未读到提示时，仅在已完成选牌或已知补给房内查找有独立图案的门。
        # 不用房间序号推测门型，不从无提示画面启动扫视。
        if not raw or raw != run.room or raw[0] >= raw[1] or run.provisional:
            return False
        if not (in_shop_room or shop_wait or run.sent.intersection(
                ('确认催化剂','确认礼宾卡','确认纪念品'))) or run.pending_card:
            return False
        return True

    def exit_visible(frame, raw):
        if not can_check_exit(raw):
            return False
        probe = hotel_door.DoorTrack(compensate=use_step_turn)
        probe.in_shop_room = True
        action = hotel_door.door_action(frame,task,verified_prompt=True,track=probe)
        return bool(action and probe.kind)

    def event_overlay(frame, raw):
        if (not run.room or run.door_walked or run.pending_card or run.provisional
                or run.room[0]>=run.room[1] or raw not in (None,run.room)
                or '电话开启随机事件' not in run.sent or hotel_special.EVENT_CONTINUE[0] in run.sent):
            return None
        confirmed = max((last_sent[k] for k in ('确认纪念品','确认礼宾卡','确认催化剂')
                         if k in run.sent and k in last_sent),default=None)
        if confirmed is None or not 1.2 <= monotonic()-confirmed <= 12:
            return None
        return hotel_special.event_continue(frame,task,hud_visible=raw is not None)

    def is_real_frame(cur_frame):
        shape = getattr(cur_frame, 'shape', ())
        return len(shape) == 3 and shape[:2] == (1080, 1920) and shape[2] >= 3 and hasattr(cur_frame, '__array_interface__')

    def propose(frame, hit, raw, reason, tier):
        nonlocal track, door_misses, lock_misses, relocks, search_anchor, stale_turns
        nonlocal last_entry_reject
        nonlocal side_hint_dir, side_hint_hits, side_hint_misses
        nonlocal phone_miss_since, phone_nudges
        last_entry_reject = None
        if raw is not None and raw != run.room:
            if run.room:
                diagnose('本帧房号变化，等待再次读到', raw)
            door_misses = 0
            lock_misses = 0
            return None
        if '退房离店' in run.sent:
            # F 仅派发一次。切页时不再接管战斗、选牌、商店或寻门。
            return hotel_special.summary_exit(frame,task,run.room) if not reason and raw is None else None
        if not run.room and not reason and raw is None:
            # 登记后可能先弹出免费增益，选完才显示首房进度。
            choice = free_choice(frame, reason)
            if choice or run.pending_card:
                return choice
            if not registered and hotel_special.summary_exit(frame,task):
                return hotel_special.SUMMARY_EXIT
        if reason == hotel_special.SHOP_PAGE:
            if (run.room and authorized) or hotel_special.hotel_shop_identity(frame, task):
                return hotel_special.SHOP_EXIT
            return None
        if reason == hotel_special.SOUVENIR_STOP:
            if run.room and authorized:
                return free_choice(frame, reason)
            return None
        if not run.room:
            nonlocal roster_ready_msg
            nonlocal card_teleporting, card_left_todo, wagon_entering, wagon_left_prompt
            if roster_registered:
                return None  # 选人页已提交登记，等待进房载入，禁止重复点击。
            decision = hotel_roster.roster_action(frame, task, recognizer=get_char_recog())
            if decision is not None:
                if expected is None:
                    roster_ready_msg = '无法确认最高已解锁档，请从旅馆大厅或登记页启动。'
                    return None
                if decision.status == 'unavailable':
                    roster_ready_msg = decision.reason
                    return None
                if decision.team is not None:
                    update_team(decision.team)
                if decision.status == 'ready' and not task.config.get(hotel_roster.CFG_AUTO_REGISTER, True):
                    roster_ready_msg = f'已完成旅馆选人排位（{decision.reason}），等待外部脚本接管。'
                    return None
                if decision.status == 'blocked':
                    task.info_set('旅馆选人', decision.reason)
                    return None
                if decision.action is not None:
                    task.info_set('旅馆选人', decision.reason)
                    return decision.action
                return None
            if registered:
                return None  # 已提交，等待载入或切入选人页。禁止再次点击登记或返回入口。
            action = hotel_entry.entry_action(frame, task, hit)
            entry_rej = None
            if action is None and is_real_frame(frame):
                entry_rej = hotel_entry.todo_entry_reject_reason(frame, task)
                if entry_rej:
                    last_entry_reject = f'待办事项旅馆入口未就绪：{entry_rej}'
                    diagnose('待办事项旅馆页暂未就绪，等待复核', raw, detail=f'拒绝原因={entry_rej}')
            if card_teleporting:
                still_on_todo = (
                    (action is not None and action[0] in ('切换希尔伯特旅馆页签', '点击希尔伯特旅馆卡片'))
                    or entry_rej is not None
                )
                if not still_on_todo:
                    card_left_todo = True
            if wagon_entering and (action is None or action[0] != '进入希尔伯特旅馆'):
                wagon_left_prompt = True
            if action and action[0] == '第一房开启战斗':
                return None
            if action and action[1] == 'esc' and last_entry and last_entry[1] != 'esc':
                return None
            act_stage = _entry_stage_for(action[0]) if action else None
            if act_stage is not None and entry_stage and act_stage < entry_stage:
                diagnose('入口阶段已推进，忽略回退识别', raw,
                         detail=f'已达阶段={entry_stage}，拒绝动作={action[0]}(阶段={act_stage})')
                return None
            if card_teleporting and action:
                if action[0] in ('打开主菜单', '打开待办事项', '切换希尔伯特旅馆页签'):
                    diagnose('已点击旅馆卡片，等待传送完成', raw,
                             detail=f'拒绝动作={action[0]}，传送中禁止回切页签或重开菜单')
                    return None
                if card_left_todo and action[0] == '点击希尔伯特旅馆卡片':
                    diagnose('已触发旅馆传送，等待落地', raw,
                             detail=f'拒绝动作={action[0]}，禁止重复点击卡片')
                    return None
            if wagon_entering and action:
                if action[0] in ('打开主菜单', '打开待办事项', '切换希尔伯特旅馆页签', '点击希尔伯特旅馆卡片'):
                    diagnose('已触发马车入场，等待旅馆大厅', raw,
                             detail=f'拒绝动作={action[0]}，加载动画期间禁止重开菜单')
                    return None
                if wagon_left_prompt and action[0] == '进入希尔伯特旅馆':
                    diagnose('已进入旅馆入场过渡，禁止重复按F', raw,
                             detail='拒绝动作=进入希尔伯特旅馆')
                    return None
            return action
        if not authorized:
            diagnose('难度或接手状态未确认', raw)
            return None
        if raw is None:
            if (not reason and not run.door_walked and not run.pending_card
                    and '电话开启随机事件' in run.sent and '确认纪念品' not in run.sent):
                dialogue = hotel_special.phone_dialogue(frame, task, run.room)
                if dialogue:
                    return dialogue
            diagnose('本帧房号未读到', raw)
        if raw == run.room:
            if (raw[0] == raw[1] and not run.provisional and not reason and use_step_turn
                    and not run.door_walked and not run.pending_card):
                checkout = hotel_special.checkout_action(frame,task,tracked=checkout_steps>0)
                if checkout:
                    return checkout
            prompt = not run.provisional and hotel_door.room_prompt(frame, task, progress=raw)
            action = None
            if run.door_walked and monotonic() < track.wait_room_until and not run.provisional:
                # 留给换房动画的观察期。继续读取房号，但不拿上一房的门重复起步。
                return None
            if use_step_turn and (track.close_approach or track.recovering_lock or track.retry_reason):
                if prompt and not reason and tier == expected:
                    track.refresh_room_hud(frame)
                if track.retry_reason and track.correct_stall and not run.provisional and prompt:
                    # 只有仍在原房间并再次连续确认选门提示才退，切房或读图期间不发键。
                    if reason:
                        return None
                    diagnose('原房间仍处于选门，后退重新定位', raw, detail=track.retry_reason)
                    return '后退脱遮复核门洞', 's'
            if prompt or (not track.retry_reason and can_check_exit(raw)):
                track.in_shop_room = in_shop_room
                track.prompt_missing = not prompt
                action = hotel_door.door_action(frame, task, verified_prompt=True, track=track)
                if not prompt and not (action and track.kind and track.door_stage in (
                        '首次锁定门标', '同一门已续跟')):
                    # 无提示时不得因补读失败向旧坐标转向，也不能拦截后续选卡。
                    action = None
            # 战后左边缘的门名会和任务栏重叠。只允许三帧同位置提示转头，不能直接走。
            if (prompt and not action and use_step_turn and not turns and not run.door_walked
                    and not track.kind and not track.block_search and not reason and not in_shop_room
                    and can_check_exit(raw) and hotel_door.left_curtain(frame)):
                return '复核左侧光幕', 'left_small'
            if prompt or action or (not track.retry_reason and can_check_exit(raw) and run.door_walked and (track.close_approach or track.recovering_lock)):
                battles, supplies = track.door_counts
                bosses, events = track.other_counts
                visible = battles + supplies + bosses + events
                diagnose(track.door_stage or '选门提示已确认', raw,
                         detail=f'战斗门={battles}，补给门={supplies}，首领门={bosses}，事件门={events}，动作={action[1] if action else "无"}')
                if action:
                    door_misses = 0
                    lock_misses = 0
                    if (search_anchor is not None and track.door_stage == '同一门已续跟'
                            and max(abs(track.x-search_anchor[0]), abs(track.y-search_anchor[1])) >= 8):
                        search_anchor, stale_turns = None, 0
                    return action
                if (use_step_turn and (run.door_walked or track.portal) and track.kind and track.close_approach
                        and not visible and not track.block_search):
                    portal_action = track.follow_portal(frame)
                    if portal_action:
                        door_misses = 0
                        lock_misses = 0
                        diagnose('门标已移出顶边，改用金色光幕引导', raw,
                                 detail=f'光幕={track.portal}，动作={portal_action[1]}')
                        return portal_action
                if (track.close_approach or track.recovering_lock) and (run.door_walked or track.portal or track.recovering_lock):
                    # 近门最后一帧可能在 (691,56)，门标会从画面顶边移出。
                    # 连续丢失 2 帧且无竞争门标时，允许受限短退 S 拉开视距脱遮；
                    # 仍受 MAX_CLOSE_BACKUPS、HUD/房号校验与 door_misses>=8 兜底约束。
                    door_misses += 1
                    if (prompt and raw == run.room and not run.provisional
                            and visible >= 1 and (track.recovering_lock or _is_stale_lock_stage(track.door_stage))):
                        lock_misses += 1
                        if lock_misses >= 3 and relocks < MAX_RELOCKS:
                            track = hotel_door.DoorTrack(compensate=use_step_turn)
                            relocks += 1
                            door_misses = lock_misses = stale_turns = 0
                            search_anchor = None
                            diagnose('退后未找回原门，解锁改选当前可见门', raw,
                                     detail=f'重锁 {relocks}/{MAX_RELOCKS}')
                            return None
                    else:
                        lock_misses = 0
                    if (use_step_turn and prompt and run.door_walked and track.close_approach
                            and not track.recovering_lock and not visible and not track.block_search
                            and not reason and not run.provisional and door_misses >= 2
                            and close_backups < MAX_CLOSE_BACKUPS
                            and remaining_walk >= CLOSE_BACKUP_SECONDS):
                        diagnose('近门连续丢失，短退脱遮重新观察门洞', raw, detail=track.reason or track.door_stage)
                        return '后退脱遮复核门洞', 's'
                    if (use_step_turn and prompt and not track.checked_side
                            and not visible and not track.block_search and not reason
                            and (track.recovering_lock or (track.close_approach and (close_backups > 0 or door_misses >= 2)))):
                        side_hint = hotel_door.displaced_exit_side(frame)
                        if side_hint:
                            if side_hint == side_hint_dir:
                                side_hint_hits += 1
                            else:
                                side_hint_dir, side_hint_hits = side_hint, 1
                            side_hint_misses = 0
                            if side_hint_hits >= 2:
                                return '退后复核侧面门洞', side_hint
                            diagnose('已初判门在侧面，等待再次确认', raw, detail=f'方向={side_hint}（{side_hint_hits}/2）')
                        elif side_hint_dir:
                            side_hint_misses += 1
                            if side_hint_hits >= 2 and side_hint_misses <= 1:
                                return '退后复核侧面门洞', side_hint_dir
                            if side_hint_misses > 2:
                                side_hint_dir, side_hint_hits, side_hint_misses = None, 0, 0
                    if (door_misses >= 3 and prompt and raw == run.room and relocks < MAX_RELOCKS
                            and (not use_step_turn or close_backups >= MAX_CLOSE_BACKUPS)):
                        if visible == 1:
                            track = hotel_door.DoorTrack(compensate=use_step_turn)
                            relocks += 1
                            door_misses = lock_misses = stale_turns = 0
                            search_anchor = None
                            diagnose('近门丢失后重锁当前唯一可见门', raw, detail=f'重锁 {relocks}/{MAX_RELOCKS}')
                            return None
                        if track.kind == '光幕' and not run.door_walked:
                            old_track = track
                            track = hotel_door.DoorTrack(compensate=use_step_turn)
                            track.remember_from(old_track, recovering=True)
                            relocks += 1
                            door_misses = lock_misses = stale_turns = 0
                            search_anchor = None
                            diagnose('光幕丢失，带记忆重新识别可见门标', raw)
                            return None
                    diagnose('近门等待原门洞或换房', raw, detail=track.reason or track.door_stage)
                    return None
                door_misses += 1
                stale_lock = (
                    track.kind
                    and _is_stale_lock_stage(track.door_stage)
                    and ((track.block_search and visible)
                         or (not run.door_walked and turns == 0))
                )
                if stale_lock:
                    lock_misses += 1
                    if lock_misses >= 4 and relocks < MAX_RELOCKS:
                        stale_stage = track.door_stage
                        old_track = track
                        track = hotel_door.DoorTrack(compensate=use_step_turn)
                        track.remember_from(old_track)
                        relocks += 1
                        lock_misses = 0
                        door_misses = 0
                        stale_turns = 0
                        search_anchor = None
                        diagnose('原锁定门已失效，带记忆重新锁定', raw,
                                 detail=f'原因={stale_stage}，重锁 {relocks}/{MAX_RELOCKS}')
                        task.info_set('旅馆找门诊断', f'原锁定门已失效（{stale_stage}），带记忆重新锁定 {relocks}/{MAX_RELOCKS}')
                        return None
                else:
                    lock_misses = 0
                # 先补读；未曾确认目标、出现多解或原目标已在中间时不猜方向。
                if (door_misses >= 3 and track.kind and not track.block_search
                        and abs(track.x-960) > 90 and stale_turns < 2 and seeks < 8):
                    search_label = '寻找' + track.kind
                    return search_label, 'left_small' if track.x < 960 else 'right_small'
                if (door_misses >= (2 if use_step_turn else 3) and not track.kind and not track.block_search
                        and not track.recovering_lock
                        and not visible and scans < MAX_SCANS
                        and turns < MAX_TURNS):
                    return '扫视寻找门', 'right'
                if stale_turns >= 2 and not track.block_search:
                    if use_step_turn and track.kind and not track.recovering_lock and door_misses >= 4 and relocks < MAX_RELOCKS:
                        stale_stage = track.door_stage or '原锁定门长期未找回'
                        old_track = track
                        track = hotel_door.DoorTrack(compensate=use_step_turn)
                        track.remember_from(old_track)
                        relocks += 1
                        lock_misses = 0
                        door_misses = 0
                        stale_turns = 0
                        search_anchor = None
                        diagnose('失联锁定门已过期，带记忆重新寻门', raw,
                                 detail=f'原因={stale_stage}，重锁 {relocks}/{MAX_RELOCKS}')
                        task.info_set('旅馆找门诊断', f'失联锁定门已过期（{stale_stage}），带记忆重新寻门 {relocks}/{MAX_RELOCKS}')
                        return None
                    diagnose('门标坐标未更新，只补读不再转向', raw)
                return None
            door_misses = 0
            if in_shop_room and not run.door_walked:
                diagnose('补给房跳过商人，等待选门提示', raw)
                return None
            if not run.door_walked and hotel_entry.room_start(frame, task):
                return '开启旅馆战斗', 'f'
            if (not run.door_walked and not reason and use_step_turn
                    and '电话开启随机事件' not in run.sent):
                event = hotel_special.event_target(frame,task)
                if event:
                    return event
                # 右越肩视角下电话易被角色头/帽挡住。用左转镜头把后方图标甩到右侧空旷区，比横移 D 有效得多。
                if (phone_nudges < 4
                        and getattr(frame, 'shape', ())[:2] == (1080, 1920)
                        and ''.join(_read(frame, task, 72, 287, 365, 328)) == '与目标交互后进行随机事件'
                        and not ''.join(_read(frame, task, 920, 540, 970, 585))
                        and not ''.join(_read(frame, task, 1050, 537, 1300, 590))):
                    if phone_miss_since is None:
                        phone_miss_since = monotonic()
                    elif monotonic() - phone_miss_since >= 2.5:
                        return '转镜头露出事件电话', 'phone_peek'
                else:
                    phone_miss_since = None
            diagnose('已读到当前房号，但未见选门提示', raw)
        # 先核对战斗 HUD。战斗帧不调用三选一策略或读取卡名。
        if detector.step(frame, task, hit)['page'] == 'combat':
            if not run.door_walked or (raw is None and run.room[0] < run.room[1]):
                return '旅馆战斗', 'combat'
        if not run.door_walked or run.provisional:
            choice = free_choice(frame, reason)
            if not choice and not reason:
                overlay = event_overlay(frame,raw)
                if overlay:
                    return overlay
            if (choice or reason or not use_step_turn or turns or run.door_walked
                    or track.kind or track.block_search or in_shop_room or not can_check_exit(raw)):
                return choice
            if hotel_door.left_curtain(frame):
                return '复核左侧光幕', 'left_small'
        return None

    def stop_reason(frame, raw, tier):
        if raw is not None and expected is None:
            return '房间内无法核实最高已解锁档，请从旅馆大厅或登记页启动。'
        if raw is not None and tier not in (None, expected):
            return f'当前显示难度 {tier}，与目标难度 {expected} 不符，已停止。'
        reason = hotel_special.stop_reason(frame, task)
        if run.room or registered or shop_wait or reason == hotel_special.SHOP_PAGE:
            return reason
        return None

    def signature_for(frame, raw, tier, action):
        names = None
        if action and action[0] == '复核左侧光幕':
            x, y = hotel_door.left_curtain(frame)
            names = round(x/24), round(y/24)
        if action and action[0].startswith('选择') and action[0][2:] in hotel_cards.BUFF_KINDS:
            kind = action[0][2:]
            if '确认' + kind in run.sent:
                names = hotel_cards.group_names(frame, task, kind)
        # 房间已授权且错误难度已由 stop_reason 拦截，移动动作不因难度文字在 None/已授权间闪烁丢帧。
        is_checkout = bool(action and isinstance(action[1], str) and action[1].startswith('checkout_'))
        effective_tier = (None if run.room and authorized and action
                          and (action[1] in MOVE_TARGETS or is_checkout)
                          else tier)
        return raw, effective_tier, action, names

    icon_since = None

    def battle_view(frame, hit):
        """只比图标：'on' 正在战斗，'soon' 目标行已换成击败敌人、倒计时还没出来，None 不是战斗画面。

        读一遍各处文字要半秒到一秒多，开打后不能等，所以先看这个，认到就不读文字。"""
        nonlocal icon_since
        if (not run.room or not authorized or shop_wait or '退房离店' in run.sent
                or run.door_walked and run.room[0] >= run.room[1]):
            return None
        if detector.step(frame, task, hit)['page'] == 'combat':
            return 'on'
        fought = '旅馆战斗' in run.sent and not run.door_walked  # 打完后图标还会留一两秒，照常往下读
        if fought or not fight_icon.visible(frame):
            icon_since = None
            return None
        icon_since = icon_since or monotonic()
        return 'soon' if monotonic()-icon_since < 5 else None  # 倒计时一般一两秒内出来

    while True:
        frame, hit = sample()
        battle = battle_view(frame, hit)
        # 刚穿过门、新房号还没核对时，开打前仍要读房号。
        raw, tier = (None, None) if battle and not run.door_walked else hotel_door.room_evidence(frame, task)
        # 中途接手必须在同一房号连续核实难度；登记后暂时漏读可沿用已复核的目标。
        if raw and expected and tier == expected and last_tier_room == raw:
            authorized = True
        last_tier_room = raw if expected and tier == expected else None
        if run.observe(raw):
            card_teleporting = card_left_todo = False
            wagon_entering = wagon_left_prompt = False
            entry_sent.clear()
            entry_stage = 0
            in_shop_room = shop_wait or track.kind == '补给门'
            if in_shop_room:
                task.info_set('旅馆补给', '跳过商人，不按 F，直接寻找下一扇门')
            turns = seeks = steps = door_misses = stale_turns = scans = 0
            relocks = lock_misses = 0
            close_backups = 0
            side_hint_dir = None
            side_hint_hits = side_hint_misses = 0
            phone_miss_since = None
            phone_nudges = 0
            search_anchor = None
            track = hotel_door.DoorTrack(compensate=use_step_turn)
            remaining_walk = ROOM_WALK_SECONDS
            first_leg_left = FIRST_LEG_SECONDS
            if not run.sent:
                retries.clear()
                last_sent.clear()
            changed = monotonic()
            task.info_set('旅馆房间', f'{raw[0]}/{raw[1]}')
            sync_team_from_frame(frame)
        elif run.room and not battle and (getattr(task, '_hotel_team', None) is None or not wheel_learned):
            sync_team_from_frame(frame)
        if run.conflict:
            return stop('房号或总数与已确认进度不符，未继续输入。')
        # 找门保持总上限，不因原地转向反复续期。
        loading = ((registered and not run.room) or (run.door_walked and raw is None)
                   or card_teleporting or wagon_entering)
        if ((run.door_walked or track.portal or track.recovering_lock)
                and (track.close_approach or track.recovering_lock)
                and raw == run.room and door_misses >= 8 and not run.provisional):
            return stop('近门连续丢失，未确认原门洞或换房，已松键停止扫视。')
        if monotonic()-changed > (75 if turns or steps or scans or checkout_steps or checkout_scans or loading else 30):
            if shop_wait:
                return stop('退出补给商店后未核实房号和选门提示，未重复按 Esc。')
            if missing_mode:
                return stop('未确认简化战斗界面，未发送战斗按键。请先开启简化模式。')
            if wagon_entering and not run.room:
                if retries.get('进入希尔伯特旅馆', 0) > 0:
                    return stop(f'已尝试进入希尔伯特旅馆（重试 {retries["进入希尔伯特旅馆"]}/3），未核实加载完成或旅馆大厅，已停止按键。')
                return stop('已按 F 进入希尔伯特旅馆，未核实加载完成或旅馆大厅，未重复按键。')
            if card_teleporting and not run.room:
                if retries.get('点击希尔伯特旅馆卡片', 0) > 0:
                    return stop(f'已尝试点击希尔伯特旅馆卡片（重试 {retries["点击希尔伯特旅馆卡片"]}/3），未核实传送到达马车或旅馆大厅，已停止点击。')
                return stop('已点击希尔伯特旅馆卡片，未核实传送到达马车或旅馆大厅，未重复点击。')
            if registered and not run.room:
                return stop('已点击登记入住，未核实房间进度，未重复提交。')
            if run.room and run.room[0] == run.room[1]:
                return stop('已读到末房，未核实成功结算或领奖。请检查当前界面。')
            if run.room and not authorized:
                return stop(f'未确认辉煌岁月难度 {expected}。请从旅馆大厅或显示房间进度和难度的页面启动。')
            return stop('未确认旅馆下一步，已停止输入。请检查当前界面。')

        reason = None if battle else stop_reason(frame, raw, tier)
        if reason and reason not in (hotel_special.SOUVENIR_STOP, hotel_special.SHOP_PAGE):
            if reason == last_problem:
                return stop(reason)
            last_problem = reason
            previous = None
            task.sleep(.12)
            continue
        last_problem = None
        if shop_wait:
            if (reason is None and authorized and raw and raw == run.room
                    and (hotel_door.room_prompt(frame, task, progress=raw) or exit_visible(frame, raw))):
                shop_wait = False
                in_shop_room = True
                task.info_set('旅馆补给', '已回到旅馆选门画面，继续寻门')
            else:
                previous = None
                task.sleep(.12)
                continue

        if battle == 'soon':
            previous = None
            task.sleep(.03)
            continue
        action = ('旅馆战斗', 'combat') if battle else propose(frame, hit, raw, reason, tier)
        if roster_ready_msg:
            return stop(roster_ready_msg)
        if not action:
            previous = None
            misses += 1
            if misses == 3:
                if last_entry_reject:
                    task.info_set('旅馆复核', f'{last_entry_reject}，房间={run.room}，难度={tier or "未读到"}')
                else:
                    stage = (
                        '等待旅馆加载与入场动画' if wagon_entering else
                        '等待旅馆传送完成' if card_teleporting else
                        '等待房间进度' if loading else '等待页面稳定'
                    )
                    task.info_set('旅馆复核', f'{stage}，房间={run.room}，难度={tier or "未读到"}')
            task.sleep(.12)
            continue
        misses = 0
        label, target = action
        checkout_move = isinstance(target,str) and target.startswith('checkout_')
        move = target in MOVE_TARGETS or checkout_move
        pending_battle = target == 'combat' and run.door_walked and not run.provisional
        signature = signature_for(frame, raw, tier, action)
        buff_kind = (label[2:] if label.startswith(('选择', '确认'))
                     and label[2:] in hotel_cards.BUFF_KINDS else None)
        track_once = (run.room is not None or buff_kind is not None) and not move
        next_group = (buff_kind and label.startswith('选择')
                      and '确认' + label[2:] in run.sent)
        if next_group and not run.new_buff_group(label[2:], signature[3]):
            previous = None
            task.sleep(.12)
            continue
        label_stage = None if run.room else _entry_stage_for(label)
        repeated = (
            (track_once and not pending_battle and label in run.sent)
            or (not run.room and (
                (label_stage is not None and label in entry_sent)
                or (label_stage is None and last_entry and label == last_entry[0])
            ))
        )
        # 只重试明确仍停在原页的无消费操作。确认、登记、返回不可重复派发；传送与入场加载期间严禁重复点击或连按 F。
        retryable = (label in ('打开主菜单', '打开待办事项', '切换希尔伯特旅馆页签',
                               '选择辉煌岁月层级', '开启旅馆战斗', '靠近随机事件',
                               '对准事件电话', '横移靠近电话', '清空编队')
                     or (label == '点击希尔伯特旅馆卡片' and not card_left_todo)
                     or (label == '进入希尔伯特旅馆' and not wagon_left_prompt)
                     or label.startswith(('选择难度', '上阵', '选中')))
        retry_cooldown = (
            6.0 if label == '点击希尔伯特旅馆卡片' else
            4.0 if label == '进入希尔伯特旅馆' else
            2.0
        )
        if repeated and not next_group and (not retryable or retries.get(label, 0) >= 3
                         or monotonic() - last_sent[label] < retry_cooldown):
            previous = None
            task.sleep(.12)
            continue
        if not _same_step(previous, signature):
            if move:
                diagnose('动作尚未连续两帧一致', raw, tier=tier,
                         detail=f'上一帧={previous[2] if previous else None}，本帧={action}')
            previous = signature
            task.sleep(.09)
            continue
        previous = None

        if not run.room and not prepared and label in ('打开主菜单', '打开待办事项'):
            if not battle_mode.available():
                return '缺少简化战斗设置模板，未进入旅馆。'
            battle_mode.ensure_simple(task, native, lease, journal)
            prepared = True
            changed = monotonic()
            continue

        # 连续两帧已核对目标。转向、前进和退房移动用当前帧直接执行，避免第三轮 OCR 抖动丢帧。
        current = frame
        matcher = hit
        if label in ('复核左侧光幕', '退后复核侧面门洞') or (not move and target != 'combat'):
            current, matcher = sample()
            current_raw, current_tier = hotel_door.room_evidence(current, task)
            current_reason = stop_reason(current, current_raw, current_tier)
            latest = propose(current, matcher, current_raw, current_reason, current_tier) if current_reason == reason else None
            if not _same_step(signature, signature_for(current, current_raw, current_tier, latest)):
                run.candidate = current_raw
                task.sleep(.12)
                continue
            action = latest
            label, target = action
        guard()

        if target == 'combat':
            if not prepared:
                mode = battle_mode.classify(matcher, simple=lambda: fight_icon.simple_mode(current))
                if not mode or mode[0] != 'in_combat':
                    missing_mode = True
                    task.sleep(.12)
                    continue
                missing_mode = False
                prepared = True
            if pending_battle:
                run.begin_provisional()
                retries.clear()
                last_sent.clear()
            # 子循环还会自行重新核对战斗 HUD，再开始按键。
            result = combat.run_combat(task, native, lease, journal, extra_objective=boss,
                                       allow_manual_skills=False, hotel=True)
            task.info_set('战斗结果', result)
            # 子循环超时不等于战斗已结束。仅允许本房重新核实两帧 HUD 后接回一次。
            if result == combat.HOTEL_HUD_TIMEOUT and not retries.get('恢复旅馆战斗'):
                retries['恢复旅馆战斗'] = 1
                changed = monotonic()
                task.info_set('旅馆复核', '战斗画面超时，等待重新核实战斗或战后页面')
                task.sleep(.12)
                continue
        elif target == 'esc':
            native.send_reward_esc(guard)
            if action == hotel_special.SHOP_EXIT:
                shop_wait = True
                previous = None
                door_misses = 0
                track = hotel_door.DoorTrack(compensate=use_step_turn)
                task.info_set('旅馆补给', '已按一次 Esc，等待房号和选门提示，不购买')
        elif checkout_move:
            if target == 'checkout_scan':
                if checkout_scans >= MAX_SCANS:
                    return stop('未找到退房离店标记，已停止扫视。')
                checkout_scans += 1
                step_turn(SCAN_MAX_STEP, guard)
                task.sleep(.25)
                continue
            if checkout_steps >= 14:
                return stop('退房离店未到交互范围，已停止移动。')
            checkout_steps += 1
            marker = hotel_special.checkout_marker(current)
            if target == 'checkout_walk':
                def lost_exit():
                    seen = hotel_special.checkout_marker(sample()[0])
                    return not seen or abs(hotel_special.checkout_offset(seen))>155
                native.activity_keys(('w',), .85 if marker[2]<120 else .32, guard, release_when=lost_exit)
            elif target in ('checkout_a','checkout_d'):
                native.activity_keys((target[-1],), .12, guard)
            else:
                offset = hotel_special.checkout_offset(marker)
                step_turn(max(-700,min(700,round(offset*2.4))),guard)
            task.sleep(.18)
        elif target == 'phone_peek':
            phone_nudges += 1
            phone_miss_since = None
            task.info_set('旅馆事件', f'电话被遮挡，左转镜头露出图标（{phone_nudges}/4）')
            step_turn(-420, guard)
            task.sleep(.22)
        elif target in ('phone_a','phone_d'):
            phone_miss_since = None
            native.activity_keys((target[-1],), .12, guard)
            task.sleep(.2)
        elif target in ('phone_left', 'phone_right'):
            phone_miss_since = None
            offset,_ = hotel_special.phone_marker(current)
            step_turn(max(-700,min(700,round(offset*2.5))),guard)
            task.sleep(.18)
        elif target == 'event_step':
            phone_miss_since = None
            # 自身移动时电话可能偏出前进线。短段结束后重新核对任务与交互按钮。
            def phone_lost():
                marker = hotel_special.phone_marker(sample()[0])
                return marker is None or abs(marker[0])>170
            native.activity_keys(('w',), .55, guard, release_when=phone_lost)
        elif target == 'f':
            native.activity_keys(('f',), .06, guard)
            if label == '进入希尔伯特旅馆':
                card_teleporting = card_left_todo = False
                wagon_entering = True
                wagon_left_prompt = False
        elif move:
            if (turns >= MAX_TURNS or steps >= MAX_STEPS or remaining_walk <= 0
                    or (label.startswith('寻找') and seeks >= 8)
                    or (label == '扫视寻找门' and scans >= MAX_SCANS)):
                return stop('未确认换房进度，已停止移动。')
            if label == '退后复核侧面门洞':
                # 三帧方向相同才轻转一次，仍由原门门标或门槛重新授权移动。
                step = -TURN_FIRST_MAX_STEP if target == 'left_small' else TURN_FIRST_MAX_STEP
                outcome = step_turn(step, guard)
                turns += 1
                track.checked_side = True
                side_hint_dir = None
                side_hint_hits = side_hint_misses = 0
                door_misses = 0
                task.info_set('旅馆脱遮', f'侧面门洞复核 {step:+d}，{outcome}，重新核对原门')
                task.sleep(.18)
            elif label == '复核左侧光幕':
                # 三帧同房同位置，轻转一次使门名移出 HUD，然后重新读门名和图标。
                # 最左侧的门需要转到 OCR 主裁区内，普通左侧光幕仍用小步。
                cx, _ = hotel_door.left_curtain(current)
                step = 600 if cx < 260 else TURN_FIRST_MAX_STEP
                outcome = step_turn(-step, guard)
                turns += 1
                task.info_set('旅馆找门诊断', f'左侧光幕 x={cx}，左转 {step}，{outcome}，等待完整门标')
                task.sleep(.15)
            elif label == '后退脱遮复核门洞':
                if not (((track.correct_stall and track.retry_reason) or track.close_approach) and run.door_walked):
                    continue
                if close_backups >= MAX_CLOSE_BACKUPS or remaining_walk < .26:
                    return stop('门口卡住，已达到后退次数或移动时限，已松键。')
                gate_backup = FrameGate()
                backup_reason = '达到后退脱遮时限'
                hud_misses = 0
                def release_backup():
                    nonlocal backup_reason, hud_misses
                    cap = getattr(native, 'capture', None)
                    if cap is None or not hasattr(cap, 'get_frame_for_probe'):
                        return False
                    live = cap.get_frame_for_probe(.080)
                    if live is None:
                        backup_reason = '取帧超时'
                        return True
                    live_frame = gate_backup.accept(live, client_size=native.size)
                    if getattr(track, 'hud', None):
                        if not track.hud_matches(live_frame):
                            hud_misses += 1
                            if hud_misses >= 3:
                                backup_reason = '房号、难度或选门提示变化'
                                return True
                            return False
                        hud_misses = 0
                    else:
                        live_raw, live_tier = hotel_door.room_evidence(live_frame, task)
                        if live_raw != run.room or stop_reason(live_frame, live_raw, live_tier):
                            backup_reason = '房号或状态变化'
                            return True
                    return False
                started = monotonic()
                # 走错贴门后退约三步再判断门在左右侧，重新调整方向进入。
                duration = min(SECOND_BACKUP_SECONDS if close_backups else CLOSE_BACKUP_SECONDS,
                               remaining_walk)
                native.activity_keys(('s',), duration, guard, release_when=release_backup)
                elapsed = monotonic() - started
                close_backups += 1
                side_hint_dir = None
                side_hint_hits = side_hint_misses = 0
                steps += 1
                remaining_walk = max(0., remaining_walk - max(.12, elapsed))
                door_misses = 0
                previous = None
                track.begin_backup_reobserve()
                task.info_set('旅馆脱遮', f'短退 S {elapsed:.2f} 秒（{close_backups}/{MAX_CLOSE_BACKUPS}），原因={backup_reason}，保留门槽记忆=({track.last_seen_kind},{track.last_seen_x})')
                task.sleep(.22)
            elif label.startswith('寻找'):
                if search_anchor is None:
                    search_anchor = track.x, track.y
                outcome = native.hotel_turn(target, guard)
                turns += 1
                seeks += 1
                stale_turns += outcome == 'turned'
                door_misses = 0
                task.info_set('旅馆找门诊断', f'搜索 {target}，{outcome}，坐标未更新转向 {stale_turns}/2，尝试 {turns}/{MAX_TURNS}')
            elif label == '扫视寻找门':
                if use_step_turn:
                    while scans < MAX_SCANS and turns < MAX_TURNS:
                        step = turn_ctrl.scan_step()
                        outcome = step_turn(step, guard)
                        turns += 1
                        if outcome == 'turned':
                            scans += 1
                        door_misses = 0
                        task.info_set(
                            '旅馆找门诊断',
                            f'扫视 step={step:+d}，{outcome}，扫视 {scans}/{MAX_SCANS}，尝试 {turns}/{MAX_TURNS}',
                        )
                        if outcome != 'turned':
                            break
                        task.sleep(.14)
                        scan_frame, _ = sample()
                        scan_raw, scan_tier = hotel_door.room_evidence(scan_frame, task)
                        for _retry in range(2):
                            if scan_raw is not None:
                                break
                            if stop_reason(scan_frame, scan_raw, scan_tier):
                                break
                            task.sleep(.12)
                            scan_frame, _ = sample()
                            scan_raw, scan_tier = hotel_door.room_evidence(scan_frame, task)
                        if (scan_raw != run.room
                                or stop_reason(scan_frame, scan_raw, scan_tier)
                                or not hotel_door.room_prompt(scan_frame, task, progress=scan_raw)):
                            break
                        probe = hotel_door.door_action(scan_frame, task, verified_prompt=True, track=track)
                        if probe or any(track.door_counts + track.other_counts) or track.block_search:
                            diagnose(
                                '扫视发现门标，停止扫视', scan_raw, tier=scan_tier,
                                detail=f'战斗门={track.door_counts[0]}，补给门={track.door_counts[1]}',
                            )
                            break
                else:
                    outcome = native.hotel_turn(target, guard)
                    turns += 1
                    if outcome == 'turned':
                        scans += 1
                    door_misses = 0
                    task.info_set('旅馆找门诊断', f'扫视 {target}，{outcome}，扫视 {scans}/{MAX_SCANS}，尝试 {turns}/{MAX_TURNS}')
            else:
                portal_mode = (label in ('对准近门光幕', '横移对准门洞')
                               or (use_step_turn and bool(getattr(track, 'portal', None))
                                   and target == 'w' and (track.door_stage == '同轴门标复核门洞'
                                   or not any(track.door_counts + track.other_counts))))
                follow_fn = track.follow_portal if portal_mode else (lambda f, turning=False: track.follow(f, turning=turning))
                # 起步前复查最新帧。微调后同一门标须连续两帧指向同一动作。
                pre_frame = sample()[0]
                pre_action = follow_fn(pre_frame)
                if pre_action != action:
                    diagnose('执行前局部复核失败，未移动', raw, tier=tier,
                             detail=track.reason or '同一扇门的方向已变化')
                    task.sleep(.04)
                    continue
                attempts = 1 if (not portal_mode and track.door_stage == '局部补读找回同门') else (8 if use_step_turn else 4)
                overshot = False
                for attempt in range(attempts):
                    label, target = action
                    cur_x = getattr(track, 'x', 960)
                    cur_portal = getattr(track, 'portal', None)
                    portal_w = cur_portal[2] if portal_mode and cur_portal else 0
                    target_x = ((hotel_door.portal_aim(cur_portal) if portal_w else hotel_door.aim_x_for(getattr(track, 'y', None)))
                                if use_step_turn else 960)
                    if target in ('a', 'd'):
                        if not portal_mode or not cur_portal or not track.close_approach:
                            break
                        if track.side_steps >= 3 or remaining_walk < .12:
                            return stop('横移后仍未对准门洞，已停止移动。')
                        track.side_steps += 1
                        track.last_side = target
                        task.info_set('旅馆门洞对齐', f'第 {track.side_steps} 次短移 W+{target.upper()}，偏移 {cur_portal[0]-target_x:+d}px，松键后复核')
                        action = ('靠近'+track.kind,'w')
                    side = target if target in ('a','d') else None
                    if target == 'w' or side:
                        if not use_step_turn or track.close_approach or cur_portal:
                            first_leg_left = 0.
                        duration = min(first_leg_left or WALK_SECONDS, remaining_walk)
                        if track.midpoint_check and cur_portal:
                            track.midpoint_check = False
                        if track.midpoint_check:
                            task.info_set('旅馆半程校正', f'复核完成，门标 x={cur_x}，目标 x={target_x}，继续前进')
                            track.midpoint_check = False
                        track.correct_stall = False
                        if portal_mode and not side:
                            track.begin_crossing()
                        started = monotonic()
                        why = _walk(native, guard, track, action, duration,
                                    turn_ctrl=turn_ctrl if use_step_turn else None, side=side)
                        elapsed = monotonic()-started
                        track.commit_until = track.cross_until = 0.
                        if (not side and not track.correct_stall and use_step_turn and
                                (track.crossing or (track.close_approach and why == '房号、难度或选门提示变化'))):
                            track.wait_room_until = monotonic() + .85
                        if track.crossing:
                            if why != '房号、难度或选门提示变化':
                                if elapsed >= .6 or track.correct_stall:
                                    track.direct_cross_tried = True
                                    task.info_set('旅馆穿门', f'直冲光幕未换房（{why}，{elapsed:.2f}s），改用对齐/横移/脱遮判定')
                                else:
                                    task.info_set('旅馆穿门', f'直冲光幕短暂中断（{why}，{elapsed:.2f}s），保留直冲机会')
                            else:
                                task.info_set('旅馆穿门', f'已对准黄色光幕并保持 W，松键原因={why}')
                            track.crossing = False
                        remaining_walk -= max(.12, elapsed)
                        run.door_walked = True
                        steps += 1
                        location = (f'门洞={track.portal}' if track.portal else
                                    f'门标=({getattr(track,"x",None)},{getattr(track,"y",None)})')
                        task.info_set('旅馆连续前进', f'{elapsed:.2f} 秒，{why}，{location}，本房剩余 {max(0,remaining_walk):.2f} 秒')
                        if side:
                            track.last_portal = None
                            track.last_portal_at = 0.
                            if track.side_steps <= 2:
                                track.direct_cross_tried = False
                            task.sleep(.12)
                            break
                        if track.correct_stall and use_step_turn and track.close_approach:
                            track.retry_reason = '门口场景静止，疑似卡墙'
                        if track.retry_reason:
                            task.sleep(.25)
                            break
                        if track.correct_stall:
                            if track.stalls >= 2:
                                return stop('两次前进场景均未移动，未确认换房，已松键。')
                            task.info_set('旅馆卡墙', '松开 W，重新核对房号和入口偏移，最多恢复一次')
                            previous = None
                            task.sleep(.15)
                            break
                        if track.wait_room_until > monotonic():
                            break
                        if first_leg_left:
                            first_leg_left = max(0., first_leg_left - elapsed)
                            if first_leg_left < .05 or why == '达到本段时限':
                                first_leg_left = 0.
                                if not track.close_approach and not track.portal:
                                    track.midpoint_check = True
                                    task.info_set('旅馆半程校正', f'松开 W，重新核对原门，门标 x={track.x}，y={track.y}')
                                    task.sleep(.12)
                                break  # 回到外层复查房号、提示和同一扇门，再决定转向或直走。
                        if (attempt < 3 and remaining_walk > 0 and steps < MAX_STEPS
                                and _reacquire(task, sample, track, action, why)):
                            continue
                        break
                    old_x = cur_x
                    offset = old_x - target_x
                    if use_step_turn:
                        # 近门不能一次甩出同一门洞的复核范围。
                        correction = max(-100, min(100, offset)) if portal_mode else offset
                        step = turn_ctrl.compute_step(correction, overshot=overshot)
                        if step == 0:
                            break
                        outcome = step_turn(step, guard)
                        turns += 1
                        task.info_set(
                            '旅馆找门诊断',
                            f'{target} step={step:+d}，门标偏移 {offset:+d}px（目标x={target_x}），增益={turn_ctrl.px_per_unit:.2f}，{outcome}，尝试 {turns}/{MAX_TURNS}',
                        )
                    else:
                        step = 0
                        outcome = native.hotel_turn(target, guard)
                        turns += 1
                        task.info_set('旅馆找门诊断', f'{target}，门标偏移 {offset:+d}px，{outcome}，尝试 {turns}/{MAX_TURNS}')
                    if turns >= MAX_TURNS or attempt == attempts-1 or outcome != 'turned':
                        break
                    task.sleep(.15 if use_step_turn else .11)
                    next_action = follow_fn(sample()[0]) if portal_mode else track.follow(sample()[0], turning=True)
                    if not next_action:
                        break
                    if use_step_turn:
                        new_x = getattr(track, 'x', old_x)
                        new_portal = getattr(track, 'portal', None)
                        new_pw = new_portal[2] if portal_mode and new_portal else 0
                        new_target_x = (hotel_door.portal_aim(new_portal) if new_pw
                                        else hotel_door.aim_x_for(getattr(track, 'y', None)))
                        turn_ctrl.observe(old_x, new_x, step)
                        overshot = (old_x - target_x) * (new_x - new_target_x) < 0
                    action = next_action
                    task.sleep(.035)
                    if follow_fn(sample()[0]) != action:
                        break
        elif isinstance(target, tuple):
            registering = label.startswith('登记入住难度')
            roster_submitting = label == '选人登记入住'
            card_action = bool(buff_kind) or label[2:] == '纪念品'
            group_names = hotel_cards.group_names(current, task, buff_kind) if buff_kind else None
            if (buff_kind and label.startswith('确认') and run.pending_names and group_names
                    and run.pending_names != group_names):
                previous = None  # 类型相同但牌面已变，不在新一组上补按旧的确认。
                task.sleep(.12)
                continue
            def before_click():
                guard()
                if action == hotel_special.EVENT_CONTINUE and getattr(native, 'point', None) is not None:
                    fresh, _ = sample()
                    room_now, tier_now = hotel_door.room_evidence(fresh,task)
                    if (stop_reason(fresh,room_now,tier_now) or room_now != raw
                            or event_overlay(fresh,room_now) != action):
                        raise _ChangedBeforeClick
                    guard()
                if action == hotel_special.SUMMARY_EXIT and getattr(native, 'point', None) is not None:
                    fresh, _ = sample()
                    if hotel_special.summary_exit(fresh,task,run.room) != action:
                        raise _ChangedBeforeClick
                    guard()
                if label.startswith('电话对白·') and getattr(native, 'point', None) is not None:
                    fresh, _ = sample()
                    if (hotel_special.stop_reason(fresh,task)
                            or hotel_special.phone_dialogue(fresh,task,run.room) != action):
                        raise _ChangedBeforeClick
                    guard()
                if card_action and getattr(native, 'point', None) is not None:
                    fresh, _ = sample()
                    if (free_choice(fresh, hotel_special.stop_reason(fresh, task)) != action
                            or (next_group and hotel_cards.group_names(fresh, task, buff_kind) != signature[3])):
                        raise _ChangedBeforeClick
                    guard()
                if (registering or label in _ENTRY_JITTER_LABELS) and getattr(native, 'point', None) is not None:
                    fresh, matches = sample()
                    latest_entry = hotel_entry.entry_action(fresh, task, matches)
                    if not latest_entry or latest_entry[0] != label:
                        raise _ChangedBeforeClick
                    if label not in _ENTRY_JITTER_LABELS and latest_entry != action:
                        raise _ChangedBeforeClick
                    if (label in _ENTRY_JITTER_LABELS
                            and (not isinstance(latest_entry[1], tuple)
                                 or any(abs(x - y) > 8 for x, y in zip(latest_entry[1], target)))):
                        raise _ChangedBeforeClick
                    guard()
                if roster_submitting and getattr(native, 'point', None) is not None:
                    fresh, _ = sample()
                    fresh_dec = hotel_roster.roster_action(fresh, task, recognizer=get_char_recog())
                    if not fresh_dec or fresh_dec.action != action:
                        raise _ChangedBeforeClick
                    guard()
            try:
                if label in ('选择礼宾卡','选择纪念品'):
                    # 目标已连续复核三帧。用槽位快捷键，避免移鼠触发金边动画。
                    centers = hotel_special.SOUVENIR_CENTERS if label == '选择纪念品' else hotel_cards.CARD_CENTERS
                    slot = centers.index(target) + 1
                    native.activity_keys((str(slot),), .06, guard)
                elif card_action and label.startswith('确认'):
                    # 第三帧已核实 F 确认、空费用栏和上次选中的卡位。避免悬停改变金底。
                    native.activity_keys(('f',), .06, guard)
                else:
                    native.click_client('hotel_'+label, target, before_click)
            except _ChangedBeforeClick:
                task.info_set('旅馆复核', '页面或目标发生变化，未点击，重新识别')
                task.sleep(.12)
                continue
            if action == hotel_special.SUMMARY_EXIT:
                task.info_set('旅馆操作',label)
                return '已点击退房结算页退出，未操作奖励或重新挑战。'
            if card_action:
                if label.startswith('选择'):
                    run.pending_card = label[2:], target[0]
                    run.pending_names = group_names
                    run.pending_choice = getattr(task, '_hotel_last_choice', None)
                    columns = (tuple(x for x, _ in hotel_special.SOUVENIR_CENTERS)
                               if label == '选择纪念品' else hotel_cards.CLICK_X)
                    task.info_set('旅馆选牌', f'{label[2:]} 第 {columns.index(target[0]) + 1} 张')
                else:
                    if buff_kind:
                        run.buff_groups.setdefault(buff_kind, []).append(group_names or run.pending_names)
                    # 只用已成功执行的选择，不用中间 OCR 过渡帧留下的候选。
                    task._hotel_last_choice = run.pending_choice
                    picked_tags.extend(hotel_strategy.consume_selection_tags(task, run.pending_card))
                    run.pending_card = run.pending_names = run.pending_choice = None
            if label == '点击希尔伯特旅馆卡片':
                card_teleporting = True
                card_left_todo = False
                wagon_entering = wagon_left_prompt = False
            if label == '选择辉煌岁月层级' or registering or roster_submitting:
                card_teleporting = card_left_todo = False
                wagon_entering = wagon_left_prompt = False
            if registering:
                expected = label.removeprefix('登记入住难度')
                registered = authorized = True
                task.info_set('旅馆目标难度', expected)
            if roster_submitting:
                registered = roster_registered = True
            if next_group:
                run.sent.discard('确认' + label[2:])
                repeated = False
        else:
            return stop('未确认旅馆操作。')

        if track_once:
            run.sent.add(label)
        elif not run.room:
            last_entry = action
            if label_stage is not None:
                entry_sent.add(label)
                if label_stage > entry_stage:
                    # 仅在确认实际推进到新导航阶段后，清理已完成前置阶段的重试状态。
                    for old_label in tuple(entry_sent):
                        old_stage = _entry_stage_for(old_label)
                        if old_stage is not None and old_stage < label_stage:
                            entry_sent.discard(old_label)
                            retries.pop(old_label, None)
                            last_sent.pop(old_label, None)
                    entry_stage = label_stage
        task.info_set('旅馆操作', label)
        if not move:
            last_sent[label] = monotonic()
            if repeated:
                retries[label] = retries.get(label, 0) + 1
                task.info_set('旅馆重试', f'{label} {retries[label]}/3')
            else:
                changed = last_sent[label]
        task.sleep(.04 if target == 'w' else .12 if move else .20)
