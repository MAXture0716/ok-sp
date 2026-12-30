"""重案回顾（周本）的一键日常接入：导航、次数读取、进入编队、开战与领奖。

证据范围（1920x1080 客户区；坐标由实机点击确认，自动流程从未实机闭环）：
- 大世界按 F2 打开「待办事项」（历练页签）；点左侧「重案回顾」→ 两张副本卡片
  → 详情页左上「本周可收取奖励次数：n/m」；右下「进入历练」→「搭档」编队页
  → 右下「开始战斗」进入 Boss 战。
- 编队保持当前选择，不点「快速编队」「调整反应釜」「一键装配」。
- 战后领奖：combat.run_combat 返回后，只有新帧 OCR 到「历练完成」才继续；按住 W
  靠近光球（持键期间每个新帧读「领取奖励」F 提示区，出现即松开），F 打开面板，
  核对标题/说明/按钮/消耗 x60/当前精力后可点击「领取奖励」确认。确认真实像素
  面板时也读取消耗数字和右上角精力，不把“已知 x60”当成未知余额的替代。确认前
  按 #435 共享精力预算先查授权与预留、写入 ActionJournal 并绑定同一 token；
  只读取顶栏精力作为本轮判据，不虚构余额。点击后先确认面板消失，再识别
  「历练成功／获得」结算页，点结算页「确认」并等待回到大世界，读回精力确认
  本笔正好扣 60（两次读数间自然恢复只容许增加 0–2 点；不精确时按已核验固定
  费用入共享账）；只有走完这条路径并核验扣费成功后才清除待核记录、返回
  COMPLETED 并允许后续模块继续；任何一步没有证据都保留待核（含共享预算占用）
  并停止，不重试。
  实机与离线边界（2026-12-24 复核旧现场 v0.0.33-custom 日志）：实机只走到
  「面板消失、结果页读到『历练成功获得…』」并记待核；从结算页「确认」起的
  落点判定、必要时 Esc、回大世界与清除待核仅有 Fake/离线测试，无实机成功记录。
  屋顶圆形缺口的兜底对准也从未实机走到按 F；领奖成功以结算页文字、回到大世界
  并重新读到精力扣减为凭；本周可收取次数仍不在此分支重新读取。
- 阶段支持「最高已解锁」以及一阶至六阶；选择具体阶段时在详情页点左栏阶段行，
  再用右上标题 OCR 复核。自动一键装配开启、账本异常都在发送任何输入之前停止。
"""
from datetime import datetime
import logging
from math import atan2, degrees
import os
import re
from src.daily_flow.reconnect import monotonic, recoveries, release_on_reconnect

from src.daily_flow import battle_mode
from src.daily_flow import reward_budget, turn_rate
from src.daily_flow.actions import check_task_runtime
from src.daily_flow.contracts import ActionPlan, EvidenceLevel, ModuleResult, ModuleStatus
from src.daily_flow.frame_gate import FrameGate, read_frame
from src.daily_flow.key_runtime import check_key_runtime
from src.daily_flow.loading import Loading, loading_percent
from src.daily_flow.modules import combat, training_combat_nav, weekly_review
from src.daily_flow.modules import weekly_review_vision as _vision
from src.daily_flow.modules.pc_ui import TODO_TRAINING, read_pc
from src.daily_flow.modules.reward_ui import HOME, MENU
from src.daily_flow.modules.training_run import wait_for_clock
from src.daily_flow.modules.training_vision import _read
from src.daily_flow.modules.weekly_review import DUNGEONS, WeeklyLedger, WeeklyView, read_weekly_view
from src.daily_flow.modules.weekly_review_vision import (
    CLAIM_RESULT_BUTTON_REGION,
    CLAIM_RESULT_TITLE_REGION,
    ClaimPanel,
    DIAG_REGION,
    PANEL_BUTTONS_REGION,
    PANEL_DESC_REGION,
    PANEL_ENERGY_REGION,
    PANEL_ROW_REGION,
    PANEL_TITLE_REGION,
    PROMPT_REGION,
    VICTORY_REGION,
    WORLD_ENERGY_REGION,
    claim_visual_state as _claim_visual_state,
    compact_text as _compact_text,
    eternal_glow_point as _eternal_glow_point,
    far_glow as _far_glow,
    glow_line as _glow_line,
    roof_point as _roof_point,
)
from src.daily_flow.window_retry import INTERRUPTIONS
from src.resolution import supported_size

STAGE = '最高已解锁'
STAGE_NAMES = ('一阶', '二阶', '三阶', '四阶', '五阶', '六阶')
STAGE_POINTS = {
    '一阶': (225, 178),
    '二阶': (225, 256),
    '三阶': (225, 337),
    '四阶': (225, 411),
    '五阶': (225, 490),
    '六阶': (225, 560),
}
ASSEMBLE_KEY = '重案回顾自动一键装配'
LEGACY_ASSEMBLE_KEY = '周本自动一键装配'
DUNGEON_KEY = '重案回顾副本'
STAGE_KEY = '重案回顾阶段'
INTERACTION_KEY = '重案回顾（每周）'

# 实测坐标（1920x1080 客户区）。
CATEGORY_POINT = (384, 820)
TODO_TAB_POINT = (665, 238)  # 重启后待办事项默认可能停在「城中漫游」；先切到「历练」页签
CARD_POINTS = {DUNGEONS[0]: (690, 520), DUNGEONS[1]: (960, 520)}
ENTER_POINT = (1655, 990)
START_POINT = (1663, 998)

# OCR 核对区域（x1, y1, x2, y2）。次数区域与 weekly_review.read_weekly_view 一致。
CATEGORY_REGION = (230, 710, 570, 910)
CARDS_REGION = (430, 300, 1260, 740)
FORMATION_HEAD = (30, 30, 520, 180)
FORMATION_START = (1420, 920, 1890, 1060)
DETAIL_ENTER = (1420, 920, 1890, 1060)
STAGE_TITLE_REGION = (1400, 60, 1900, 160)  # 详情页右上「告别与焚毁·一阶」

# 打完没领到、要退出副本时看的几处：窗口正文和左右两个按钮、暂停页的标题和「退出战斗」。
NOTICE_TEXT_REGION = (640, 490, 1280, 565)
NOTICE_LEFT_REGION, NOTICE_RIGHT_REGION = (680, 610, 900, 672), (1020, 610, 1240, 672)
PAUSE_TITLE_REGION, PAUSE_QUIT_REGION = (60, 45, 330, 145), (120, 950, 360, 1020)
CLAIM_ALLOW_KEY = '允许消耗精力领奖'
CLAIM_COST = 60  # 本版只由离线截图确认了「x1 / 消耗 x60」这一种标价
CLAIM_ENERGY_REGEN_MAX = 2  # 与历练一致：两次读数之间允许自然恢复的少量增加
CLAIM_POINT = (1133, 762)  # 面板底部右侧「领取奖励」（1708x961 截图 (1008,678) 换算）
# 实机：对中 980 后连续 Shift+W 约 6.5 秒才出现 F 提示；2.9 秒在半路就停了。
# 中途一次走完，不因 960±24 的微小透视漂移松开 W（用户明确要求）。
CLAIM_WALK_SECONDS = 12.0  # 一次持续 Shift+W 的上限：直到弹窗出现主动松键，不拆段
CLAIM_ROOF_WALK_SECONDS = 12.0  # 朝屋顶缺口走近的上限；仅看见偏轴白光时切换对白星
CLAIM_APPROACH_BURSTS = 8  # 朝屋顶走近时最多以白光重对中 8 次；不对准绝不盲走
CLAIM_SCAN_UNITS = 12000  # 一圈：旧流程 24 步 × 500 单位；18000 实测是一圈半多
CLAIM_ROOF_SCAN_UNITS = 12000  # 抬头后的朝向同样不确定；抬着视角也只转一圈
CLAIM_STEER_OFF_AXIS_PX = 55  # 前进中白光仍可见但偏出中轴超过此值：先停步按白光重对中
# 扫描必须是小步闭环：实拍 500 单位约 1/24 圈，24 步才覆盖整圈；
# right_far=1500 的跨步会直接跳漏光球可见区，不能拿它充当“原地一圈”。
CLAIM_SCAN_TURNS = 28
# 上面几个按鼠标单位写的数，只对当时的镜头灵敏度成立。量出每单位转多少度以后，改按角度转。
CLAIM_SCAN_STEP, CLAIM_SCAN_STEPS = 40, 9   # 每次 40 度，9 次一圈；画面横着能看 90 度，每个方向至少看到两次
CLAIM_OCCLUSION_ANGLE = 12  # 光点被角色挡住时，每次向左让开多少度
# 光点从边缘进入后需多次收口；实机 21:56 已对到 x=927（距中线仅 33px），
# 但 12 次预算耗尽被判失败。24 次只增加几秒，覆盖大角度进入后的收口。
CLAIM_ALIGN_TURNS = 24
CLAIM_GLOW_CENTER_PX = 24  # 1920 宽客户区的严格中线（约 1.25%）；不把 1043 当“居中”
# 平滑对中：实机上按住右键每 20 单位约移 14px（≈0.7px/单位）。一次按住右键
# 连续走完按偏差算出的整段，再取一帧校准，不再用 500/250/... 分段跳。
CLAIM_GLOW_UNITS_PER_PX = 1.5
CLAIM_AIM_MAX_UNITS = 900  # 从客户区中心 960 出发，±900 后仍在屏内，避免鼠标被边界截断
# 实机 a26c8d0d：光球被角色遮住时 _glow_point 读 None；用户提示并实测，向左
# 连续转两段（每段 300 单位）即可让镜头从角色旁滑开，让光球重新露出。
CLAIM_OCCLUSION_STEP_UNITS = 300
CLAIM_OCCLUSION_STEPS = 2
CLAIM_VICTORY_FRAMES = 14
# 实机用户示范（2026-12-24 05:26）：W+Shift 不松，F 连续按下间隔
# 109/125/109/141ms，按住约31-63ms，5次内就打开提示。这里以按下时刻为节拍，
# 每100ms一点；绝不在连点回路里截图、OCR或等待界面文字。
CLAIM_F_TAP_PERIOD_SECONDS = .10
CLAIM_PANEL_FADE_SECONDS = .6  # F 打开的弹窗淡入要多久，松键后先等这么久再当作没开
CLAIM_F_IN_PLACE = 6  # 走到光点旁边却对不准时，原地最多再按几次 F
CLAIM_LOOKS = 3  # 每次按之前画面停顿过就重看，最多看几张
CLAIM_PROMPT_STOPS = 3  # 看到「领取奖励」提示后松键去按，最多停几次；都没打开就照旧对准光点走
CLAIM_DEADLINE_SECONDS = 150  # 战斗控制器有自己的超时；战后领奖和回大世界单独计时，不挤占导航的 120 秒
CLAIM_CLOSE_FRAMES = 12
CLAIM_RESULT_FRAMES = 30
CLAIM_RETURN_WORLD_FRAMES = 60
CLAIM_RETURN_SECONDS = 30.  # 结算页点「确认」后等下一页出来，读盘的时间另算
CLAIM_ESC_WAIT = 2.5        # 按 Esc 后这么久还停在同一页，才当作没按上
CLAIM_ESC_TRIES = 6         # 一路退回大世界最多按几次 Esc
CLAIM_EXIT_STEPS = 8        # 没领到时退出副本，最多按几下（含没按上重按的）
CLAIM_RESULT_CONFIRM_POINT = (960, 990)

WORLD, MENU_PAGE, TODO, CARDS, DETAIL, FORMATION, UNKNOWN = (
    'world', 'menu', 'todo', 'cards', 'detail', 'formation', 'unknown')
ESC_NEXT = {
    DETAIL: (CARDS, TODO, WORLD, MENU_PAGE),
    CARDS: (TODO, WORLD, MENU_PAGE),
    TODO: (WORLD, MENU_PAGE),
    MENU_PAGE: (WORLD,),
}
ARENA, PAUSED, LEAVING, FULL = 'arena', 'paused', 'leaving', 'full'  # 打完还在副本里：场地、暂停页、问要不要退出、次数已满
EXIT_POINTS = {PAUSED: (189, 984), LEAVING: (1130, 640), FULL: (788, 640)}  # 场地里没有可点的，按 Esc
CANCEL_POINT = (788, 640)   # 进场前的提示上的「取消」
WAIT_FRAMES = 40
START_FRAMES = 30
DEADLINE_SECONDS = 120
_MISSING = object()


def _joined(task, frame, region):
    return _vision.joined_text(task, frame, region, read=_read)


_BOSS_OBJECTIVE = re.compile(r'击败[\u4e00-\u9fffA-Za-z0-9·・\-]{2,16}')


class WeeklyBossObjective:
    """周本 Boss 目标文字：OCR 区域与普通历练模板不同，带节流和同画面缓存。"""

    def __init__(self, task):
        self.task = task
        self.last = None
        self.checked = -1.0
        self.recoveries = recoveries()

    def __call__(self, frame):
        import cv2

        now = monotonic()
        line = frame[238:315, 45:390, :3]
        if self.recoveries != recoveries():
            self.last, self.checked, self.recoveries = None, -1., recoveries()
        if self.last is not None and now - self.checked < 2:
            if cv2.matchTemplate(line, self.last, cv2.TM_CCOEFF_NORMED)[0, 0] > .78:
                return True
        if now - self.checked < .4:
            return False
        self.checked = now
        self.last = None
        text = ''.join(word.text for word in _read(self.task, frame, (45, 238, 390, 315)))
        text = text.replace(' ', '').replace('“', '').replace('”', '').replace('"', '')
        if _BOSS_OBJECTIVE.fullmatch(text):
            self.last = line.copy()
            return True
        return False


class WeeklyPlayer(combat.Player):
    """沿用限时战斗的出招和结算判断，只补认周本的首领目标行。"""

    def __init__(self, task, frame):
        features = task.executor.feature_set
        if not features.check_size(frame) or not all(features.feature_exists('sp_auto_'+k) for k in combat.NEEDS):
            raise RuntimeError('缺少本地限时战斗模板')
        if task.config.get(combat.SINGLE) is True and not all(
                features.feature_exists('sp_auto_combat_'+k) for k in combat.SINGLE_MARKS):
            raise RuntimeError('单目标战斗模板不完整')
        super().__init__(combat.prompt_regions(features, task.config))
        self.objective = WeeklyBossObjective(task)

    def extra(self, name, frame, task, find):
        if name == 'objective':
            return self.objective(frame)
        return super().extra(name, frame, task, find)

    def options(self, task):
        # 独立入口没有普攻开关。一键日常里明确关掉的仍然不按。
        return {combat.ATTACK: True, **task.config}


def _cards_ready(task, frame):
    text = _joined(task, frame, CARDS_REGION)
    return all(name in text for name in DUNGEONS)


def _formation_ready(task, frame):
    return ('搭档' in _joined(task, frame, FORMATION_HEAD)
            and '开始战斗' in _joined(task, frame, FORMATION_START))


def _classify(task, frame):
    """只读识别当前页面，返回 (state, WeeklyView|None)。

    先让 read_pc 给出大世界/主菜单（这两个页面无需 OCR，且最需要确定性）；
    其它页面依次用详情次数、编队页、副本卡片、左侧「重案回顾」入口识别。
    重案回顾卡片页仍属于待办事项窗口，read_pc 的历练页识别可能仍成立，因此绝不
    直接把 read_pc 的 TODO_TRAINING 当成当前页。
    """
    snapshot = read_pc(frame, task, task.executor.feature_set, 'roam')
    if snapshot.page == HOME:
        return WORLD, None
    if snapshot.page == MENU:
        return MENU_PAGE, None
    view = read_weekly_view(task, frame)
    if view is not None:
        return DETAIL, view
    if _formation_ready(task, frame):
        return FORMATION, None
    if _cards_ready(task, frame):
        return CARDS, None
    if '重案回顾' in _joined(task, frame, CATEGORY_REGION):
        return TODO, None
    return UNKNOWN, None


def _wait_for(task, sample, accept, *, limit=WAIT_FRAMES, sleep=.1):
    """连续两帧相同且 accept 成立才返回该状态；超时返回 None。"""
    previous = _MISSING
    for index in range(limit):
        state = sample()
        current = state, recoveries()
        if current == previous and accept(state):
            return state
        previous = current
        if index + 1 < limit:
            task.sleep(sleep)
    return None


def _victory_visible(task, frame):
    return _vision.victory_visible(task, frame, read=_read, visual_state=_claim_visual_state)


def _selected_stage(task, frame):
    """OCR 详情页右上标题中的当前选中阶段；不足或冲突时返回 None。"""
    if frame is None or frame.shape[:2] != (1080, 1920):
        return None
    text = _compact_text(_joined(task, frame, STAGE_TITLE_REGION).replace(' ', ''))
    found = [name for name in STAGE_NAMES if name in text]
    return found[0] if len(found) == 1 else None


def _glow_point(frame):
    return _vision.glow_point(frame, line=_glow_line)


def _current_glow(frame):
    return _vision.current_glow(frame, point=_glow_point, line=_glow_line, far=_far_glow)


def _recovery_target(frame):
    return _vision.recovery_target(frame, glow=_current_glow, roof=_roof_point)


def _claim_world_energy(task, frame):
    return _vision.claim_world_energy(task, frame, read=_read)


def _claim_panel(task, frame):
    return _vision.claim_panel(task, frame, read=_read, visual_state=_claim_visual_state)


def _claim_exhausted_notice(task, frame):
    return _vision.claim_exhausted_notice(task, frame, read=_read, visual_state=_claim_visual_state)


def _reward_prompt(task, frame):
    return _vision.reward_prompt(task, frame, read=_read)


READY, POOR, SPENT = 'ready', 'poor', 'spent'      # 点「进入历练」以后：编队页、精力不足的提示、次数已满的提示
UNREWARDED = {POOR: f'当前精力不够 {CLAIM_COST}，打了也领不到奖励', SPENT: '游戏提示本周可获得奖励次数已满'}


def _entry_page(task, frame):
    """点「进入历练」以后出来的是哪一页。领不到奖励时，游戏会先问一句要不要打。"""
    if _formation_ready(task, frame):
        return READY
    if _joined(task, frame, NOTICE_LEFT_REGION) != '取消':
        return UNKNOWN
    said = _compact_text(_joined(task, frame, NOTICE_TEXT_REGION))
    return POOR if '精力不足' in said and '无法获得奖励' in said else SPENT if '奖励次数已满' in said else UNKNOWN


def _exit_page(task, frame):
    """退出副本时停在哪一步。窗口要连正文带按钮都对上，领奖面板不在其中；其余照普通页面认。"""
    said = _compact_text(_joined(task, frame, NOTICE_TEXT_REGION))
    if '奖励次数已达上限' in said and _joined(task, frame, NOTICE_LEFT_REGION) == '退出历练':
        return FULL
    if '将退出当前历练' in said and _joined(task, frame, NOTICE_RIGHT_REGION) == '退出战斗':
        return LEAVING
    if '暂停中' in _joined(task, frame, PAUSE_TITLE_REGION) and _joined(task, frame, PAUSE_QUIT_REGION) == '退出战斗':
        return PAUSED
    page = _classify(task, frame)[0]
    return ARENA if page == UNKNOWN and _victory_visible(task, frame) else page


def _claim_result_visible(task, frame):
    return _vision.claim_result_visible(task, frame, read=_read, visual_state=_claim_visual_state)


class WeeklyReviewModule:
    """在 DailyTraining 之前检查并进入一次周本；失败/未确认时由编排器硬停。

    actions 沿用历练的回执口径：只统计已提交的开战次数（本版仅在点击「开始战斗」
    后为 1），不含导航点击；只有实机走完领奖成功页、确认并回到大世界后才算已核验。
    """

    module_id = 'weekly_review'
    config_key = INTERACTION_KEY
    order = 34
    evidence_level = EvidenceLevel.PC_TEST
    supports_menu = True  # 接受上一项停在主菜单，自己先 Esc 回大世界。
    halt_on_failure = True  # 失败/未确认时编排器必须停止后续模块，且不再走通用恢复。没领到但已经退出副本时改为 False。

    def __init__(self, ledger=None, *, dungeon=None, claim_allowed=None):
        self.ledger = ledger or WeeklyLedger()
        self.title = '重案回顾（每周）'
        # 多轮周本执行器固定每轮副本，并由周本消耗计划给出领奖授权；
        # 旧单目标入口保持 dungeon=None / claim_allowed=None 的原有配置读取方式。
        self.dungeon = dungeon
        self.claim_allowed = claim_allowed
        # 周本计划在构造本模块后注入：每次领奖前按当前入口配置重核授权与
        # 本轮计划；返回 (是否允许, 拒绝原因)。旧单场调用无此回调。
        self.claim_authorizer = None

    def _authorize_claim(self, task, claim_allowed):
        """返回 (是否允许, 原因, 是否动态入口授权)。"""
        if claim_allowed is None:
            value = task.config.get(CLAIM_ALLOW_KEY, False)
            if value is not True:
                return False, f'「{CLAIM_ALLOW_KEY}」未开启（{value!r}）', False
        elif callable(claim_allowed):
            value = claim_allowed(task)
            if isinstance(value, tuple):
                allowed, reason = (value + ('',))[:2]
            else:
                allowed, reason = value, ''
            return allowed is True, str(reason or ''), True
        elif claim_allowed is not True:
            return False, f'「{CLAIM_ALLOW_KEY}」未开启（{claim_allowed!r}）', False
        guard = getattr(self, 'claim_authorizer', None)
        if callable(guard):
            value = guard(task)
            if isinstance(value, tuple):
                allowed, reason = (value + ('',))[:2]
            else:
                allowed, reason = value, ''
            return allowed is True, str(reason or ''), True
        return True, '', False

    def _result(self, status, note, *, home, actions=0, verified=0):
        return ModuleResult(self.module_id, status, self.title, self.evidence_level,
                            actions=actions, verified_actions=verified,
                            returned_home=home, returned_menu=False, note=note)

    def _claim(self, task, native, gateway, *, dungeon, guard, guard_inflight, capture,
               capture_inflight, outcome, actions, claim_allowed=None, loader=None):
        """战后领奖状态机：只在 OCR 证据齐全时前进，任何缺口都停在原地。

        actions 沿用开战时的 1。旧现场 v0.0.33-custom 实机 23:24 只走到：点击
        「领取奖励」确认后，面板消失，出现「历练成功／获得」结算页；当时没有结算页
        「确认」这一步，流程记为待核验。从结算页「确认」到回到大世界、清除待核并
        记为已核验，目前只有 Fake/离线测试，尚无实机执行记录。
        只有这个闭环完整成立，才清除本次 pending 并把本次领奖记为已核验；任何
        一步缺失证据都保留 pending、返回 UNCERTAIN 且不再输入。成功路径在回大世界后
        重读右上角精力并核验本笔 60 精力扣减（共享预算开启时同步入账）；仍不写周本
        账本，因为还没有重新读到「本周可收取奖励次数」。
        """
        loader = loader or Loading(task, monotonic)
        won = False

        def stop(status, note):
            """停下并写明原因。打赢了又没点过领取时，次数和精力都还在：退出副本，让后面的项目接着做。"""
            home = False
            if won and not gateway.journal.has_pending():
                try:
                    home = leave_arena()
                except RuntimeError as error:
                    note += f'退出副本时停下：{str(error).rstrip("。")}。'
            if home:
                self.halt_on_failure = False
                status = ModuleStatus.FAILED
                note = note.replace('，需人工核对。', '。') + '已退出副本回到大世界，次数和精力都没有用掉，可以再打一次。'
            return self._result(status, note, home=home, actions=actions)

        def page_after(accept, seconds, read=lambda task, frame: _classify(task, frame)[0]):
            """等到要的页面连着两帧都在，返回它；等不到返回 None。读盘的时间不算，合计最多 120 秒。"""
            end, previous = loader.now() + seconds, _MISSING
            while loader.now() < end:
                before, frame = recoveries(), capture_inflight()
                if loader.wait(loading_percent(frame, task)):
                    previous = _MISSING
                    continue
                page = read(task, frame) if before == recoveries() else _MISSING
                if page is not _MISSING and page == previous and accept(page):
                    return page
                previous = page
                task.sleep(.1)
            return None

        def back_to_world(page):
            """从已经认出的页面按 Esc 退回大世界。刚切过来时游戏会吞按键，还停在这一页就再按。"""
            for _ in range(CLAIM_ESC_TRIES):
                guard_inflight()
                native.send_reward_esc(guard_inflight)
                page_after(lambda now: now != page and now != UNKNOWN, CLAIM_ESC_WAIT)
                page = page_after(lambda now: now == WORLD or now in ESC_NEXT, CLAIM_RETURN_SECONDS)
                if page is None or page == WORLD:
                    return page == WORLD
            return False

        def leave_arena():
            """从场地、暂停页或次数已满的提示一步步退出副本。每一步都照新画面，认不出就停在原处。"""
            for _ in range(CLAIM_EXIT_STEPS):
                page = page_after(lambda now: now in EXIT_POINTS or now in (ARENA, WORLD, DETAIL),
                                  CLAIM_RETURN_SECONDS, _exit_page)
                if page is None or page in (WORLD, DETAIL):
                    return page == WORLD or page == DETAIL and back_to_world(page)
                guard()
                if page == ARENA:
                    native.send_reward_esc(guard)
                else:
                    native.click_client('weekly_leave_'+page, EXIT_POINTS[page], guard)
                page_after(lambda now: now != page and now != UNKNOWN, CLAIM_ESC_WAIT, _exit_page)
            return False

        # ---- 8.1 胜利确认：只有新帧 OCR 到「历练完成」才继续 ----
        if _wait_for(task, lambda: _victory_visible(task, capture()),
                     lambda value: value is True, limit=CLAIM_VICTORY_FRAMES) is not True:
            return stop(ModuleStatus.UNCONFIRMED,
                        f'战斗控制器返回「{outcome}」，但未确认「历练完成」；未再发送输入，'
                        '未领奖，需人工核对。')

        # ---- 8.2 授权门：不允许消耗精力时，即使之后看到提示也不按 F ----
        allowed, denied, dynamic = self._authorize_claim(task, claim_allowed)
        if not allowed:
            if dynamic:
                return stop(ModuleStatus.NOT_AUTHORIZED,
                            f'已确认战后「历练完成」，但领奖前复核当前入口授权/本轮周本计划未通过：'
                            f'{denied or "授权已撤销"}；未走向光球、未按 F、未领奖、未写待核记录、'
                            '未扣费，已停止本次周本。')
            return stop(ModuleStatus.UNCONFIRMED,
                        f'已确认战后「历练完成」，但{denied}；'
                        '未走向光球、未按 F、未领奖，需人工核对。')

        won = True                      # 从这里起，没领到就退出副本。不许领奖时留在原地，玩家可以自己领

        # ---- 8.3 白光优先：当前视野 → 原地转一圈 → 对准中线 → 再按 W 靠近 ----
        # 战斗结束位置不固定，不能假定角色面向光球；先看当前视野里有没有光点，
        # 没有就原地环视一圈。只有看见光点并对准中线后才允许前进。屋顶缺口导航
        # 作为下一步兜底，本轮没有验证前不盲走。
        def locate_glow(image):
            # 《永恒与瞬息》用该副本实拍校准的冷白∞主光团；其余副本沿用已经
            # 实机验收的旧检测与竖轴兜底。两套阈值不混用，避免新场景的帽子、
            # 白发、雪堆等亮色误报劫持旧副本，也避免旧阈值漏掉新副本白光。
            if dungeon == DUNGEONS[0]:
                return _eternal_glow_point(image)
            return _current_glow(image)

        def scene():
            """量转角用的新画面；不在打完的场地里时为 None。"""
            frame = capture()
            return frame if _victory_visible(task, frame) else None

        def on_field():
            """转视角前后都要看清还在打完的场地里。偶尔一张读不清就再看两张，这期间什么也不按；还是认不出返回 None。"""
            for look in range(CLAIM_LOOKS):
                if look:
                    task.sleep(.12)
                if (frame := scene()) is not None:
                    return frame

        def still_there():
            """断线恢复或弹出别的页面后，不再找光点，也不抬头。"""
            if (frame := on_field()) is None:
                raise RuntimeError('接近目标时页面变化，停止移动')
            return frame

        measured = turn_rate.ready(native, scene, guard, task.sleep)

        def swing(angle):
            """站着把视角横着转 angle 度，右正左负，等它转完。"""
            units = turn_rate.TURN.units(angle)
            while units:
                part = max(-20000, min(20000, units))
                native.view_turn(part, guard)
                units -= part
                task.sleep(.07 if units else turn_rate.SETTLE)

        def shift(units, angle):
            """量过就按角度转准，没量出来才按旧的鼠标单位转。不在场地里就不转，返回 False。"""
            if on_field() is None:
                return False
            swing(angle) if measured else native.weekly_scan_turn(guard, units)
            return True

        def scan(locate, remaining):
            if measured:
                still_there()
                for _ in range(CLAIM_SCAN_STEPS):
                    swing(CLAIM_SCAN_STEP)
                    for _ in range(2):
                        if (found := locate(still_there())) is not None:
                            return found
                return None
            while remaining > 0:
                progress = {}
                with release_on_reconnect():
                    return native.weekly_scan_for_glow(
                        guard, lambda: locate(capture()), max_units=remaining, progress=progress)
                # 右键已松开。先确认仍在战后画面，目标入镜就不再转。
                frame = capture()
                if not _victory_visible(task, frame):
                    raise RuntimeError('接近目标时页面变化，停止移动')
                found = locate(frame)
                if found is not None:
                    return found
                remaining -= progress['moved']

        def wait_glow(seconds=1.2):
            """光球进入屏幕后还要一小段加载时间；不要拿第一帧就判没有。"""
            end = monotonic() + seconds
            while True:
                point = locate_glow(capture())
                if point is not None:
                    return point
                if monotonic() >= end:
                    return None
                task.sleep(.12)

        def turn(direction, divisor=1):
            """一次“转向”必须真的发出鼠标位移。

            `training_turn` 在光标＋位移会越出客户区时，会先把光标放到可行区间的
            中点并返回 `'recentered'`，这一调用本身不产生视觉转向。调用方若直接
            数次数，就会把 12 次当成 12 步，实际只转了一半（实机 19:59/20:00
            用户指出“根本没转完一圈”）。这里最多补发一次，直到收到真实转向。
            """
            result = None
            for _ in range(2):
                result = native.training_turn(direction, guard, divisor=divisor)
                if result != 'recentered':
                    break
            return result

        def aim_glow(limit=CLAIM_ALIGN_TURNS):
            """用同一段按住右键的平滑位移闭环对中，不再按固定档位一段段跳。

            光球从边缘进入或偏轴时，按实测像素/鼠标单位比例一次算出要走的整段
            位移，连续按住右键走完，再取一帧校准。光球被角色挡住时 _glow_point
            会漏检：先向左连续转两小段（实机用户验证的两段）把它露出来；只有
            两次都没恢复，才退回原地向右找一圈。
            """
            missed = 0
            for _ in range(limit):
                frame = capture()
                if prompt_stops < CLAIM_PROMPT_STOPS and _reward_prompt(task, frame):
                    return True         # 已经站在光点旁边，先停下来按，不用再对准。按了几次都没打开就照旧对准
                glow_now = locate_glow(frame)
                if glow_now is None:
                    # 实测有单帧漏检：x=1006 时画面里白光很清晰，但某一帧 _glow_point
                    # 返回 None；不能因此放弃已经到手的对中结果，睡一帧重读。
                    missed += 1
                    if missed <= 3:
                        task.sleep(.12)
                        continue
                    # 实机 a26c8d0d：对中途中角色挡住光球，原逻辑反向重扫到
                    # 视界外。用户提示并实测：向左两段即可从角色旁滑开看见球。
                    for _ in range(CLAIM_OCCLUSION_STEPS):
                        guard()
                        if not shift(-CLAIM_OCCLUSION_STEP_UNITS, -CLAIM_OCCLUSION_ANGLE):
                            return False
                        task.sleep(.12)
                        glow_now = wait_glow(1.0)
                        if glow_now is not None:
                            break
                    if glow_now is None:
                        # 不是角色遮挡：保留原地朝右找一圈的兜底；找到后继续收口。
                        for _ in range(CLAIM_SCAN_STEPS if measured else CLAIM_SCAN_TURNS):
                            guard()
                            if not shift(600, CLAIM_SCAN_STEP):
                                return False
                            task.sleep(.18)
                            glow_now = wait_glow(1.0)
                            if glow_now is not None:
                                break
                    if glow_now is None:
                        return False
                missed = 0
                dx = glow_now[0] - 960
                if abs(dx) <= CLAIM_GLOW_CENTER_PX:
                    return True
                units = int(round(dx * CLAIM_GLOW_UNITS_PER_PX / 20.0)) * 20
                if units == 0:
                    units = 20 if dx > 0 else -20
                units = max(-CLAIM_AIM_MAX_UNITS, min(CLAIM_AIM_MAX_UNITS, units))
                guard()
                if not shift(units, degrees(atan2(dx, turn_rate.FOCAL))):
                    return False
                task.sleep(.12)
            # 最后一步转到中线时循环恰好用完，不能把这一帧已对中的结果丢掉；
            # 实机 19:21 就是最后一步已经居中却按超时失败退出。
            final = locate_glow(capture())
            return final is not None and abs(final[0] - 960) <= CLAIM_GLOW_CENTER_PX

        def aim_roof(limit=CLAIM_ALIGN_TURNS):
            """与 aim_glow 相同的自适应收口：500→250→125→62→31 鼠标单位。"""
            missed = 0
            for _ in range(limit):
                point = _roof_point(capture())
                if point is None:
                    missed += 1
                    if missed <= 3:
                        task.sleep(.12)
                        continue
                    return False
                missed = 0
                dx = point[0] - 960
                if abs(dx) <= CLAIM_GLOW_CENTER_PX:
                    return True
                magnitude = abs(dx)
                if magnitude > 320:
                    divisor = 1
                elif magnitude > 160:
                    divisor = 2
                elif magnitude > 80:
                    divisor = 4
                elif magnitude > 40:
                    divisor = 8
                else:
                    divisor = 16
                side = 'right' if dx > 0 else 'left'
                guard()
                turn(side + '_small', divisor=divisor)
                task.sleep(.18)
            final = _roof_point(capture())
            return final is not None and abs(final[0] - 960) <= CLAIM_GLOW_CENTER_PX

        # 实机 21:25 的 F20 失败说明 OCR 可能提前/误报「领取奖励」；提示文字
        # 不能作为跳过白光对准或开始前进的门槛。始终先找光球并对中。
        # 不再在走路前用 OCR 识别「领取奖励」提示：对准白光后就直接 W+Shift+纯连点 F。
        walked = 0.0
        prompt_stops = 0
        walk_limit = CLAIM_WALK_SECONDS
        # 先找当前视角里的真实白光；看不到不止步，连续按住右键完整
        # 扫一圈（不在每段之间松键，避免一顿一顿地扫视）。一圈仍没有
        # 才抬视角用屋顶圆形缺口兜底。
        glow = locate_glow(capture())
        roof = None
        if glow is None:
            glow = scan(locate_glow, CLAIM_SCAN_UNITS)
        if glow is None:
            # 扫描停在终点时主线程可能刚错过末帧；停下后只复核这一帧。
            glow = locate_glow(capture())
        if glow is None and dungeon == DUNGEONS[0]:
            return stop(ModuleStatus.UNCONFIRMED,
                        '已确认「历练完成」，但《永恒与瞬息》原地连续旋转一圈仍未识别到'
                        '冷白领奖光点；未向前走、未抬头找屋顶、未按 F，需人工核对。')
        if glow is None:
            # 整圈都没看到白光（距离太远）：抬头找屋顶圆形缺口。
            # 屋顶候选不能短路白光扫描；先看白光，抬头后再复核一次白光。
            still_there()
            native.weekly_look_up(guard)
            task.sleep(.25)
            target = _recovery_target(capture())
            if target is not None:
                kind, point = target
                if kind == 'glow':
                    glow = point
                else:
                    roof = point
            else:
                # 抬头不会让镜头自动朝向屋顶缺口。实拍旧 helper 曾在抬头后
                # 再转 7311 单位才看见屋顶；只检查一帧就是漏光/漏屋顶的真因。
                # 抬着视角继续连续环视；期间先看见白光就停止找屋顶并按光走。
                found = scan(_recovery_target, CLAIM_ROOF_SCAN_UNITS)
                if found is not None:
                    kind, point = found
                    if kind == 'glow':
                        glow = point
                    else:
                        roof = point
            if roof is None and glow is None:
                glow = wait_glow(1.0)
        if glow is None and roof is None:
            return stop(ModuleStatus.UNCONFIRMED,
                        '已确认「历练完成」，但原地连续旋转一圈及抬头后既未识别到屋顶圆形缺口，'
                        '也未找到白色领奖光点；未向前走、未按 F、未发送其他输入，需人工核对。')
        if glow is not None:
            if not aim_glow():
                return stop(ModuleStatus.UNCONFIRMED,
                            '已确认「历练完成」并看见白色领奖光点，但未能把它稳定对准到屏幕中线；'
                            '未向前走、未按 F、未发送其他输入，需人工核对。')
        elif roof is not None:
            walk_limit = CLAIM_ROOF_WALK_SECONDS
            if not aim_roof():
                return stop(ModuleStatus.UNCONFIRMED,
                            '已确认「历练完成」并识别到屋顶圆形缺口，但未能把缺口中心稳定对准屏幕中线；'
                            '未向前走、未按 F、未发送其他输入，需人工核对。')
        # ---- 8.3.1 对中后按住 Shift+W 接近；连续移动中持续看星芒并连点 F ----
        # 不能只对一次中线就盲走完：靠屋顶缺口起步时，白星通常要走近了才进入
        # 视野；一旦出现且偏出中轴，必须松开 W+Shift、平滑重新对中，再继续。
        # F 开启弹窗后整屏压暗 → 立刻松键，停手后才做一次 OCR 分型。
        f_taps = 0
        f_error = None
        notice_darkened = False
        next_f_at = 0.0
        baseline_brightness = None
        steer_to = None
        steer_count = 0

        def frame_mean_brightness(frame):
            try:
                return float(frame.mean())
            except (AttributeError, TypeError, ValueError):
                return 255.0

        def watch_while_walking():
            nonlocal f_taps, f_error, next_f_at, notice_darkened, steer_to, beside
            now = monotonic()
            did_tap = False
            if now >= next_f_at:
                try:
                    guard()
                    tap_started = monotonic()
                    native.activity_tap_during_hold('f', guard)
                    did_tap = True
                    f_taps += 1
                    next_f_at = tap_started + CLAIM_F_TAP_PERIOD_SECONDS
                    guard()
                    after_f = capture()
                except RuntimeError as error:
                    f_error = str(error)
                    return False
                # 生产帧（像素数组）只在纯画面分型真的看到领奖面板或
                # 次数耗尽提示时松键。亮度会受转场、火光、角色姿态影响，
                # 不再是停键条件（实机22:24 静默大厅里因此误停在半路）。
                if hasattr(after_f, 'astype'):
                    state = _claim_visual_state(after_f)
                    if state in ('reward_panel', 'exhausted_notice'):
                        notice_darkened = True
                        return True
                else:
                    # 旧单元测试用 SimpleNamespace 假帧，没有像素，只验证
                    # 松键节奏；保留原来的压暗模拟，不进入生产判定。
                    after_mean = frame_mean_brightness(after_f)
                    if (baseline_brightness is not None
                            and after_mean < baseline_brightness * 0.8
                            and baseline_brightness - after_mean >= 10.0):
                        notice_darkened = True
                        return True
                # 跑着时按的 F 常常不管用，近处的光点又大又偏，转镜头要对十几秒。提示出来就停下来按。
                if prompt_stops < CLAIM_PROMPT_STOPS and _reward_prompt(task, after_f):
                    beside = True
                    return True
            # 按屋顶方向走近只是因为起步时白光还没进入视野。一旦白光出现
            # 且偏出中轴，先松开 W+Shift，用白光的实际位置平滑重对中再继续。
            # 白光已在 ±CLAIM_STEER_OFF_AXIS_PX 内不打断连续冲刺。
            # 发现偏轴时若还没轮到下一次 F，不立刻抢着松键：先让下一拍 F
            # 有机会打开已经出现的领取提示（实机 14:02 出现过提示已出现、
            # 但恰在两次 F 之间被转向打断）。本拍按过 F 仍未弹出面板才转。
            bearing = locate_glow(capture())
            if bearing is not None and abs(bearing[0] - 960) > CLAIM_STEER_OFF_AXIS_PX:
                if did_tap:
                    steer_to = bearing
                    return True
                return False
            return False

        def panel_open(seconds=0.):
            """弹窗开了没有。按下 F 后要过一两帧才显示，先等它，免得对着弹窗找光点。"""
            end = monotonic() + seconds
            while True:
                if _claim_visual_state(capture()) in ('reward_panel', 'exhausted_notice'):
                    return True
                if monotonic() >= end:
                    return False
                task.sleep(.1)

        def settled():
            """画面停顿后恢复的第一张不算，再看一张。连着几张都停顿过，返回 None。"""
            for _ in range(CLAIM_LOOKS):
                before = recoveries()
                frame = capture()
                if before == recoveries():
                    return frame
            return None

        def press_in_place():
            """光点在脚边时会被角色挡住，转镜头也几乎不动它。原地再按几次 F，每次看弹窗开没开。

            每次按之前都用新画面确认还是打完后的场景。画面不稳、换成别的页面或被挡住就不按，只等一下弹窗。"""
            nonlocal f_taps, elsewhere
            for _ in range(CLAIM_F_IN_PLACE):
                frame = settled()
                if frame is None or not _victory_visible(task, frame):
                    if panel_open(CLAIM_PANEL_FADE_SECONDS):
                        return True
                    elsewhere = '画面连着停顿' if frame is None else '画面换成了别的页面或被挡住'
                    return False
                native.activity_keys(('f',), .06, guard)
                f_taps += 1
                if panel_open(.35):
                    return True
            return False

        # 仅当白光可见且偏轴时，才松开 W+Shift 后按白光重新对中并继续剩余路程。
        # 居中的白光不会造成停步；不能把屋顶方向一路盲走到底。
        baseline_brightness = frame_mean_brightness(capture())
        lost, elsewhere, beside = False, '', False
        while walked < walk_limit and steer_count < CLAIM_APPROACH_BURSTS:
            steer_to = None
            remaining = walk_limit - walked
            burst_started = monotonic()
            interrupted = True
            with release_on_reconnect():
                native.activity_keys(('w', 'shift'), remaining, guard,
                                     release_when=watch_while_walking)
                interrupted = False
            elapsed = max(0.0, min(remaining, monotonic() - burst_started))
            if interrupted:
                # 重连只结束这次持键。先看弹窗是否已经打开，再按新画面选方向。
                walked += elapsed
                frame = capture()
                if walked >= walk_limit or not _victory_visible(task, frame):
                    break
                glow = locate_glow(frame)
                if glow is None:
                    if roof is None or _roof_point(frame) is None or not aim_roof():
                        break
                elif not aim_glow():
                    break
                continue
            if notice_darkened:
                walked += elapsed
                break
            if steer_to is None and not beside:
                walked = min(walk_limit, walked + (elapsed if elapsed > .05 else remaining))
                break
            if beside:
                beside = False
                prompt_stops += 1
                walked += elapsed
                if press_in_place():
                    notice_darkened = True
                    break
                if elsewhere:
                    return stop(ModuleStatus.UNCONFIRMED,
                                f'走到光点旁边、看到「领取奖励」提示后按了 {f_taps} 次 F，{elsewhere}，'
                                '没有出现领奖面板；未点击领取，没有消耗精力，需人工核对。')
                continue
            # 实机按墙钟累计；纯 Fake 没有耗时，用名义小段推进预算。
            walked += elapsed if elapsed > .05 else min(remaining, .2)
            if f_taps == 0 and f_error is not None:
                raise RuntimeError(f'周本持键前进期间连点 F 失败：{f_error}')
            if panel_open(CLAIM_PANEL_FADE_SECONDS):
                notice_darkened = True
                break
            if not aim_glow():
                lost = True
                break
            steer_count += 1
        if f_taps == 0 and f_error is not None:
            raise RuntimeError(f'周本持键前进期间连点 F 失败：{f_error}')
        if lost:
            notice_darkened = panel_open() or press_in_place()
            if not notice_darkened:
                return stop(ModuleStatus.UNCONFIRMED,
                            f'前进约 {walked:.1f} 秒后看见白色领奖光点偏出屏幕中线，'
                            f'但未能重新对准（已校正 {steer_count} 次）。边走边按、原地再按，一共按了 {f_taps} 次 F，'
                            '都没有出现领奖面板；' + (f'{elsewhere}，没有再按；' if elsewhere else '')
                            + '未点击领取，没有消耗精力，需人工核对。')

        # 所有按键已由 activity_keys 释放；之后只做画面分型，不读文字、不再连点。
        if notice_darkened:
            # 实机 05:52：暗屏后仍在淡入；停手后再等画面稳定。
            task.sleep(.35)
        released_frame = capture()
        try:
            found = _claim_panel(task, released_frame)
        except RuntimeError:
            found = None
        panel = found if isinstance(found, ClaimPanel) else None
        exhausted_notice = False
        if panel is None:
            try:
                exhausted_notice = _claim_exhausted_notice(task, released_frame)
            except RuntimeError:
                exhausted_notice = False
        if exhausted_notice:
            return stop(ModuleStatus.UNCONFIRMED,
                        f'已确认「历练完成」，连续按住 Shift+W {walked:.1f} 秒并连点 F {f_taps} 次；'
                        '按 F 后画面出现无蓝色奖励行的深色提示弹窗（像素分型为次数耗尽提示，'
                        '即「可获取奖励次数已达上限」，全程未 OCR）。'
                        '这只能证明到达了领奖交互点，不能证明领取成功；已松开移动键、'
                        '已停止连点、未点击任何按钮、未发送其他输入，需人工核对。')
        if panel is None:
            return stop(ModuleStatus.UNCONFIRMED,
                        f'已确认「历练完成」，连续按住 Shift+W {walked:.1f} 秒并连点 F {f_taps} 次，'
                        '未确认领奖面板：未出现纯画面特征（蓝色奖励选择行＋米色领取奖励按钮；未 OCR）；'
                        '未点击确认，未发送其他输入，需人工核对。')
        won = False                     # 领奖面板开着，后面停下时留给玩家自己选
        if os.environ.get('OK_SP_WEEKLY_DRY_RUN') == '1':
            return stop(ModuleStatus.UNCONFIRMED,
                        '已按画面特征确认领奖面板（蓝色奖励行＋米色领取按钮，未 OCR）；'
                        '测试保护已开启，未点击「领取奖励」确认，需人工核对。')

        # ---- 8.5 核对面板：真实画面也必须有实际读到的消耗与当前精力 ----
        # 纯像素只用来确认这是领奖面板；费用和余额必须来自本帧 OCR，不能用
        # 本版已知 x60 替代未读出的余额。
        if panel.cost != CLAIM_COST:
            return stop(ModuleStatus.UNCONFIRMED,
                        f'领奖面板已确认，但精力消耗读数为 {panel.cost}（本版只适配 {CLAIM_COST}）；'
                        '未点击确认，需人工核对。')
        if panel.energy is None:
            return stop(ModuleStatus.UNCONFIRMED,
                        '领奖面板已确认，但右上角当前精力没读清；未写待核记录、未点击确认，需人工核对。')
        if panel.energy < CLAIM_COST:
            return stop(ModuleStatus.UNCONFIRMED,
                        f'领奖面板显示当前精力 {panel.energy}，不足以消耗 {CLAIM_COST}；'
                        '未点击确认，需人工核对。')
        # 共享预算开启时，周本与历练、旅馆等共用能量账；先按当前精力核对
        # 授权、剩余额度、预留与上笔待核锁，任何一项不允许都不点击。
        shared = reward_budget.shared_resource(task, 'energy')
        if shared is not None:
            blocked = shared.blocked(panel.cost, balance=panel.energy,
                                     authorized=panel.cost)
            if blocked:
                return stop(ModuleStatus.UNCONFIRMED,
                            f'领奖面板已确认（当前精力 {panel.energy}、消耗 {panel.cost}），'
                            f'但共享精力预算不允许本次领奖：{blocked}；'
                            '未写待核记录、未点击确认，需人工核对。')

        # ---- 8.6 点击确认前再读一帧；读数变化就停 ----
        if _claim_panel(task, capture()) != panel:
            return stop(ModuleStatus.UNCONFIRMED,
                        '点击「领取奖励」确认前复核面板不一致（精力或消耗读数变化）；'
                        '未点击确认，需人工核对。')

        # ---- 8.7 写待核记录 → 绑定共享预算 → 点「领取奖励」确认 ----
        if shared is not None:
            try:
                same_shared = reward_budget.shared_resource(task, 'energy') is shared
            except RuntimeError as error:
                same_shared = False
                shared_changed = str(error)
            else:
                shared_changed = '共享精力预算归属已变化'
            if not same_shared:
                return stop(ModuleStatus.UNCONFIRMED,
                            f'领奖面板已确认，但{shared_changed}；未写待核记录、未点击确认，需人工核对。')
        # ---- 8.7 提交前最后复核：战斗/光球阶段若改了次数、模式或关闭入口，绝不确认 ----
        allowed, denied, dynamic = self._authorize_claim(task, claim_allowed)
        if not allowed:
            if dynamic:
                return stop(ModuleStatus.NOT_AUTHORIZED,
                            f'领奖面板已确认（当前精力 {panel.energy}、消耗 {panel.cost}），'
                            f'但提交前复核当前入口授权/本轮周本计划未通过：'
                            f'{denied or "授权已撤销"}；未写待核记录、未点击确认、未扣费，'
                            '已停止本次周本。')
            return stop(ModuleStatus.UNCONFIRMED,
                        f'领奖面板已确认，但{denied}；未写待核记录、未点击确认，需人工核对。')
        plan_text = (f'重案回顾「{dungeon}」领奖确认：面板当前精力 {panel.energy}/{panel.cap}、'
                     f'消耗 {panel.cost} 精力领取 x1 奖励；点击后须确认面板消失、出现'
                     f'「历练成功／获得」结算页并回到大世界，重新读到精力减少 {CLAIM_COST} '
                     f'后才核验扣费')
        # ActionPlan 字段顺序为 (module, action, expected_page, target_key)：页面是
        # 当前周本难度，目标是领奖确认按钮。待核记录只在这三者都匹配时归入周本分项。
        plan = ActionPlan('weekly_review', 'weekly_reward', dungeon, 'weekly_claim_confirm',
                          plan_text, mutating=True)
        token = gateway.journal.begin(plan)
        if shared is not None:
            if not shared.begin(token, panel.cost, balance=panel.energy,
                                authorized=panel.cost):
                try:
                    withdrawn = gateway.journal.withdraw_unsent(token)
                except Exception:
                    withdrawn = False
                if withdrawn:
                    return stop(ModuleStatus.UNCONFIRMED,
                                '领奖面板已确认，但共享精力预算在核对后额度不足或不可用；'
                                '已撤销未发出的待核记录，未点击确认，需人工核对。')
                return stop(ModuleStatus.UNCERTAIN,
                            '领奖面板已确认，但共享精力预算未能建立，且未发出的待核记录无法撤销；'
                            '未点击确认，需人工保留记录并核对。')
        try:
            guard_inflight()
            native.click_client('weekly_claim_confirm', CLAIM_POINT, guard_inflight)
        except Exception:
            gateway.journal.mark_uncertain(
                token, '周本领奖确认点击结果未明；不重试，请核对精力是否扣减与本周可收取奖励次数')
            raise

        # ---- 8.8 面板消失后识别结算页；仍不落账本、不按 Esc ----
        gone = _wait_for(task, lambda: _claim_panel(task, capture_inflight()) is None,
                         lambda value: value is True, limit=CLAIM_CLOSE_FRAMES)
        if gone is not True:
            gateway.journal.mark_uncertain(
                token, '周本领奖确认点击后面板仍未消失；不重试，请核对精力是否扣减与本周可收取奖励次数')
            return stop(ModuleStatus.UNCERTAIN,
                        '已点击领奖「领取奖励」确认，但多轮观察面板仍未消失；不重试、未发送其他输入，'
                        '已保留待核验记录，需人工核对。')
        settled = _wait_for(
            task,
            lambda: _claim_result_visible(task, capture_inflight()),
            lambda value: value is True,
            limit=CLAIM_RESULT_FRAMES,
        )
        if settled is not True:
            gateway.journal.mark_uncertain(
                token, '周本领奖确认点击后面板已消失，但未确认「历练成功／获得」结算页与'
                       '「确认」按钮；不重试，请人工核对')
            return stop(ModuleStatus.UNCERTAIN,
                        '已点击领奖「领取奖励」确认且面板已消失，但未确认领奖成功结算页；'
                        '不重试、未发送其他输入，已保留待核验记录，需人工核对。')

        # ---- 8.9 结算页「确认」→ 确认回到大世界 → 清 pending → COMPLETED ----
        try:
            guard_inflight()
            native.click_client('weekly_claim_result_confirm',
                                CLAIM_RESULT_CONFIRM_POINT, guard_inflight)
        except Exception:
            gateway.journal.mark_uncertain(
                token, '周本领奖成功页「确认」点击结果未明；不重试，请人工核对是否回到大世界')
            raise
        # 实机：点「确认」后先读盘十几秒，再回到周本难度选择界面（详情页），还要按 Esc 才回大世界。
        # 读盘画面和详情页一样暗，不能只看明暗。读到页面上的字才按 Esc，绝不对领奖面板按。
        landing = page_after(lambda page: page in (WORLD, DETAIL), CLAIM_RETURN_SECONDS)
        if landing is None:
            gateway.journal.mark_uncertain(
                token, '周本领奖成功页已点击「确认」，但未确认进入周本难度选择界面或大世界；'
                       '不重试，请人工核对')
            return stop(ModuleStatus.UNCERTAIN,
                        '已点击领奖成功页「确认」，但未确认回到大世界或进入周本难度选择界面；'
                        '不重试、未发送其他输入，'
                        '已保留待核验记录，需人工核对。')
        if landing != WORLD:
            try:
                returned = back_to_world(landing)
            except Exception:
                gateway.journal.mark_uncertain(
                    token, '已回到周本难度选择界面，但按 Esc 返回大世界的结果未明；不重试，请人工核对')
                raise
            if not returned:
                gateway.journal.mark_uncertain(
                    token, '已点击领奖成功页「确认」并在周本难度选择界面按 Esc，但未确认回到大世界；'
                           '不重试，请人工核对')
                return stop(ModuleStatus.UNCERTAIN,
                            '已点击领奖成功页「确认」并在周本难度选择界面按 Esc，但未确认回到大世界；'
                            '已保留待核验记录，需人工核对。')
        # ---- 8.10 回到大世界后重读右上角精力，核验本笔实际扣费 ----
        # 只有「领奖前读数 - 标价 60」与回到大世界后的读数吻合才算出账成功；
        # 两次读数间允许自然恢复 0–2 点（与历练一致），恢复大于 0 或读数缺失时
        # 不能拿估算的精确余额入账，缺失/异常一律保留待核并停止，不重试。
        expected_after = panel.energy - panel.cost
        last_energy = [None]

        def read_world_energy():
            value = _claim_world_energy(task, capture_inflight())
            last_energy[0] = value
            return value.amount if value and value.cap == panel.cap else None

        def energy_verified(value):
            return (isinstance(value, int)
                    and 0 <= value - expected_after <= CLAIM_ENERGY_REGEN_MAX)

        post_energy = _wait_for(task, read_world_energy, energy_verified,
                                limit=CLAIM_RETURN_WORLD_FRAMES)
        if post_energy is None:
            last = last_energy[0]
            observed = f'最后读到精力 {last}' if last else '未能从右上角读到精力数字'
            gateway.journal.mark_uncertain(
                token, f'已点击领奖并确认回到大世界，但未核验精力扣减（领奖前 {panel.energy}、'
                       f'消耗 {panel.cost}，{observed}）；不重试，请人工核对精力是否已扣减')
            return stop(ModuleStatus.UNCERTAIN,
                        f'已确认回到大世界，但未读到符合本次消耗 {panel.cost} 的精力扣减'
                        f'（领奖前 {panel.energy}，{observed}）；不重试、未发送其他输入，'
                        '已保留待核验记录，需人工核对精力与奖励到账。')

        if shared is not None:
            try:
                same_shared = reward_budget.shared_resource(task, 'energy') is shared
            except RuntimeError as error:
                same_shared = False
                shared_changed = str(error)
            else:
                shared_changed = '共享精力预算归属已变化'
            if not same_shared:
                gateway.journal.mark_uncertain(
                    token, f'已点击领奖并确认回到大世界、读到精力变化，但{shared_changed}；'
                           '不重试，请人工核对共享精力预算与奖励到账')
                return stop(ModuleStatus.UNCERTAIN,
                            f'已点击领奖并回到大世界，但{shared_changed}；'
                            '不重试、未发送其他输入，已保留待核验记录，需人工核对。')
            if post_energy == expected_after:
                charged = shared.confirm(token, balance=post_energy, verified=True)
            else:
                # 两次读数间自然恢复 1–2 点：余额不再精确等于扣除后的值，
                # 按已核对固定费用和到账证据入账，不保留估算余额。
                charged = shared.confirm_charge(token, panel.cost, verified=True)
            if not charged:
                gateway.journal.mark_uncertain(
                    token, f'已点击领奖并确认回到大世界，精力由 {panel.energy} 变为 {post_energy}，'
                           '但共享精力预算扣费未能核验；不重试，请人工核对共享预算与奖励到账')
                return stop(ModuleStatus.UNCERTAIN,
                            '已点击领奖并确认回到大世界且读到精力变化，但共享精力预算扣费未能核验；'
                            '不重试、未发送其他输入，已保留待核验记录，需人工核对。')

        evidence = ('面板消失后识别到「历练成功／获得」并点击「确认」，回到周本难度界面后按 Esc，'
                    f'已确认回到大世界且右上角精力由 {panel.energy} 变为 {post_energy}'
                    f'（核对消耗 {panel.cost}）')
        gateway.journal.confirm(token, evidence)
        shared_note = ''
        if shared is not None:
            shared_note = (f'；共享精力预算已核验本笔扣费 {panel.cost}'
                           f'（累计已核验 {shared.spent}、剩余额度 {shared.remaining}）')
        return self._result(
            ModuleStatus.COMPLETED,
            f'已领取周本奖励并确认返回大世界（面板点击前精力 {panel.energy}、'
            f'消耗 {panel.cost}，回到大世界后读到精力 {post_energy}{shared_note}；'
            f'已识别「历练成功／获得」并点击「确认」，回到周本难度界面后按 Esc 返回大世界）。',
            home=True, actions=actions, verified=actions)

    def run(self, task, lease, gateway, *, keep_menu=False):
        self.halt_on_failure = True
        config = getattr(task, 'config', None) or {}
        dungeon = self.dungeon if self.dungeon is not None else config.get(DUNGEON_KEY, DUNGEONS[0])
        stage = config.get(STAGE_KEY, STAGE)
        assemble = config.get(ASSEMBLE_KEY, False)
        ledger = self.ledger

        # ---- 发送任何输入之前的前置检查（返回的 home 表示未发送输入、未改变现场） ----
        if not isinstance(dungeon, str) or dungeon not in DUNGEONS:
            return self._result(ModuleStatus.NOT_AUTHORIZED,
                                f'周本副本配置「{dungeon}」无效，未发送输入。', home=True)
        if assemble is not False:
            if assemble is True:
                return self._result(ModuleStatus.NOT_IMPLEMENTED,
                                    f'「{ASSEMBLE_KEY}」尚未实机验证（确认按钮坐标与替换结果未核对），'
                                    '重案回顾已停止；未发送输入。', home=True)
            return self._result(ModuleStatus.NOT_AUTHORIZED,
                                f'「{ASSEMBLE_KEY}」设置无效（{type(assemble).__name__}），应为开或关；未发送输入。',
                                home=True)
        try:
            problem = ledger.problem()
        except OSError as error:
            problem = f'账本无法读取（{type(error).__name__}）'
        if problem is not None:
            return self._result(ModuleStatus.FAILED,
                                f'周本次数账本异常：{problem}；请修复或删除周本账本后再试（未发送输入）。',
                                home=True)
        try:
            exhausted = ledger.exhausted(dungeon, stage)
        except (OSError, ValueError) as error:
            return self._result(ModuleStatus.FAILED,
                                f'周本次数账本异常：{type(error).__name__}；未发送输入。', home=True)
        if exhausted:
            return self._result(ModuleStatus.SKIPPED_COOLDOWN,
                                f'本地账本记录本周「{dungeon}」（{stage}）可收取次数已用尽，跳过；'
                                '未取新帧、未发送输入（依据：同一 ISO 周的耗尽记录）。', home=True)
        if stage != STAGE and stage not in STAGE_POINTS:
            return self._result(ModuleStatus.NOT_IMPLEMENTED,
                                f'周本阶段「{stage}」无效或未适配：支持「{STAGE}」或 '
                                f'{"、".join(STAGE_NAMES)}；未发送输入。', home=True)

        lease.assert_valid()
        gateway.journal.assert_clear()
        if gateway.expired():
            return self._result(ModuleStatus.FAILED, '本轮总超时已到，未发送周本输入。', home=True)

        native = task.executor.interaction.foreground_input()
        gate = FrameGate()
        loader = Loading(task, monotonic)       # 领完奖读盘时，下面的时限跟着停
        deadline = loader.now() + DEADLINE_SECONDS
        sent_input = [False]  # prepare_daily 也可能发输入：调用过就当作已发输入
        actions = 0  # 点击「开始战斗」成功后改为 1
        task._training_gateway = gateway
        try:
            def guard(clear=True):
                lease.assert_valid()
                check_task_runtime(task)
                check_key_runtime(task)
                if clear:
                    gateway.journal.assert_clear()
                native.check()
                if loader.now() >= deadline or gateway.expired():
                    raise RuntimeError('周本流程超时')
                if (not supported_size(native.size)
                        or task.executor.method.hwnd_window is not native.hwnd_window
                        or native.hwnd_window.hwnd != native.target):
                    raise RuntimeError('周本流程期间窗口或客户区变化')

            def capture(clear=True):
                guard(clear)
                frame = read_frame(gate, task, native, lambda: guard(clear))
                if frame.shape[:2] != (1080, 1920):
                    raise RuntimeError('周本流程只验证了 1920x1080 客户区')
                guard(clear)
                return frame

            def classify(frame):
                return _classify(task, frame)

            def wait_state(accept, *, limit=WAIT_FRAMES, classify_frame=classify):
                return _wait_for(task, lambda: classify_frame(capture())[0], accept, limit=limit)

            def escape_to_world():
                """从已确认的页面按 Esc 逐级回退，确认到大世界为止。

                同一页面只按一次 Esc；出现不在预期内的页面立即返回 False。
                只读前两次确认后才按键；任何异常都会向上抛出。
                """
                allowed = None  # 首次 Esc 前，接受任何能识别的可回退页面（由调用方确认已在详情页）
                previous = _MISSING
                for _ in range(30):
                    state, _view = classify(capture())
                    if state == WORLD:
                        return True
                    if (not gate.resumed and state == previous and state in ESC_NEXT
                            and (allowed is None or state in allowed)):
                        guard()
                        native.send_reward_esc(guard)
                        allowed = ESC_NEXT[state]
                        previous = _MISSING
                        task.sleep(.1)
                        continue
                    previous = state if (state in ESC_NEXT and
                                         (allowed is None or state in allowed)) else _MISSING
                    task.sleep(.1)
                return False

            # ---- 1. 确认起点：只接受大世界；主菜单允许一次 Esc 回大世界 ----
            state = wait_state(lambda value: value in (WORLD, MENU_PAGE), limit=START_FRAMES)
            if state is None:
                return self._result(ModuleStatus.FAILED,
                                    '周本只支持从大世界（或主菜单）开始：未确认起点，未发送输入。',
                                    home=False)
            if state == MENU_PAGE:
                sent_input[0] = True
                guard()
                native.send_reward_esc(guard)
                if wait_state(lambda value: value == WORLD) is None:
                    return self._result(ModuleStatus.FAILED,
                                        '主菜单按 Esc 后未确认回到大世界，已停止。', home=False)

            # ---- 2. 简化模式：与历练相同的确认步骤；未确认时不进入周本 ----
            simple = getattr(task, '_daily_simple_confirmed', False)
            prepared = False
            if not simple and battle_mode.available():
                prepare = getattr(task, 'prepare_daily', None)
                if not callable(prepare):
                    return self._result(ModuleStatus.NOT_AUTHORIZED,
                                        '缺少简化模式准备入口，未执行周本。', home=True)
                sent_input[0] = True
                prep_error = None
                try:
                    prepare(lease, gateway.journal)
                except RuntimeError as error:
                    prep_error = str(error)
                if prep_error is not None:
                    if gateway.journal.has_pending():
                        return self._result(ModuleStatus.UNCERTAIN,
                                            f'简化模式准备后有待核验记录：{prep_error}', home=False)
                    return self._result(ModuleStatus.FAILED,
                                        f'简化模式准备失败：{prep_error}', home=False)
                prepared = True
                if getattr(task, '_daily_simple_confirmed', False):
                    state = wait_state(lambda value: value in (WORLD, MENU_PAGE))
                    if state is None:
                        return self._result(ModuleStatus.FAILED,
                                            '简化模式准备后未确认回到大世界或主菜单，已停止。', home=False)
                    if state == MENU_PAGE:
                        guard()
                        native.send_reward_esc(guard)
                        if wait_state(lambda value: value == WORLD) is None:
                            return self._result(ModuleStatus.FAILED,
                                                '简化模式准备后按 Esc 未确认回到大世界，已停止。', home=False)
                    simple = True
            if not simple:
                if prepared:
                    return self._result(ModuleStatus.FAILED,
                                        '简化模式准备已执行但未确认简化模式，已停止（未进入周本）。',
                                        home=False)
                return self._result(ModuleStatus.SKIPPED_NO_WORK,
                                    '未确认简化模式（缺少设置模板或未确认切换），未进入周本、未发送周本导航输入。',
                                    home=True)

            # ---- 3. F2 → 待办事项（历练页签）中的「重案回顾」入口 ----
            sent_input[0] = True
            guard()
            native.send_key('f2', down_time=.06)
            # 游戏重启后待办事项会回到默认的「城中漫游」页签，而重案回顾只在「历练」页签。
            # 该页签点击是幂等的：已在历练时再点一次也只是保持当前页签。
            task.sleep(.45)
            guard()
            native.click_client('weekly_training_tab', TODO_TAB_POINT, guard)
            task.sleep(.2)
            state = wait_state(lambda value: value in (TODO, CARDS))
            if state is None:
                return self._result(ModuleStatus.FAILED,
                                    '按 F2 后未确认待办事项中的「重案回顾」入口，已停止（未继续点击）。',
                                    home=False)
            if state == TODO:
                guard()
                native.click_client('weekly_category', CATEGORY_POINT, guard)
                state = wait_state(lambda value: value == CARDS)
                if state is None:
                    return self._result(ModuleStatus.FAILED,
                                        '点击「重案回顾」后未确认两张副本卡片，已停止（未继续点击）。',
                                        home=False)

            # ---- 4. 点所选副本卡片 → 连续两帧确认详情页次数 ----
            guard()
            native.click_client('weekly_card', CARD_POINTS[dungeon], guard)
            view = _wait_for(task, lambda: read_weekly_view(task, capture()),
                             lambda value: isinstance(value, WeeklyView), limit=WAIT_FRAMES)
            if view is None:
                return self._result(ModuleStatus.FAILED,
                                    f'点击副本卡片「{dungeon}」后未确认周本详情页（OCR 未读到完整标题与次数），'
                                    '已停止（未点击进入）。', home=False)
            if view.title != dungeon:
                return self._result(ModuleStatus.FAILED,
                                    f'周本详情页标题为「{view.title}」，与所选副本「{dungeon}」不符；'
                                    '未点击进入，已停止。', home=False)
            observed_at = datetime.now().astimezone()

            # ---- 5. 次数为 0：记账并回大世界后退避 ----
            if view.remaining == 0:
                record_error = None
                try:
                    ledger.record_exhausted(dungeon, stage, view, observed_at=observed_at,
                                            now=datetime.now().astimezone())
                except (OSError, ValueError) as error:
                    record_error = str(error)
                home = escape_to_world()
                suffix = f'；账本未写入：{record_error}' if record_error else ''
                if not home:
                    return self._result(ModuleStatus.NOT_RETURNED,
                                        f'「{dungeon}」本周可收取次数为 0/{view.limit}，未确认回到大世界，'
                                        f'停止后续自动模块{suffix}。', home=False)
                if record_error is not None:
                    return self._result(ModuleStatus.SKIPPED_COOLDOWN,
                                        f'「{dungeon}」本周可收取次数为 0/{view.limit}，已回到大世界；'
                                        f'但账本未写入（{record_error}），下次会重新检查。', home=True)
                return self._result(ModuleStatus.SKIPPED_COOLDOWN,
                                    f'「{dungeon}」本周可收取次数为 0/{view.limit}，已记录本周已用尽并回到大世界。',
                                    home=True)

            # ---- 5b. 指定了具体阶段：在详情页点阶段行，并读右上标题确认选中 ----
            if stage != STAGE:
                hit = _wait_for(task, lambda: _selected_stage(task, capture()),
                                lambda value: value == stage, limit=WAIT_FRAMES)
                if hit != stage:
                    guard()
                    native.click_client('weekly_stage', STAGE_POINTS[stage], guard)
                    hit = _wait_for(task, lambda: _selected_stage(task, capture()),
                                    lambda value: value == stage, limit=WAIT_FRAMES)
                if hit != stage:
                    return self._result(ModuleStatus.FAILED,
                                        f'点击周本阶段「{stage}」后未确认右上标题切换到该阶段，'
                                        '未点击进入，已停止。', home=False)
                frame = capture()
                if _selected_stage(task, frame) != stage:
                    return self._result(ModuleStatus.FAILED,
                                        f'进入历练前复核周本阶段「{stage}」失败，未点击进入，已停止。',
                                        home=False)

            # ---- 6. 进入前复核详情，再「进入历练」→ 确认搭档编队页 ----
            frame = capture()
            again = read_weekly_view(task, frame)
            if '进入历练' not in _joined(task, frame, DETAIL_ENTER) or again != view:
                return self._result(ModuleStatus.FAILED,
                                    '进入历练前复核失败（按钮文字或次数读数变化），未点击进入，已停止。',
                                    home=False)
            guard()
            native.click_client('weekly_enter', ENTER_POINT, guard)
            entered = _wait_for(task, lambda: _entry_page(task, capture()), lambda value: value != UNKNOWN, limit=WAIT_FRAMES)
            if entered in UNREWARDED:
                guard()
                native.click_client('weekly_entry_cancel', CANCEL_POINT, guard)
                home = escape_to_world()
                return self._result(ModuleStatus.SKIPPED_NO_WORK if home else ModuleStatus.NOT_RETURNED,
                                    f'{UNREWARDED[entered]}，没有进去打，' + ('已回到大世界。' if home else '未确认回到大世界。'),
                                    home=home)
            if entered != READY:
                return self._result(ModuleStatus.FAILED,
                                    '点击「进入历练」后未确认「搭档」编队页，已停止（未继续点击）。',
                                    home=False)

            # ---- 7. 保持当前编队，确认「开始战斗」后开战 ----
            frame = capture()
            if not _formation_ready(task, frame):
                return self._result(ModuleStatus.FAILED,
                                    '开始战斗前复核「搭档」编队页失败，未点击开始战斗，已停止。',
                                    home=False)
            player = WeeklyPlayer(task, frame)
            guard()
            native.click_client('weekly_start_battle', START_POINT, guard)
            actions = 1
            outcome = combat.run_combat(task, native, lease, gateway.journal, player=player,
                                        wait_reason=wait_for_clock, resume_wait=12,
                                        watch=training_combat_nav.recorder(task))
            # ---- 8. 战后领奖状态机（见 _claim）----
            # 战斗控制器按「总超时（秒）」独立计时，可能已经用完导航阶段的 120 秒预算；
            # 回来之后给领奖阶段一段新的时间预算，超时仍然 fail-closed。
            deadline = max(deadline, loader.now() + CLAIM_DEADLINE_SECONDS)
            return self._claim(task, native, gateway, dungeon=dungeon,
                               guard=guard, guard_inflight=lambda: guard(False),
                               capture=capture, capture_inflight=lambda: capture(False),
                               outcome=outcome, actions=actions,
                               claim_allowed=self.claim_allowed, loader=loader)

        except Exception as error:
            if type(error).__name__ in ('TaskDisabledException', 'FinishedException'):
                raise
            reason = str(error)
            if not isinstance(error, RuntimeError):
                if not actions:
                    raise
                logging.getLogger(__name__).exception('重案回顾开战后出错')
                reason = f'{type(error).__name__}: {error}'
            if gateway.journal.has_pending():
                return self._result(ModuleStatus.UNCERTAIN,
                                    f'周本操作留有待核记录：{reason}', home=False, actions=actions)
            if actions:
                return self._result(ModuleStatus.UNCERTAIN,
                                    f'已点击「开始战斗」：{reason}；结果不明，未再发送输入，需人工核对。',
                                    home=False, actions=actions)
            if sent_input[0] and INTERRUPTIONS.resumable():
                return self._result(ModuleStatus.UNCERTAIN,
                                    f'周本流程被弹窗或失焦打断，未确认执行到哪一步：{error}；'
                                    '不自动重试，需人工核对。', home=False)
            return self._result(ModuleStatus.FAILED, reason, home=False)
        finally:
            task._training_gateway = None
            monitors = native.hwnd_window.visible_monitors
            if native in monitors:
                monitors.remove(native)
