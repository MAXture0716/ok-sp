"""国服历练。一键日常和独立入口都按场数与总预算连续挑战；独立入口默认单场。"""
from dataclasses import dataclass, field, replace
from itertools import count
from time import monotonic
import re
from types import SimpleNamespace
from src.resolution import supported_size

from src.daily_flow.key_runtime import check_key_runtime
from src.daily_flow.contracts import ActionPlan
from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.modules import combat, training_targets, training_options
from src.daily_flow.modules.training_targets import EXERCISE, OFF, TARGET, TARGETS
from src.daily_flow.modules.training_vision import Scene, _balance, _read
from src.daily_flow.modules.training_reward_vision import observe_reward_marker
from src.daily_flow.modules.training_reward_search import (
    REREAD_SECONDS, SECONDS_CAP, STILL_CAP, TURN_CAP, SearchBudget, conflicting, steady)
from src.daily_flow.ocr import read_region_words
from src.daily_flow.template_match import Feature, unique_hit


ALLOW = '允许消耗精力领奖'
RATE = '领取倍率'
RUNS = '连续挑战上限（场）'
BUDGET = '本轮精力预算（0仅单场）'  # 已保存配置的键名，不改
RESERVE = '预留精力（0不预留）'
RESERVE_MAX = 240  # 历练余额读数的分母
SINGLE = '单倍（30精力）'
DOUBLE = '双倍（60精力）'
NEEDS = tuple('training_'+key for key in (
    'heading', 'prep', 'book', 'go', 'target', 'exercise', 'route', 'map', 'travel',
    'clear1', 'reward_f', 'portal1', 'portal2',
    'travel_cost', 'gate', 'gate_med', 'gate_mid', 'gate_walk', 'gate_near', 'interact',
    'start', 'fee', 'enter', 'mark', 'mark_close', 'take', 'payout',
    'confirm_text', 'confirm', 'x1', 'x2', 'selected', 'clear', 'done', 'got', 'double', 'exit',
    'reward_side', 'reward_right', 'reward_arrow',
))
TURNS = {'reward_'+direction: direction for direction in ('left', 'right', 'left_small', 'right_small', 'left_edge', 'right_edge', 'left_far', 'right_far')}


# 近点对齐的合成测试取值，待实机校准（见任务交接）。
NEAR_SECONDS = 28.          # 每个阶段（开始对齐、近点补位）在近点流程内的累计用时
NEAR_LOST = 5.              # 单次丢标原地复核时长
NEAR_WIDE_PX = 130          # 横移跨过目标后，正前方容差放宽到此值
NEAR_GROW_PX = 20           # 横移后同侧偏差增大超过此值，不再重复该方向
NEAR_STALL_PX = 4           # 动作后标记位移不超过此值且距离不变，记一次无进展
NEAR_STALL_CAP = 3          # 同一键连续无进展次数
NEAR_AIM_CAP = 24           # 按宝箱图标左右转向对准，同一场上限（含换边后的细调）
NEAR_AIM_DIVISOR = 1        # 先按整步转向；换边后逐步减半，最小 1/16
NEAR_JUMP_M = 3             # 相邻确认之间距离变化超过此值，视为读数跳变
NEAR_REACQUIRE = (180, 140) # 同一目标须在上次确认位置附近（横、纵像素）
NEAR_FORWARD_REACQUIRE = 320  # 前进一步后，标记会因近大远小向上移动；只放宽纵向，仍须横向附近
NEAR_FORWARD_CENTER_MAX = 110  # 放宽纵向时标记仍须在中心带内；防把旁边新出现的目标当成前进后的同一标记
NEAR_MISS_GRACE_FRAMES = 4  # 移动后标记短暂被人物/动画遮住：连续缺帧先保留对齐上下文，约 0.4 秒
NEAR_HANDOFF_CAP = 4        # 同一场近点交回转向的次数
ALIGNED_HOLD_SECONDS = .45  # 宝箱已居中时的有界持续前进（用户实机建议；仍逐轮取新帧）
CONTINUOUS_HOLD_SECONDS = 6.0  # 居中后按住 W 持续推进；采样到 F 提示即松开，未到位则在阶段时限内复核


@dataclass
class NearBudget:
    """同一场近点对齐的累计计数。交回转向后再进入不重置，下一场 execute 重新创建。"""
    stage: str = '开始对齐'
    steps: dict = field(default_factory=lambda: {'a': 0, 'd': 0})
    advances: int = 0
    spent: float = 0.
    crossings: int = 0
    aims: int = 0
    aim_divisor: int = NEAR_AIM_DIVISOR
    entries: int = 0
    handoffs: int = 0


class TrainingSkip(RuntimeError):
    """尚未进入战斗。仅在已确认的页面允许有界返回。"""


class TargetUnavailable(TrainingSkip):
    """入场前确认所选副本不能直达：在本场列表核对并点击所选副本后，读到前往、追踪或最近图钉提示。

    recognize 读到这类提示即抛出；execute 只在本场列表点击之后、确认快速移动之前保留此类，
    其余时刻（来源不明的地图）改抛 TrainingSkip，文字不变。是 TrainingSkip 的子类，原调用方行为不变；
    独立队列只对这一类跳过并继续下一项。"""


class NotFromList(TrainingSkip):
    """要求从历练列表出发，但起点是详情、入口或战斗等页面。原调用方行为不变。"""


@dataclass
class TrainingReceipt:
    entered: bool = False
    submitted: bool = False
    verified: bool = False
    exited: bool = False  # 已退出该场结算页；可回到大世界或进入已验证的新一场。
    restarted: bool = False
    energy_before: int | None = None
    planned_runs: int | None = 1  # 独立入口在读出策略前为 None
    later_rounds: list['TrainingReceipt'] = field(default_factory=list)
    charged_cost: int | None = None  # 本场实际按单倍30或双倍60执行；用于连打预算与余额推算
    # 进程内唯一序号，供一键日常按回执身份去重（#105）。不随对象地址变化，不参与相等比较和 repr；
    # 不能由调用方指定，replace 出的新回执另取序号。
    serial: int = field(default_factory=count(1).__next__, init=False, repr=False, compare=False)

    @property
    def rounds(self):
        return (self, *self.later_rounds)


ESTIMATE = '历练预计消耗'
EFFECTIVE = '历练有效场数'
TAKEOVER_HINT = f'若只想接手当前战斗，请关闭「{ALLOW}」'
VERIFIED = '本轮核对场数'
STOP = '历练停止原因'


def configure(task, *, daily=False):
    # 只改新配置的默认值。OK 读取已保存的 json 时保留类型和校验均通过的旧值，不做迁移。
    training_options.configure(task, daily=daily)
    task.default_config.update({ALLOW: False, RATE: SINGLE})
    task.config_type[RATE] = {'type': 'drop_down', 'options': [SINGLE, DOUBLE]}
    # 独立入口此前没有这两个键，旧配置由 OK 补入默认值，仍为单场。
    # 一键日常按实际余额连打：单倍最多 8 场、双倍最多 4 场，均不超过精力上限 240。
    task.default_config.update({RUNS: 8, BUDGET: 480} if daily else {RUNS: 1, BUDGET: 0})
    task.config_type[RUNS] = {'min': 1, 'max': 8}
    task.config_type[BUDGET] = {'min': 0, 'max': 480}
    # 旧配置没有此键，OK 补入 0，与原行为相同。
    task.default_config[RESERVE] = 0
    task.config_type[RESERVE] = {'min': 0, 'max': RESERVE_MAX}
    if hasattr(task, 'config_description'):
        task.config_description[ALLOW] = ('选定副本后另行授权，按场数、倍率和预算上限执行。' if daily else
                                          '授权后按场数、倍率和预算上限执行，默认单场。战斗中接手不领奖，也不续战。')
        task.config_description[RATE] = '新配置默认单倍 30 精力，双倍 60 精力需手动选择。已保存的选择保持不变。'
        if not daily:
            task.config_description[RUNS] = '默认 1 场。多于 1 场时需填写总预算，上一场结算核验后才继续。'
        task.config_description[BUDGET] = '含首场。单场可填 0，多场必填。达到场数或预算上限即停。'
        if daily:
            task.config_description[BUDGET] = ('按当前精力尽可能连打，单倍 30／场、双倍 60／场，'
                                               '余额不足一场即停；场数/预算仅作安全封顶（默认 8 场、480）。')
        task.config_description[RESERVE] = '领奖后至少保留这些精力。设为 0 不预留。'


@dataclass(frozen=True)
class RunPolicy:
    cost: int | None
    runs: int
    budget: int | None
    reserve: int = 0  # 每场扣费后须保留的精力；0 与原行为相同
    fallback_single: bool = False  # 一键日常双倍耗尽后，余量不足60但够30时自动改单倍

    @classmethod
    def read(cls, task, *, daily=False):
        fee = cost(task)
        if not daily and not authorized(task):
            return cls(fee, 1, fee)  # 未授权不消费；场数设置不影响原有的战斗接手。
        runs = task.config.get(RUNS, 3 if daily else 1)
        budget = task.config.get(BUDGET, 180 if daily else 0)
        if type(runs) is not int or not 1 <= runs <= 8 or type(budget) is not int or not 0 <= budget <= 480:
            raise TrainingSkip('连续挑战场数或精力预算设置无效')
        reserve = task.config.get(RESERVE, 0)
        if type(reserve) is not int or not 0 <= reserve <= RESERVE_MAX:
            raise TrainingSkip(f'预留精力设置无效（应为 0～{RESERVE_MAX}）')
        if not budget:
            if runs != 1:
                raise TrainingSkip('连续挑战须填写本轮总精力预算')
            budget = fee
        return cls(fee, runs, budget, reserve, bool(daily and fee == 60))

    def allows(self, paid_rounds):
        return self.cost is not None and self.budget is not None and (paid_rounds+1)*self.cost <= self.budget

    def keeps_reserve(self, balance):
        """余额 balance 付本场费用后仍不低于预留。balance 须是已核实读数；预计值只能用来停止。"""
        return self.cost is not None and balance is not None and balance-self.cost >= self.reserve

    def remaining(self, paid_rounds, balance):
        """已付 paid_rounds 场、当前余额 balance 时，本轮从当前一场起最多还能付费的场数（场数、预算、预留取最严）。

        balance 为 None（未读到）时：预留为 0 只按场数和预算计；预留大于 0 时无法判断，返回 0。"""
        count = 0
        while paid_rounds+count < self.runs and self.allows(paid_rounds+count):
            if balance is None:
                if self.reserve:
                    break
            elif not self.keeps_reserve(balance-count*self.cost):
                break
            count += 1
        return count

    def next_cost(self, paid_rounds, spent, balance):
        """实际执行时下一场的费用：日常双倍优先，余量不足60但够30时改单倍。"""
        if paid_rounds >= self.runs:
            return None
        options = (60, 30) if self.fallback_single else (self.cost,)
        for fee in options:
            if self.budget is None or spent + fee > self.budget:
                continue
            if balance is not None and balance - fee < self.reserve:
                continue
            if balance is None and self.reserve:
                continue
            return fee
        return None


def cost(task):
    rate = task.config.get(RATE)
    return 30 if rate == SINGLE else 60 if rate == DOUBLE else None


@dataclass(frozen=True)
class CostEstimate:
    """运行前展示的消耗上限，不代表实际扣除。reason 非空时不作任何消费承诺。"""
    rate: str | None = None
    cost: int | None = None
    runs: int | None = None
    budget: int | None = None
    max_runs: int = 0
    max_energy: int = 0
    reason: str | None = None
    reserve: int = 0
    fallback: bool = False

    def text(self):
        if self.reason:
            return f'不消耗精力：{self.reason}'
        rate = '单倍' if self.rate == SINGLE else '双倍'
        plan = '单场' if self.runs == 1 and self.budget == self.cost else f'计划 {self.runs} 场 · 预算 {self.budget}'
        text = (f'{rate} {self.cost} 精力/场 · {plan} · 本轮预计最多 {self.max_runs} 场、{self.max_energy} 精力'
                '（上限，不是实际扣除；实际以每场结算核对为准）')
        if self.reserve:
            text += f' · 预留 {self.reserve} 精力：入场前按已核实余额再限场数，扣费后余额不低于预留'
        if self.fallback:
            text += ' · 双倍优先；余额不足60但不少于30时自动改用单倍30，低于30即停'
        return text


def estimate(config, *, daily=False):
    """按与实际执行相同的 RunPolicy 计算本轮最多付费场数和精力；只读配置，不触碰游戏。"""
    target = training_options.selected(config, daily=daily)
    if daily and target == OFF:
        return CostEstimate(reason='历练未启用')
    if target not in TARGETS:
        return CostEstimate(reason='重案回顾目前不自动进入编队' if target == '永恒与瞬息' else '未选择可执行的分类和副本')
    if config.get(ALLOW) is not True:
        return CostEstimate(reason='未授权消耗精力（「允许消耗精力领奖」未开启）')
    holder = SimpleNamespace(config=config)
    if cost(holder) is None:
        return CostEstimate(reason='领取倍率无效，请重新选择')
    try:
        policy = RunPolicy.read(holder, daily=daily)
    except TrainingSkip as error:
        return CostEstimate(config.get(RATE), cost(holder), reason=str(error))
    rounds = 0
    max_energy = 0
    while rounds < policy.runs:
        options = (60, 30) if policy.fallback_single else (policy.cost,)
        fee = next((x for x in options if policy.budget is not None and max_energy + x <= policy.budget), None)
        if fee is None:
            break
        max_energy += fee
        rounds += 1
    if not rounds:
        return CostEstimate(config.get(RATE), policy.cost, policy.runs, policy.budget,
                            reason='本轮精力预算低于单场费用，不入场' + ('' if daily else '；'+TAKEOVER_HINT))
    return CostEstimate(config.get(RATE), policy.cost, policy.runs, policy.budget, rounds, max_energy,
                        reserve=policy.reserve, fallback=policy.fallback_single)


def authorized(task):
    return task.config.get(ALLOW) is True and cost(task) is not None


def locked_detail(frame, hit):
    # 锁定原因会随危情等级和关卡条件变化，只核对详情版式与底部红色提示。
    if not (hit('training_return_enemy', 1415,306,1614,405,.86)
            and hit('training_return_preview', 1415,779,1607,860,.86)):
        return False
    b, g, r = frame[947:1025,1439:1884,:3].astype('int16').transpose(2,0,1)
    return ((r > 148) & (r-g > 78) & (r-b > 75)).sum() >= 120


def _difficulty(frame, task, hit, target, enter):
    from src.daily_flow.modules.training_level import read_levels, level_point
    levels = read_levels(frame, hit)
    if not levels:
        return Scene()
    selected, highest = levels
    if not (1 <= selected <= 6 and 1 <= highest <= 6):
        return Scene()
    if (selected > highest) != (enter is None):
        return Scene()
    def text(box):
        return ''.join(w.text for w in _read(task, frame, box)).replace(' ', '')
    if text((97,37,292,98)) != target:
        return Scene()
    expected = target+'·'+'一二三四五六'[selected-1]+'阶'
    if text((1432,88,1720,157)) != expected:
        return Scene()
    energy = _balance(task,frame,1623)
    if selected != highest:
        return Scene('difficulty',level_point(highest),energy,highest)
    return Scene('enter',enter,energy,highest)


def _entry_fee_ocr(frame, task):
    # 只在入场按钮已认准且原标价模板漏读时，用实际标价行补读。
    try:
        words = read_region_words(frame, task, 1587, 906, 1777, 956)
    except (RuntimeError, AttributeError):
        return False
    return re.fullmatch(r'消耗[:：]?[-−×x]?30', ''.join(words)) is not None


def _marker_readout(evidence):
    return ', '.join(f'{source}=({x},{y}),dx={x-960:+d}' for source, (x,y) in sorted(evidence.items())) or '无'


def _turn_tiles(frame):
    # Only scene background; no minimap, UID, chat or default character position.
    import cv2
    return tuple(cv2.resize(cv2.cvtColor(frame[y:b, x:r, :3], cv2.COLOR_BGR2GRAY),
                            ((r-x)//4, (b-y)//4), interpolation=cv2.INTER_AREA)
                 for x,y,r,b in ((390,155,770,395),(775,155,1155,395),(1160,155,1540,395)))


def _turn_witness(before, after):
    # Diagnostic only. Independent patches must agree before calling it movement.
    import cv2
    import numpy as np
    offsets = []
    if before is None or after is None:
        return '缺少可比较画面'
    for a,b in zip(before,after):
        if min(a.std(),b.std()) < 6:
            continue
        window = cv2.createHanningWindow((a.shape[1], a.shape[0]), cv2.CV_32F)
        (x,y), confidence = cv2.phaseCorrelate(a.astype('float32'), b.astype('float32'), window)
        if confidence >= .38 and abs(y) <= 3:
            offsets.append(4*x)
    if len(offsets) < 2:
        return '画面位移不确定（背景纹理或匹配不足）'
    center = float(np.median(offsets))
    agreeing = sum(abs(x-center) <= 8 for x in offsets)
    if agreeing < 2:
        return '画面位移不确定（各区域不一致）'
    if agreeing == len(offsets) and max(abs(x) for x in offsets) <= 4:
        return f'未见明显横移（估计 {center:+.0f}px，{agreeing} 区一致）'
    return f'画面横移估计 {center:+.0f}px（{agreeing} 区一致，不等同相机角度）'


def _same_view(before, after):
    # 只有无消费的导航按钮可容许少量位移，第三帧使用最新坐标。
    # 奖励标记坐标不参与 Scene 比较；同名指引的标记跳到别处时不算同一画面（#91）。
    if before is not None and after is not None and before.page == after.page and not steady(before, after):
        return False
    return before == after or bool(
        before and before.page in ('prep','list','travel') and before.point and after.point
        and replace(before, point=after.point) == after
        and max(abs(a-b) for a,b in zip(before.point,after.point)) <= 4)


def _retry_cta(frame, task):
    # 已由调用方确认「历练成功／获得／退出历练」；OCR只扫右侧按钮和其费用行。
    if frame[978:1005, 1092:1133, :3].mean() < 140:
        return None, None
    try:
        text = ''.join(read_region_words(frame, task, 1142,969,1288,1010))
        fee = ''.join(read_region_words(frame, task, 1138,918,1291,954))
    except (RuntimeError, AttributeError):
        return None, None
    if text == '再来一次' and re.fullmatch(r'消耗:?[-−]?30', fee):
        return (1214, 989), 30
    return None, None


def recognize(frame, task, hit, in_run=False, target=EXERCISE, *, edge_hit=None, marker_evidence=None,
              near_hint=None, masked_hit=None):
    if training_targets.indirect(hit):
        raise TargetUnavailable('没有副本直达按钮，未前往或追踪')

    def mark(name, x, y, r, b, threshold=.90):
        return hit('training_'+name, x, y, r, b, threshold)

    unknown = Scene()
    if target not in TARGETS:
        return unknown
    if mark('done', 838,185,1090,296,.84):
        leave = mark('exit', 601,936,809,1037,.83)
        if leave and mark('got', 895,253,1033,333):
            retry_point, label_cost = _retry_cta(frame, task) if in_run else (None, None)
            return Scene('result', leave, double_badge=bool(mark('double', 575,410,687,492,.84)),
                         retry_point=retry_point, retry_label_cost=label_cost)
        return unknown
    if mark('payout', 438,246,701,351):
        confirm = mark('confirm', 1040,711,1223,813,.83)
        if not (confirm and mark('confirm_text', 513,337,1039,415)
                and mark('x1', 673,439,963,521,.85) and mark('x2', 669,567,1004,669,.85)):
            return unknown
        texts = [tuple(w.text.lower() for w in _read(task, frame, roi))
                 for roi in ((761,451,941,508),(763,585,1013,640))]
        if texts != [('x30获取奖励',),('x60获取2倍奖励',)]:
            return unknown
        energy = _balance(task, frame, 1742)
        if energy is None or frame[746:780, 1028:1070, :3].mean() < 165:
            return unknown
        def radio(key, y):
            return mark(key, 1284,y-26,1345,y+26,.91)
        one, two = radio('selected',477), radio('selected',611)
        # 亮暗空圈取决于悬停位置，不由行号决定。每行仍要求模板与圆心状态一致。
        empty1 = radio('clear1',477) or radio('clear',477)
        empty2 = radio('clear',611) or radio('clear1',611)
        # 模板之外核对圆心亮点。切换动画中两行同时亮或都暗时不给出确认目标。
        def dots(y):
            return (frame[y-5:y+6, 1309:1320, :3].min(axis=2) > 93).sum()
        if one and not two and empty2 and not empty1 and dots(477) >= 45 and dots(611) < 10:
            return Scene('single', confirm, energy, alternate=empty2)
        if two and not one and empty1 and not empty2 and dots(611) >= 45 and dots(477) < 10:
            return Scene('double', confirm, energy, alternate=empty1)
        return unknown

    if hit('combat_clock',870,140,999,214,.74):
        # 计时器仍在而目标或右侧 HUD 暂时漏检，不接管交互。
        return Scene('battle') if combat.training_visible(frame, hit) else unknown
    key = mark('interact', 896,504,986,628,.81) or mark('reward_f',896,504,986,628,.85)
    if key and mark('take', 1021,505,1223,630,.84):
        return Scene('reward_prompt')
    if in_run:
        if key:
            return unknown
        view = observe_reward_marker(frame, hit, edge_hit, marker_evidence, near_hint=near_hint,
                                     masked_hit=masked_hit)
        if view.reward_marker is not None:
            x, y = view.reward_marker
            try:
                words = read_region_words(frame, task, x-40, y+14, x+40, y+54)
                distance = re.fullmatch(r'([0-9]{1,3})m', ''.join(words), re.IGNORECASE)
                if distance:
                    view = replace(view, reward_distance=int(distance[1]))
            except (RuntimeError, AttributeError):
                pass  # 无距离读数时仍复核标记，不将未知判定为近点。
        return view
    if key and mark('start', 1021,505,1223,630,.86):
        return Scene('open_prompt')
    fee = mark('fee',1553,877,1808,964)
    enter = mark('enter',1525,950,1817,1035,.83)
    if fee or (enter and _entry_fee_ocr(frame, task)):
        return _difficulty(frame,task,hit,target,enter) if enter else unknown
    if locked_detail(frame, hit):
        return _difficulty(frame,task,hit,target,None)
    return unknown if key else training_targets.recognize(frame, task, hit, target)


def execute(task, native, lease, journal, sample, guard, *, target=EXERCISE, receipt=None,
            direct_only=False, turn_probe=None, expected_energy=None, from_restart=False,
            retry_next=False, reserve=0, on_entry=None, daily_fallback=False, round_cost=None):
    if target not in TARGETS:
        raise RuntimeError('未选择可执行的历练目标')
    if receipt is None:
        receipt = TrainingReceipt()
    if receipt.submitted:
        raise RuntimeError('本轮已有历练领奖提交，不再重复')
    picked = [False]
    raw_sample = sample

    def sample(reward=False):
        try:
            return raw_sample(reward)
        except TargetUnavailable as error:
            if picked[0]:
                raise
            raise TrainingSkip(str(error)) from error  # 未在本项列表点击后出现：来源不明，不算本项不可用
    configured_limit = cost(task)
    limit = configured_limit if round_cost is None else round_cost
    allowed = authorized(task)
    reward = False
    search_pages = {'reward_world', 'reward_search_world'}
    search = SearchBudget()  # 本场战后补找共用；下一场重新调用 execute 时重算
    near = NearBudget()  # 本场近点对齐共用；重入近点不重置，下一场重算

    def wait(accepted, timeout=10, *, allow_final_step=False, search_fallback=False, search_edge=None, allow_unread_search=False,
             reason='未确认历练下一步，停止操作', single_walk=None, prompt_first=False):
        until = monotonic()+timeout
        last = None
        stable_world = False
        while monotonic() < until:
            guard()
            view = sample(reward)
            if prompt_first and reward and view.page == 'reward_prompt':
                # F 提示优先于图标对准和连续帧确认：一帧就足以进入领取流程。
                return view
            if view.page == 'result' and 'result' in accepted:
                # 成功过场中角标可能稍晚出现。缺少角标本身不能证明单倍到账。
                if limit == 30 and view.double_badge:
                    raise RuntimeError('单倍提交后出现双倍标记，需人工核对')
                if limit == 60 and not view.double_badge:
                    view = Scene()
            if (single_walk is not None and single_walk[0] is None
                    and view.page == 'reward_walk' and view.reward_marker is not None
                    and abs(view.reward_marker[0]-960) <= 180):
                # 只在调用方明确允许时保留这种单帧画内高置信指引（例如转向后仅出现一帧），
                # 不能把它当作连续确认：nearby_reward 还需按这一帧走一小步后逐帧复核。
                single_walk[0] = view
            if view.page in accepted and _same_view(last, view):
                return view
            stable_world = ((view.page in (search_pages if search_fallback else {'reward_world'})
                             or (search_fallback and view.page == search_edge))
                            and _same_view(last, view))
            last = view
            task.sleep(.08)
        if (allow_final_step or search_fallback) and stable_world:
            return last
        if allow_unread_search and last is not None and (last.page in search_pages | {'unknown', search_edge}
                                                         or last.page in accepted):
            # 未读清，或指引只出现一帧（如转向后由屏边变为画内）：仅交给原地重读，不授权输入。
            return Scene()
        if direct_only and not receipt.entered:
            raise TrainingSkip(reason)
        raise RuntimeError(reason)

    def can_pay():
        return (allowed and authorized(task)
                and (cost(task) == limit
                     or (daily_fallback and configured_limit == 60 and limit == 30)))

    def check_budget():
        guard()
        if not can_pay():
            raise RuntimeError('未授权消耗精力或领取倍率变化，已停止')

    def skip(reason):
        if direct_only:
            raise TrainingSkip(reason)
        return reason

    def below_reserve(energy):
        # 只在余额够付单场、扣费后低于预留时成立；预留 0 时恒为否，原有判断不变。
        return bool(reserve) and energy is not None and limit <= energy < limit+reserve

    def post_battle_energy_ok(actual, expected):
        """战后领取只拒绝少读或异常增加；精力自然恢复每 6 分钟 1 点，允许 +1。"""
        return (isinstance(actual, int) and isinstance(expected, int)
                and expected <= actual <= expected + 1)

    def reserve_reason(energy, action, kind='读到余额'):
        return f'{kind} {energy}，扣除本场 {limit} 后低于预留 {reserve}，{action}'

    def send(view, paid=False):
        check = check_budget if paid else guard
        check()
        journal.assert_clear()
        if view.page == 'reward_prompt':
            # F 提示可能只出现一帧（实机 22:11:36 只捕获到一次）。这一帧本身已是高置信
            # 「领取奖励」提示；不再重新取帧或要求连续两帧，立即按 F，再由 single/double
            # 的到账页面复核结果。误触发时不提交任何点击，也不会产生待核验记录。
            native.activity_keys(('f',), .06, check)
            task.sleep(.06)
            return
        fresh = sample(reward)
        if view.page == fresh.page == 'result':
            fresh = replace(fresh, retry_point=None, retry_label_cost=None)
        if not _same_view(view, fresh):
            raise RuntimeError('历练目标已变化，未发送')
        view = fresh
        if view.page == 'scroll':
            if target != '腐化实验':
                raise TrainingSkip('列表与所选目标不符')
            native.training_scroll(view.point, check)
            task.sleep(.40)
        elif view.page in ('single', 'double'):
            y = 477 if limit == 30 else 611
            if not view.alternate or not (1284 <= view.alternate[0] <= 1345 and abs(view.alternate[1]-y) <= 12):
                raise RuntimeError('未确认目标倍率的未选中圆点')
            native.click_client('training_'+view.page, view.alternate, check)
        elif view.point:
            native.click_client('training_'+view.page, view.point, check)
        elif view.page in ('open_prompt','reward_prompt'):
            native.activity_keys(('f',), .06, check)
        else:
            raise RuntimeError('没有可执行的历练动作')
        task.sleep(.06)

    def search_limit(last, why=None):
        why = why or search.exhausted() or f'累计补找达到 {SECONDS_CAP:.0f} 秒'
        summary = search.summary(last.page)
        task.info_set('历练补找', f'{why}；{summary}')
        return RuntimeError(f'原地补找达到上限（{why}），未找到奖励；{summary}，未移动或领奖')

    def search_reward(view, routes, direction, *, initial=False, turn_cap=None):
        # Same-direction, stationary bounded search. Relative mouse units are
        # not a heading; reaching the limit does not prove a full revolution.
        # 同一场的首次搜索和退回搜索共用 search 的转向、回中、轮次和累计用时上限。
        side = 'left' if direction.startswith('left') else 'right'
        fallback_edge = 'reward_' + side + '_edge'
        candidates = routes if initial else routes - {fallback_edge}
        fallback = search_pages if initial else search_pages | {fallback_edge}
        sweep_direction = side + ('_small' if direction.endswith('_small') else '_far')
        divisor = 1
        if turn_cap:
            suffix, divisor = turn_cap
            sweep_direction = side + suffix
        start = monotonic()
        until = start + max(0., SECONDS_CAP - search.spent)
        previous = view
        rereading = False
        last = view
        try:
            while not search.exhausted() and monotonic() < until:
                check_budget()
                journal.assert_clear()
                fresh = sample(reward)
                last = fresh
                search.saw(fresh.page)
                if fresh.page == 'reward_prompt':
                    search.reason = '补找时出现交互提示，立即确认领取'
                    task.info_set('历练导航', '补找时出现交互提示，立即确认领取')
                    return fresh
                if monotonic() >= until:
                    break
                if fresh.page in candidates and _same_view(previous, fresh):
                    search.reason = f'连续两帧确认 {fresh.page}，交给接近流程'
                    task.info_set('历练导航', f"累计补找 {search.turns} 次后确认新指引：{fresh.page}")
                    return fresh
                if fresh.page not in candidates | fallback | {'unknown'}:
                    search.reason = f'离开战后画面：{fresh.page}'
                    task.info_set('历练补找', search.summary(fresh.page))
                    raise RuntimeError(f'补找期间离开战后画面：{fresh.page}，未继续转动')
                # 未知画面不发输入，等待重新确认；两种已识别大世界属于同一状态，
                # 不因边缘提示闪现就在补找前中断。
                if fresh.page not in fallback or previous.page not in fallback:
                    if conflicting(previous, fresh):
                        search.reason = '相邻两帧奖励方向相反，原地补读'
                    elif fresh.page in candidates:
                        search.reason = f'{fresh.page} 仅一帧，等待复现'
                    elif fresh.page == 'unknown':
                        search.reason = '画面未读清，原地补读'
                    if fresh.page == 'unknown' and not rereading:
                        task.info_set('历练导航', '转动后暂未读清，原地补读，不退出搜寻')
                        rereading = True
                    previous = fresh
                    task.sleep(.08)
                    continue
                if rereading:
                    task.info_set('历练导航', '已重新确认战后画面，沿原方向继续搜寻')
                    rereading = False
                search.before_turn(fresh, divisor)
                if search.exhausted():
                    break
                search.reason = f'{fresh.page}，沿 {sweep_direction} 原地补找'
                outcome = (native.training_turn(sweep_direction, check_budget, divisor=divisor)
                           if divisor > 1 else native.training_turn(sweep_direction, check_budget))
                search.after_turn(outcome)
                if initial and outcome == 'turned':
                    task.info_set('历练导航', f"未见奖励标记，原地向右搜索 {search.turns}/{TURN_CAP}")
                if turn_probe is not None:
                    turn_probe(f"第 {search.rounds} 轮补找 · 累计 {search.turns}/{TURN_CAP} {sweep_direction} {outcome}")
                previous = Scene()
                task.sleep(.16 if outcome == 'turned' else .06)
        finally:
            search.spent += monotonic() - start
        raise search_limit(last)

    def nearby_reward(view, initial_single=False):
        # 只跟踪当前帧可见的同一个领奖标记。A、D 分别计数，近点独立计数。
        # 同一场重入沿用 near 的次数与用时；锚点、阻断与丢标计时只属于本次进入。
        near.entries += 1

        def movement(v):
            if v.page not in ('reward_walk','reward_adjacent') or v.reward_marker is None:
                return None
            dx = v.reward_marker[0]-960
            if abs(dx) < (NEAR_WIDE_PX if near.crossings else 65):
                return 'w'
            if abs(dx) <= 295:
                return 'd' if dx > 0 else 'a'
            return None

        def close(a, b, limit):
            return max(abs(p-q) for p,q in zip(a,b)) <= limit

        def continuous(v):
            # 与本次进入最近一次连续确认的位置比对；跳到别处的标记不授权移动或转向。
            # 只有刚做过横移或对准转向、其后每帧都看得到标记时，才容许横坐标大幅变化；
            # 前进一步后标记会随透视抬高，故仅在这一步放宽纵向；中间丢过标记则两向都收紧。
            # 无标记的屏边提示无法比对。
            if anchor is None or v.reward_marker is None:
                return True
            dx, dy = (abs(a-b) for a,b in zip(v.reward_marker, anchor))
            if forward_shift and abs(v.reward_marker[0] - 960) <= NEAR_FORWARD_CENTER_MAX:
                # 持续 W 后，同一标记会随透视明显抬高并略向中心靠拢。
                return dy <= NEAR_FORWARD_REACQUIRE
            return dy <= NEAR_REACQUIRE[1] and (lateral_shift or dx <= NEAR_REACQUIRE[0])

        def same_target(v):
            return movement(v) if continuous(v) else None

        active_pages = {'reward_walk','reward_adjacent','reward_prompt','reward_world',
                        'reward_search_world','unknown',*TURNS}
        start = monotonic()
        next_step = start
        previous = view
        last = view
        lost_since = None
        anchor = view.reward_marker if movement(view) else None
        anchor_distance = view.reward_distance if anchor else None
        nearest = None
        pending = None      # 上一个移动：(键, 移动前标记, 移动前距离)，待新帧核验
        lateral_shift = False   # 刚横移或对准转向且其后未丢标：容许横坐标跳动
        forward_shift = False   # 刚前进且其后未丢标：标记的透视高度可以明显上升
        missing_marks = 0       # 连续未见领奖标记的采样数；短暂遮挡不立刻抹掉上一步的对齐证据
        blocked = {}        # 本次进入内不再重复的键及原因
        stalls = {'a': 0, 'd': 0, 'w': 0, 'turn': 0}
        exit_reason = '达到阶段时限'
        if initial_single and movement(view) == 'w':
            # 2026-12-21 实机：转向后画内奖励标记只稳定出现一帧，下一帧即 reward_world。
            # 仅在已确认转向后的短暂窗口，允许按这一个高置信画内标记向前一小步；
            # 之后 previous 重置为空，仍须按原来的连续帧/距离/进展规则重新确认。
            check_budget()
            journal.assert_clear()
            pending = ('w', view.reward_marker, view.reward_distance)
            task.info_set('历练导航', f'{near.stage}：奖励标记仅一帧，向前一步后重新复核')
            native.activity_keys(('w',), ALIGNED_HOLD_SECONDS, check_budget,
                                 release_when=lambda: False)
            forward_shift = True
            near.advances += 1
            next_step = monotonic()+.24
            previous = Scene()
            task.sleep(.10)
        try:
            while near.spent + monotonic() - start < NEAR_SECONDS:
                check_budget()
                journal.assert_clear()
                fresh = sample(True)
                last = fresh
                if fresh.reward_marker is None:
                    missing_marks += 1
                    if missing_marks >= NEAR_MISS_GRACE_FRAMES:
                        lateral_shift = False  # 持续丢标：重现的标记须回到原位附近
                        forward_shift = False
                else:
                    missing_marks = 0
                if fresh.page == 'reward_prompt':
                    # 交互提示是最高优先级：看到一帧就交给领取流程，send 会立即按 F。
                    # 不再等待第二帧或继续移动，避免一帧提示闪过后再多花数秒重读。
                    task.info_set('历练导航', f'{near.stage}：交互提示出现，立即确认领取')
                    return fresh
                if fresh.page not in active_pages:
                    exit_reason = '战后页面已变化'
                    break
                if (fresh.page in TURNS and previous.page == fresh.page
                        and continuous(fresh) and continuous(previous)
                        and (fresh.reward_marker is None) == (previous.reward_marker is None)
                        and (fresh.reward_marker is None or close(fresh.reward_marker, previous.reward_marker, 42))):
                    # 连续两帧同一方向提示：目标已离开近点范围，交回对准转向与有界补找。
                    if near.handoffs >= NEAR_HANDOFF_CAP:
                        exit_reason = f'已交回转向 {near.handoffs} 次，目标仍反复离开近点'
                        break
                    near.handoffs += 1
                    task.info_set('历练导航', f'{near.stage}：目标稳定变为 {fresh.page}，交回转向复核')
                    return fresh
                direction = same_target(fresh) if movement(fresh) else None
                if direction:
                    lost_since = None
                elif lost_since is None:
                    lost_since = monotonic()
                    task.info_set('历练导航', f'{near.stage}：暂未确认同一领奖标记，原地补读')
                elif monotonic()-lost_since >= NEAR_LOST:
                    exit_reason = f'连续 {NEAR_LOST:.0f} 秒未重获同一领奖标记'
                    break
                if not (direction and direction == movement(previous)
                        and close(fresh.reward_marker, previous.reward_marker, 42)):
                    previous = fresh  # 丢标、歧义、换位或 F 仅出现一帧时只补读，不走。
                    task.sleep(.10)
                    continue
                marker, distance = fresh.reward_marker, fresh.reward_distance
                pair_jump = (distance is not None and previous.reward_distance is not None
                             and abs(distance-previous.reward_distance) > NEAR_JUMP_M)
                anchor_jump = (distance is not None and anchor_distance is not None
                               and abs(distance-anchor_distance) > NEAR_JUMP_M)
                if pair_jump or anchor_jump:
                    # 读数跳变不作近点或越过的证据，本对帧不移动，以新读数重新起算。
                    task.info_set('历练导航', f'{near.stage}：距离读数跳变 {anchor_distance}→{distance} 米，暂停复核')
                    anchor_distance = None if pair_jump else distance
                    nearest = None
                    previous = fresh
                    task.sleep(.10)
                    continue
                if pending is not None:
                    key, before, before_distance = pending
                    pending = None
                    dx0, dx1 = before[0]-960, marker[0]-960
                    flipped = direction in ('a','d') and dx0*dx1 < 0
                    if key in ('a','d') and flipped:
                        near.crossings += 1
                        task.info_set('历练导航', f'{near.stage}：横移跨过目标，改为放宽正前方容差并小幅对准转向')
                    elif key == 'turn' and flipped:
                        near.aim_divisor = min(16, near.aim_divisor*2)
                    elif key in ('a','d','turn') and abs(dx1) > abs(dx0)+NEAR_GROW_PX:
                        blocked[key] = f'{key} 后偏差由 {dx0:+d} 增至 {dx1:+d}'
                    elif key == 'w' and None not in (distance, nearest) and distance > nearest:
                        blocked[key] = f'前进后距离由 {nearest} 增至 {distance} 米，疑似越过目标'
                    # 前进时标记本就可能原位不动，只有两次都读到且相同的距离才算无进展；
                    # 横移以标记横坐标为证据，距离缺失不额外作证。
                    same_distance = (distance == before_distance if key in ('a','d','turn')
                                     else None not in (distance, before_distance) and distance == before_distance)
                    if close(marker, before, NEAR_STALL_PX) and same_distance:
                        stalls[key] += 1
                        if stalls[key] >= NEAR_STALL_CAP:
                            blocked[key] = f'{key} 连续 {stalls[key]} 次无进展'
                    else:
                        stalls[key] = 0
                if distance is not None:
                    nearest = distance if nearest is None else min(nearest, distance)
                anchor, anchor_distance = marker, distance
                lateral_shift = False
                if (near.stage == '开始对齐' and distance is not None
                        and previous.reward_distance is not None
                        and max(distance, previous.reward_distance) <= 5):
                    near.stage = '近点补位'
                    near.steps = {'a': 0, 'd': 0}
                    near.crossings = 0
                    near.spent, start = 0., monotonic()
                    task.info_set('历练导航', '已确认距奖励点不超过 5 米，左右次数独立重新计数')
                    direction = movement(fresh)
                # 宝箱图标在左就左转视角，在右就右转视角；每次转向后重新读图标，
                # 换边时自动减小转幅。不要再左右横移去“蹭”图标，横移很容易跨过目标。
                # 仅旧合成驱动没有 training_turn 时保留 A/D 兼容；真实 LiveInput 总有它。
                if direction in ('a','d') and callable(getattr(native, 'training_turn', None)):
                    action = 'turn'
                else:
                    action = direction
                if action in blocked:
                    exit_reason = f'{blocked[action]}，停止重复原方向'
                    break
                if (action == 'w' and near.advances >= 36 or action in near.steps and near.steps[action] >= 5
                        or action == 'turn' and near.aims >= NEAR_AIM_CAP):
                    exit_reason = f'{action} 已达本场上限'
                    break
                if monotonic() >= next_step:
                    pending = (action, marker, distance)
                    lateral_shift = action != 'w'
                    forward_shift = action == 'w'
                    missing_marks = 0
                    if action == 'turn':
                        side = 'right' if marker[0] > 960 else 'left'
                        divisor = near.aim_divisor
                        search.before_turn(fresh, divisor)
                        outcome = native.training_turn(side+'_small', check_budget, divisor=divisor)
                        search.after_turn(outcome, aimed=True)
                        if outcome == 'turned':
                            near.aims += 1
                            task.info_set('历练导航', f'{near.stage}：小幅对准转向 {near.aims}/{NEAR_AIM_CAP}'
                                                      f'（1/{divisor}）')
                        else:
                            pending, lateral_shift = None, False  # 只移动了鼠标，画面比较基准不变
                        if search.exhausted():
                            exit_reason = f'补找预算已用尽：{search.exhausted()}'
                            break
                        next_step = monotonic()+.24
                    elif action == 'w':
                        # 用户建议：居中后直接按住 W 连续前进，不再 0.45 秒一步停一下。
                        # 按住期间每隔约 0.08 秒采样一次：出现 F 提示就立刻松开 W 交给 send 按 F；
                        # 若画面变成非行走页或宝箱跑出中区，也先松键重新判断，避免盲按。
                        stop_view = [None]
                        last_check = [monotonic()]

                        def release_on_prompt_or_drift():
                            if stop_view[0] is not None:
                                return True
                            now = monotonic()
                            if now - last_check[0] < .08:
                                return False
                            last_check[0] = now
                            seen = sample(True)
                            if seen.page == 'reward_prompt':
                                stop_view[0] = seen
                                return True
                            if seen.page not in ('reward_walk', 'reward_adjacent', 'unknown'):
                                stop_view[0] = seen
                                return True
                            if (seen.reward_marker is not None
                                    and abs(seen.reward_marker[0] - 960) > 130):
                                stop_view[0] = seen
                                return True
                            return False

                        budget_left = NEAR_SECONDS - (near.spent + monotonic() - start)
                        hold_seconds = min(CONTINUOUS_HOLD_SECONDS, max(.1, budget_left))
                        native.activity_keys(('w',), hold_seconds, check_budget,
                                             release_when=release_on_prompt_or_drift)
                        near.advances += 1
                        next_step = monotonic()+.24
                        if near.advances == 1 or near.advances % 5 == 0:
                            task.info_set('历练导航', f'{near.stage}：对齐后向前 {near.advances}/36；距离 {distance} 米')
                        if stop_view[0] is not None and stop_view[0].page == 'reward_prompt':
                            task.info_set('历练导航', f'{near.stage}：前进中出现交互提示，立即松开 W 并确认领取')
                            return stop_view[0]
                    else:
                        native.activity_keys((direction,), .12, check_budget)  # 驱动只接受 0.12 秒单键 A/D
                        near.steps[direction] += 1
                        task.info_set('历练导航', f'{near.stage}：{"右" if direction == "d" else "左"}移 '
                                                  f'{near.steps[direction]}/5；等待 F 领取')
                        next_step = monotonic()+2
                    previous = Scene()
                    task.sleep(.10)
                    continue
                previous = fresh
                task.sleep(.10)
        finally:
            near.spent += monotonic() - start
        raise RuntimeError(f'近点横移或前进未确认领奖：{near.stage}，末帧={last.page}，'
                           f'原因={exit_reason}，标记={last.reward_marker}，距离={last.reward_distance}，'
                           f'左={near.steps["a"]}/5，右={near.steps["d"]}/5，向前={near.advances}/36，'
                           f'跨过={near.crossings}，对准转向={near.aims}/{NEAR_AIM_CAP}，进入近点={near.entries} 次，交回转向={near.handoffs} 次；未领奖')

    def approach(view, walk, prompt):
        routes = {walk,prompt}
        if reward:
            routes.update(TURNS)
            routes.add('reward_adjacent')
        if view.page not in routes:
            return view
        moves = turns = recentered = 0
        last_walk = None
        turned_after_walk = False
        recent_turn = None
        last_motion = None
        turn_cap = None
        overshoots = 0
        last_edge, edge_streak = None, 0
        settling = False  # 当前 view 是转向后窗口或重读确认的，确认后尚未发输入
        trusted_single = False

        def reread(seed=None):
            # 转向后的短窗口内没有连续两帧同一指引（短暂丢标、屏边转入画面、方向切换只得一帧），
            # 或确认后的下一帧又变了（seed 为该新帧，计作第一帧）。
            # 只原地取新帧，不发输入；连续两帧同一指引且标记位置相近才交回接近流程。
            # 不开新轮、不沿旧方向转动，用时计入同一场补找累计用时；指引反复变化时重读到该时限为止。
            # 自第一帧丢标起持续 REREAD_SECONDS 以上，才交给同一场有界补找。
            search.rereads += 1
            search.reason = '转向后指引未连续确认，原地重读'
            task.info_set('历练导航', '转向后指引未连续确认，原地重读，不转动')
            start = monotonic()
            until = start + max(0., SECONDS_CAP - search.spent)
            previous = fresh = Scene()
            lost, lost_since = 0, None
            if seed is not None:
                previous = fresh = seed
                if seed.page in search_pages | {'unknown'}:
                    lost, lost_since = 1, start
            try:
                while not search.exhausted() and monotonic() < until:
                    check_budget()
                    journal.assert_clear()
                    fresh = sample(reward)
                    search.saw(fresh.page)
                    if fresh.page == 'reward_prompt':
                        search.reason = '重读时出现交互提示，立即确认领取'
                        task.info_set('历练导航', '重读时出现交互提示，立即确认领取')
                        return fresh
                    if monotonic() >= until:
                        # 取帧在时限前开始、时限后才返回：该帧不再算确认，按同场时限停手（PR #96 审查）。
                        search.reason = '同场补找时限内未连续确认指引'
                        break
                    if fresh.page in routes and _same_view(previous, fresh):
                        search.reason = f'转向后原地重读，连续两帧确认 {fresh.page}'
                        task.info_set('历练导航', f'转向后原地重读确认指引：{fresh.page}')
                        return fresh
                    if fresh.page not in routes | search_pages | {'unknown'}:
                        search.reason = f'重读时离开战后画面：{fresh.page}'
                        task.info_set('历练补找', search.summary(fresh.page))
                        raise RuntimeError(f'转向后重读时离开战后画面：{fresh.page}，未继续移动')
                    if fresh.page in search_pages | {'unknown'}:
                        lost += 1
                        if lost == 1:
                            lost_since = monotonic()
                    else:
                        lost = 0
                    if lost >= 2 and monotonic() - lost_since >= REREAD_SECONDS:
                        search.reason = '转向后持续丢标，交给原地补找'
                        return Scene()
                    if fresh.page in routes:
                        search.reason = (f'{previous.page}→{fresh.page}，相邻两帧方向相反，原地重读'
                                         if conflicting(previous, fresh) else
                                         f'{fresh.page} 未连续确认，原地重读')
                    previous = fresh
                    task.sleep(.08)
            finally:
                search.spent += monotonic() - start
            raise search_limit(fresh)

        for _ in range(42):
            turned_direction = None
            just_single, trusted_single = trusted_single, False
            if reward and (view.page in ('reward_world','reward_adjacent')
                           or (view.page == walk and view.reward_marker is not None)):
                view = nearby_reward(view, just_single)
                if view.page == prompt:
                    return view
                # 近点交回稳定的方向提示。画内目标沿用过冲记录，换边时按已有规则减半回转；
                # 只剩屏边提示说明已走过或偏离较多，旧转幅不再适用。
                # 记下交回方向：下一帧短暂丢标时走原地补读与有界补找，而不是判为页面变化。
                last_walk, turned_after_walk = None, False
                settling = False
                recent_turn = (TURNS[view.page], monotonic())
                if view.page.endswith('_edge'):
                    last_motion = turn_cap = None
                last_edge, edge_streak = None, 0
                continue
            if view.page == prompt:
                return view
            check = check_budget if reward else guard
            check()
            journal.assert_clear()
            fresh = sample(reward)
            if reward and fresh.page == 'reward_prompt':
                # 确认指引的下一帧就可能出现一帧 F 提示；它是最高优先级。
                return fresh
            if not _same_view(view, fresh):
                # 接近过程中 F 提示可能恰好出现，取消原移动，先确认新状态。
                if (reward and settling and recent_turn and fresh.page != prompt
                        and fresh.page in routes | search_pages | {'unknown'}):
                    # 转向后刚确认的指引在下一帧又变了（丢标、屏边与画内来回、标记跳位）：回到原地重读。
                    # 已由新帧确认的方向取代转向前的旧方向，持续丢标后的补找也朝确认的一侧。
                    if view.page in TURNS:
                        recent_turn = (TURNS[view.page], recent_turn[1])
                    view = reread(fresh)
                    if view.page in search_pages | {'unknown'}:
                        search.open_round('确认指引后持续丢标')
                        task.info_set('历练导航', f'确认指引后持续丢标，第 {search.rounds} 轮原地补找')
                        view = search_reward(view, routes, recent_turn[0], turn_cap=turn_cap)
                        last_motion = None
                        last_edge, edge_streak = None, 0
                    continue
                if reward and fresh.page in search_pages | {'unknown'} and recent_turn:
                    search.open_round('接近前短暂丢标')
                    task.info_set('历练导航', '接近前短暂丢标，继续原地补找')
                    view = search_reward(fresh, routes, recent_turn[0], turn_cap=turn_cap)
                    last_motion = None
                    last_edge, edge_streak = None, 0
                    continue
                if fresh.page not in routes and fresh.page not in ('unknown','world'):
                    raise RuntimeError('接近目标时页面变化，停止移动')
                view = wait({prompt} if fresh.page == prompt else routes, 3,
                            prompt_first=reward)
                continue
            if reward and search.spent >= SECONDS_CAP:
                # 补找与重读的用时已达同场上限：不再按此前确认的指引前进或转向。
                search.reason = '同场补找时限已到，未继续移动'
                raise search_limit(fresh)
            if view.page == walk and moves < 18:
                native.activity_keys(('w',), .12, check)
                if moves == 0:
                    task.info_set('历练导航', '走向奖励' if reward else '走向历练入口')
                moves += 1
                last_edge, edge_streak = None, 0
                last_walk = monotonic()
                turned_after_walk = False
            elif reward and view.page in TURNS and turns < 12:
                requested = TURNS[view.page]
                side = requested.split('_', 1)[0]
                marker = fresh.reward_marker
                confirmed = (view.reward_marker is not None and marker is not None
                             and max(abs(a-b) for a,b in zip(view.reward_marker,marker)) <= 64)
                if last_motion is not None and last_motion[0] != side:
                    if not confirmed:
                        # 一帧换边或仅屏边提示不能证明真实目标越过中心。
                        if marker is not None:
                            view = fresh
                        task.sleep(.08)
                        continue
                    if overshoots >= 4:
                        raise RuntimeError('已完成 4 次过冲回转，目标仍不稳定，未领奖')
                    overshoots += 1
                    turn_cap = (last_motion[1], last_motion[2]*2)
                    last_motion = None  # 回中或边缘重试不重复累计同一次过冲。
                    task.info_set('历练导航', f'奖励标记确认换边，过冲 {overshoots}/4，按上一转幅度的一半回转')
                divisor = 1
                actual = requested
                if turn_cap is not None:
                    suffix, divisor = turn_cap
                    actual = side + suffix
                search.before_turn(fresh, divisor)
                if search.stills >= STILL_CAP:
                    search.reason = f'{view.page} 持续不变'
                    raise search_limit(fresh)
                outcome = (native.training_turn(actual, check, divisor=divisor)
                           if divisor > 1 else native.training_turn(actual, check))
                if outcome in ('turned', 'recentered', 'edge_retry'):
                    search.after_turn(outcome, aimed=True)
                if outcome == 'turned':
                    turns += 1
                    turned_direction = actual
                    if confirmed:
                        last_motion = (side, actual[len(side):], divisor)
                    elif last_motion is not None and last_motion[0] == side:
                        last_motion = (side, actual[len(side):], divisor)
                    recent_turn = (turned_direction, monotonic())
                    if view.page.endswith('_edge'):
                        edge_streak = edge_streak + 1 if last_edge == view.page else 1
                        last_edge = view.page
                    else:
                        last_edge, edge_streak = None, 0
                    if turn_probe is not None:
                        turn_probe(f'{turns}/12 {actual} turned · 步幅 1/{divisor}')
                elif outcome == 'recentered':
                    recentered += 1
                    if turn_probe is not None:
                        turn_probe(f'回中 {recentered} 次 · 转向 {turns}/12 {actual} recentered · 步幅 1/{divisor}')
                if outcome == 'turned':
                    if turned_after_walk:
                        last_walk = None
                    turned_after_walk = True
                else:
                    last_walk = None
                if outcome == 'edge_retry':
                    task.info_set('历练导航', f'鼠标已到边缘，重新识别奖励方向 {turns}/12')
                elif outcome == 'recentered':
                    task.info_set('历练导航', f'鼠标回中 {recentered} 次，独立计数；已转向 {turns}/12')
                else:
                    direction = '右' if 'right' in TURNS[view.page] else '左'
                    mode = ('屏边大转向' if view.page.endswith('_edge') else
                            '远端大转向' if view.page.endswith('_far') else '对准微调')
                    task.info_set('历练导航', f'奖励在{direction}侧，{mode} {turns}/12')
            else:
                break
            task.sleep(.06)
            can_step = (reward and last_walk is not None and monotonic()-last_walk <= 2)
            direction = turned_direction
            if direction is None and recent_turn and monotonic() - recent_turn[1] <= 2:
                direction = recent_turn[0]
            # Keep the short final approach from a just-confirmed centered box.
            # An off-center target lost after a turn uses in-place reacquisition.
            can_search = reward and direction is not None and (turned_direction is not None or not can_step)
            single_walk = [None]
            view = wait(routes, .64 if can_search else 3, allow_final_step=can_step,
                        search_fallback=can_search, allow_unread_search=can_search,
                        reason='未确认目标指引或交互提示，停止移动',
                        single_walk=single_walk if can_search else None,
                        prompt_first=reward)
            if can_search and view.page in search_pages | {'unknown'}:
                if single_walk[0] is not None and not search.exhausted():
                    view = single_walk[0]
                    trusted_single = True
                    task.info_set('历练导航', '转向后奖励指引仅捕获一帧，按该帧前进一步后复核')
                    continue
                view = reread()
            settling = can_search
            same_edge_stalled = edge_streak >= 4 and view.page == last_edge
            if can_search and (view.page in search_pages | {'unknown'} or same_edge_stalled):
                last_walk = None
                reason = '同侧屏边提示持续，未找到画内奖励' if same_edge_stalled else '转向后丢失奖励指引'
                search.open_round(reason)
                task.info_set('历练导航', f"{reason}，第 {search.rounds} 轮原地补找")
                view = search_reward(view, routes, direction, turn_cap=turn_cap)
                last_motion = None
                last_edge, edge_streak = None, 0
        raise RuntimeError('接近目标未完成，未继续移动')

    journal.assert_clear()
    starts = {'prep','scroll','list','travel','gate_walk','open_prompt','difficulty','enter','battle'}
    if expected_energy is not None:
        starts.add('world')
    view = wait({'battle'} if from_restart else starts, 6)
    if direct_only and expected_energy is None and view.page not in ('prep', 'scroll', 'list'):
        raise NotFromList('一键日常需从历练列表核对直达传送，未接管现场')
    baseline = expected_energy if from_restart else view.energy
    if (daily_fallback and limit == 60 and baseline is not None
            and (baseline < 60 or baseline - 60 < reserve)
            and baseline >= 30 and baseline - 30 >= reserve):
        limit = 30
        task.info_set('历练自动降档', f'当前余额 {baseline} 不足双倍60（或扣后低于预留），本场自动改用单倍30')
    receipt.charged_cost = limit
    start_page = view.page  # 直接从入场页起步时，入场读数与基线是同一帧
    if from_restart:
        # 防御：run_rounds 在预留大于 0 时不原地续战，此处不可达；保留给直接调用 execute 的代码（如 #63）。
        if below_reserve(baseline):
            return skip(reserve_reason(baseline, '未领奖', '预计余额（未核实）'))
        if not can_pay() or baseline is None or baseline < limit:
            return skip('已续战，但预计剩余精力或授权不足，未领奖')
        receipt.energy_before = baseline
    if expected_energy is not None and not from_restart and view.page not in ('gate_walk', 'open_prompt', 'difficulty', 'enter'):
        return skip('连续挑战未回到本副本入口，不重新传送或接管战斗')
    if view.page == 'prep':
        if below_reserve(baseline):
            return skip(reserve_reason(baseline, '未切换历练分类'))
        if not can_pay() or baseline is None or baseline < limit:
            return skip('精力或授权不足，未切换历练分类')
        send(view, True)
        view = wait({'list','scroll'})
        if view.energy != baseline:
            return skip(f'切换历练分类时精力读数变化（{baseline}→{view.energy}），未前往')
    if view.page == 'scroll':
        if below_reserve(baseline):
            return skip(reserve_reason(baseline, '未翻动列表'))
        if not can_pay() or baseline is None or baseline < limit:
            return skip('精力或授权不足，未翻动列表')
        send(view, True)
        view = wait({'list'}, 4, reason='下翻一次后未确认副本按钮')
        if view.energy != baseline:
            return skip(f'翻页时精力读数变化（{baseline}→{view.energy}），未前往')
    if view.page == 'list':
        if below_reserve(baseline):
            return skip(reserve_reason(baseline, '未从历练列表出发'))
        if not can_pay() or baseline is None or baseline < limit:
            return skip('精力或授权不足，未从历练列表出发')
        send(view, True)
        picked[0] = True  # 已核对本项副本卡片并点击；此后到确认快速移动前的不可直达提示属于本项
        if direct_only:
            view = wait({'travel'}, reason='未确认所选历练支持直接快速移动，未执行跑图或追踪')
        else:
            view = wait({'travel','open_prompt','difficulty','enter'})
        picked[0] = False
    if view.page == 'travel':
        if not can_pay():
            return '未授权精力，未确认快速移动'
        send(view, True)
        view = wait({'gate_walk','open_prompt','difficulty','enter'}, 32)
    view = approach(view, 'gate_walk', 'open_prompt')
    if view.page == 'open_prompt':
        send(view)
        view = wait({'difficulty','enter'}, 5, reason='未确认最高已解锁难度或标价')
    if expected_energy is not None and view.page in ('difficulty', 'enter') and view.energy != expected_energy:
        return skip(f'精力读数和上场扣减不符（应剩 {expected_energy}），不继续挑战')
    if view.page == 'difficulty':
        if (not can_pay() or view.energy is None or view.energy < limit
                or (baseline is not None and view.energy != baseline)):
            return skip('切换难度前精力或授权不足')
        if below_reserve(view.energy):  # 读数冲突已在上面按原因停止
            return skip(reserve_reason(view.energy, '未切换难度'))
        wanted, baseline = view.level, view.energy
        send(view, True)
        view = wait({'enter'}, 5, reason='最高档选择后未确认难度')
        if view.level != wanted:
            return skip('选中难度与最高已解锁档不符')
    if view.page == 'enter':
        if (not can_pay() or view.energy is None or view.energy < limit
                or (baseline is not None and baseline != view.energy)):
            return skip('入场前未确认精力与授权，未进入')
        # 与先前读数（列表、难度页或上场扣减后的预计值）一致才称核实；直接从入场页起步只是单次读数。
        confirmed = baseline is not None and (start_page != 'enter' or expected_energy is not None)
        if below_reserve(view.energy):
            return skip(reserve_reason(view.energy, '未进入', '入场前核实余额' if confirmed else '入场页读到余额'))
        baseline = view.energy
        task.info_set('最高已解锁难度', f'第 {view.level} 阶')
        receipt.energy_before = baseline
        if on_entry is not None:
            on_entry(baseline, confirmed)
        receipt.entered = True
        send(view, True)
        view = wait({'battle'}, 32)
    if view.page != 'battle':
        raise RuntimeError('未确认限时战斗')
    receipt.entered = True
    task.info_set('历练', combat.run_combat(task, native, lease, journal, training=True))
    if not can_pay() or baseline is None:
        return '无入场前精力基线或未授权，战斗已停止，未领取或放弃奖励'
    reward = True
    reward_routes = {'reward_walk','reward_adjacent','reward_prompt',*TURNS}
    view = wait(reward_routes | search_pages, 14,
                reason='未确认战后大世界或奖励指引，未转动或领奖', prompt_first=True)
    if view.page in search_pages:
        # 已确认战斗结束且回到可安全原地转动的画面。先向一个方向扫描，
        # 每次重新看画面；方向只在稳定找到奖励提示后才交给接近流程。
        search.open_round('战后未见奖励标记')
        view = search_reward(view, reward_routes, 'right', initial=True)
    view = approach(view, 'reward_walk', 'reward_prompt')
    send(view, True)
    view = wait({'single','double'})
    if not post_battle_energy_ok(view.energy, baseline):
        return f'战后精力与预算基线不一致（应剩 {baseline}~{baseline+1}，实读 {view.energy}），未提交领取'
    desired, label = ('single', '单倍') if limit == 30 else ('double', '双倍')
    if view.page != desired:
        send(view, True)
        view = wait({desired})
    check_budget()
    if (not post_battle_energy_ok(view.energy, baseline) or not view.point
            or not (1040 <= view.point[0] < 1223 and 711 <= view.point[1] < 813)
            or sample(reward) != view):
        raise RuntimeError(f'领奖前未确认精力、{label}选项和领取按钮')
    check_budget()
    plan = ActionPlan('training','training_reward',desired,'training_confirm',
                      f'{target}，入场前精力 {baseline}，{label}标价 {limit}，核对历练成功及获得页面',mutating=True)
    token = journal.begin(plan)
    if not token:
        raise RuntimeError('未取得领取记录')
    try:
        check_budget()
        receipt.submitted = True
        native.click_client('training_confirm', view.point, check_budget)
        result = wait({'result'}, 14)
        journal.confirm(token, f'{label}提交后连续两帧历练成功、获得和退出按钮，未核对库存或剩余精力')
        receipt.verified = True
    except Exception:
        journal.mark_uncertain(token, f'{label}领取结果未明，不重试')
        raise
    # 结算页读不到余额：预留生效时不凭预计值原地续战，退回入口核实后再进。
    if retry_next and not reserve and baseline-limit >= limit and result.retry_point and result.retry_label_cost == 30:
        check_budget()
        journal.assert_clear()
        if sample(True) != result:
            raise RuntimeError('再来一次按钮或结算页已变化，未提交续战')
        retry_token = journal.begin(ActionPlan(
            'training','training_restart','result','training_retry',
            f'{target}：在已核验结算页续战一次；界面标价 30，下一场领奖前再次核对实际精力',
            mutating=True))
        try:
            native.click_client('training_retry', result.retry_point, check_budget)
            reward = False
            wait({'battle'}, 32, reason='点再来一次后未确认进入战斗，未重复点击')
            journal.confirm(retry_token,'再来一次后两张新帧确认限时战斗；实际精力将在下一次领奖前复核')
        except Exception:
            journal.mark_uncertain(retry_token,'续战结果未明，未重复点击；请核对实际精力和游戏状态')
            raise
        receipt.restarted = receipt.exited = True
        task.info_set('历练导航','已通过再来一次原地续战')
        return f'已核验{label}奖励，通过「再来一次」进入下一场'
    reward = False
    send(replace(result, retry_point=None, retry_label_cost=None))
    wait({'open_prompt','gate_walk','world'}, 20)
    receipt.exited = True
    if limit == 30:
        return '已按单倍提交，确认历练成功、获得和退出。未核实实际倍率、数量或剩余精力'
    return '历练成功，已显示双倍奖励并退出。未核对库存或剩余精力'


def open_session(task, native, lease, *, target, settings, navigable=False):
    """一次连续挑战的取帧与守卫。settings() 在设置变化时抛出；队列每项各开一次，识别与守卫不复制。

    返回的 sample(reward=False, *, leaving=False)：leaving 只供独立队列在每次换副本（含第 1 项）的导航阶段使用，
    把副本入口的交互提示或靠近画面改按大世界导航识别，不对该入口做任何操作；其他调用方不传。"""
    gate = FrameGate()
    deadline = monotonic()+min(900, max(10, int(task.config['总超时（秒）'])))
    features = task.executor.feature_set
    checked = False

    def guard():
        lease.assert_valid()
        check_key_runtime(task)
        task.check_exit_policy()
        settings()
        native.check()
        if monotonic() >= deadline:
            raise RuntimeError('历练任务达到总超时')

    turn_last = None
    turn_pending = None
    marker_last = None
    near_hint = None

    def arm_turn_probe(label):
        nonlocal turn_pending
        if turn_last is not None:
            turn_pending = (label, turn_last, marker_last, [])

    def sample(reward=False, *, leaving=False):
        nonlocal checked, turn_last, turn_pending, marker_last, near_hint
        guard()
        frame = gate.accept(task.next_frame(), task.executor, client_size=native.size)
        if (frame.shape[:2] != (1080,1920) or not supported_size(native.size)
                or task.executor.method.hwnd_window is not native.hwnd_window
                or native.hwnd_window.hwnd != native.target):
            raise RuntimeError('历练窗口或客户区变化')
        if not checked:
            from src.daily_flow.modules.training_level import NEEDS as LEVEL_NEEDS
            if not features.check_size(frame) or not all(
                    features.feature_exists('sp_auto_'+k) for k in (*NEEDS,*combat.NEEDS,*LEVEL_NEEDS)):
                raise TrainingSkip('本地历练或战斗模板不完整')
            checked = True

        def hit(name,x,y,r,b,threshold=.90):
            return unique_hit(frame,features,Feature('sp_auto_'+name, (x/1920,y/1080,r/1920,b/1080)),threshold)

        def edge_hit(name,x,y,r,b,threshold):
            return unique_hit(frame,features,Feature('sp_auto_'+name, (x/1920,y/1080,r/1920,b/1080)),
                              threshold, gray=True)

        def masked_hit(name,x,y,r,b,threshold=.90):
            return unique_hit(frame,features,Feature('sp_auto_'+name, (x/1920,y/1080,r/1920,b/1080)),
                              threshold, gray=True, masked=True)

        evidence = {} if reward else None
        if not reward:
            near_hint = None
        view = recognize(frame, task, hit, reward, target, edge_hit=edge_hit if reward else None,
                         marker_evidence=evidence, near_hint=near_hint,
                         masked_hit=masked_hit if reward else None)
        if (reward and view.page in ('reward_walk','reward_adjacent') and view.reward_marker is not None
                and not view.reward_recovered):
            near_hint = view.reward_marker
        if navigable and not reward and (view.page == 'unknown'
                                         or leaving and view.page in ('open_prompt', 'gate_walk')):
            from src.daily_flow.modules.training_nav import navigation_scene
            view = navigation_scene(frame, task, features, hit)
        guard()
        if reward:
            try:
                traceable = view.page in TURNS or view.page in {'reward_world', 'reward_search_world'}
                if turn_pending is not None or traceable:
                    tiles = _turn_tiles(frame)
                    current_marker = view.page + ' [' + _marker_readout(evidence) + ']'
                    if turn_pending is not None:
                        label, before, before_marker, results = turn_pending
                        results.append(_turn_witness(before, tiles) + ' · ' + current_marker)
                        if len(results) == 2:
                            task.info_set('历练转向诊断', f'{label} · 转向前 {before_marker} · 转向后 ' + ' / '.join(results))
                            turn_pending = None
                    turn_last = tiles if traceable else None
                    marker_last = current_marker if turn_last is not None else None
                else:
                    turn_last = None
            except Exception as exc:
                turn_last = turn_pending = None
                task.info_set('历练转向诊断', f'画面比对不可用（{type(exc).__name__}）')
        return view

    return SimpleNamespace(sample=sample, guard=guard, turn_probe=arm_turn_probe)


def run_training(task, native, lease, journal, prepare=None, *, target=EXERCISE, receipt=None, direct_only=False):
    if target not in TARGETS:
        raise RuntimeError('当前历练目标未适配，未执行')
    task.info_set(TARGET, target)

    def settings():
        if training_options.selected(task.config, daily=direct_only) != target:
            raise RuntimeError('历练目标已变化，本轮停止')
        if cost(task) != original_rate or authorized(task) != original_allow:
            raise RuntimeError('历练倍率或授权变化，本轮停止')
        if RunPolicy.read(task, daily=direct_only) != policy:
            raise RuntimeError('历练场数、预算或预留精力变化，本轮停止')

    # 与拆分前相同的顺序：先取总超时和模板集，再读策略。
    session = open_session(task, native, lease, target=target, settings=settings,
                           navigable=prepare is not None)
    original_rate = cost(task)
    original_allow = authorized(task)
    policy = RunPolicy.read(task, daily=direct_only)
    if receipt is not None:
        receipt.planned_runs = policy.runs  # 入场前停止时也显示计划场数
    if original_allow and not policy.allows(0) and not (
            direct_only and policy.fallback_single and policy.budget is not None and policy.budget >= 30):
        raise TrainingSkip('本轮精力预算低于单场费用，未入场' + ('' if direct_only else '；'+TAKEOVER_HINT))
    if prepare:
        prepare(task, native, lease, journal, session.sample, session.guard)
    return run_rounds(policy, task, native, lease, journal, session.sample, session.guard, target=target,
                      receipt=receipt, direct_only=direct_only, turn_probe=session.turn_probe)


def run_rounds(policy, task, native, lease, journal, sample, guard, *,
               target, receipt=None, direct_only=False, turn_probe=None, expected_energy=None):
    """expected_energy：队列中相邻同一副本接续时，上一项末场入场前余额减本场费用；首场即按退回入口再进核对。"""
    if receipt is not None:
        receipt.planned_runs = policy.runs
    results = []
    expected = expected_energy
    from_restart = False
    shown = [None]  # 最近一次「历练有效场数」给出的场数
    played = []  # 本轮各场回执；已核验按 receipt.verified 计，与独立入口「本轮核对场数」一致
    spent = 0  # 已核验场次实际消耗的精力（双倍/单倍混合时逐场累加）

    def show_effective(balance, confirmed, paid):
        if policy.fallback_single:
            count = paid
            energy = spent
            remaining = balance
            while count < policy.runs and remaining is not None:
                candidate = next(
                    (fee for fee in (60, 30)
                     if policy.budget is not None and energy + fee <= policy.budget
                     and remaining - fee >= policy.reserve),
                    None)
                if candidate is None:
                    break
                energy += candidate
                remaining -= candidate
                count += 1
        else:
            count = paid + policy.remaining(paid, balance)
            energy = count * policy.cost
        shown[0] = count
        task.info_set(EFFECTIVE, f'{count} 场 · 预计最多消耗 {energy} 精力（第 {paid+1} 场入场前'
                                 f'{"核实" if confirmed else "读到"}余额 {balance}，预留 {policy.reserve}；'
                                 + ('双倍优先，不足60时自动改用单倍30；' if policy.fallback_single else '')
                                 + '预计值，实际以每场结算核对为准）')
    try:
        for index in range(policy.runs):
            guard()
            journal.assert_clear()
            if index and not (authorized(task) and cost(task) == policy.cost):
                results.append('精力授权或倍率已变化，未开始下一场')
                break
            round_cost = policy.cost
            if policy.fallback_single:
                if index == 0:
                    if policy.budget is None or policy.budget < 30:
                        results.append('预算或剩余精力不足以领取下一场，已停止')
                        break
                    if policy.budget < 60:
                        round_cost = 30
                        task.info_set('历练自动降档', '本轮预算不足双倍60，首场自动改用单倍30')
                else:
                    fee = next(
                        (candidate for candidate in (60, 30)
                         if policy.budget is not None and spent + candidate <= policy.budget
                         and expected is not None and expected - candidate >= policy.reserve),
                        None)
                    if fee is None:
                        results.append('预算或剩余精力不足以领取下一场，已停止')
                        break
                    round_cost = fee
                    if fee != policy.cost:
                        task.info_set('历练自动降档',
                                      f'上一场核验后预计剩余 {expected}；不足双倍60，下一场自动改用单倍30')
            else:
                if index and (not policy.allows(index) or expected < policy.cost):
                    results.append('预算或剩余精力不足以领取下一场，已停止')
                    break
                if index and not policy.keeps_reserve(expected):
                    # 预计值只用来停止；继续时下一场入场前还会核实实际余额。
                    results.append(f'预计剩余精力 {expected}（未核实）扣除下一场 {policy.cost} 后低于预留 {policy.reserve}，已停止')
                    break
            current = receipt if index == 0 and receipt is not None else TrainingReceipt()
            if index and receipt is not None:
                receipt.later_rounds.append(current)
            played.append(current)
            on_entry = (lambda balance, confirmed, paid=index: show_effective(balance, confirmed, paid)) if policy.reserve else None
            try:
                message = execute(task, native, lease, journal, sample, guard, target=target, receipt=current,
                                  direct_only=direct_only, expected_energy=expected, turn_probe=turn_probe,
                                  from_restart=from_restart,
                                  retry_next=bool(index+1 < policy.runs and not policy.reserve
                                                  and ((policy.fallback_single
                                                        and policy.budget is not None
                                                        and spent + round_cost + round_cost <= policy.budget)
                                                       or (not policy.fallback_single
                                                           and policy.allows(index+1)))),
                                  reserve=policy.reserve, on_entry=on_entry,
                                  daily_fallback=policy.fallback_single, round_cost=round_cost)
            except TrainingSkip as error:
                if not index or current.entered or current.submitted:
                    raise
                results.append(f'第 {index+1} 场未入场：{error}')
                break
            done = current.submitted and current.verified and current.exited and current.energy_before is not None
            if policy.runs == 1:
                return message
            results.append(f'第 {index+1} 场：{message}')
            if not done:
                break
            actual_cost = current.charged_cost if current.charged_cost is not None else round_cost
            spent += actual_cost
            expected = current.energy_before - actual_cost
            from_restart = current.restarted
            task.info_set(VERIFIED, index+1)
        return '\n'.join(results)
    finally:
        verified = sum(r.verified for r in played)  # 领奖回执已核验即计入，不论是否已退出结算页
        if shown[0] is not None and verified < shown[0]:
            # 提前停止（含异常）时不保留旧的有效场数。
            task.info_set(EFFECTIVE, f'已核验 {verified} 场后停止（入场时预计最多 {shown[0]} 场），原因见停止原因或结果')
