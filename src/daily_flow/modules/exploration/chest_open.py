"""单个宝箱的目标跟踪、一次操作和结果核验（#189）。未接入任何任务。

只处理已经识别好的结果，不含识别规则、模板、坐标或文字。凡是游戏事实（箱子状态、提示属于
哪个箱子、按哪个键、奖励属于谁）都由调用方给出，默认未知；未知时不操作，也不判成功。
"""
from contextlib import suppress
from dataclasses import dataclass
from enum import Enum

from src.daily_flow.actions import check_task_runtime
from src.daily_flow.contracts import ActionPlan
from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.journal_parse import ID, LONG_DIGITS

WORLD, REWARD = 'world', 'reward'  # REWARD：盖住画面的奖励弹层
UNKNOWN, NONE, SHOWN, RECEIVED = 'unknown', 'none', 'shown', 'received'  # 奖励证据
LISTED = 'listed'  # reward_owner：物品列表不指明位置。操作后新出现的只算候选，目标另行确认已开或消失后才算到账
CONFIRM_FRAMES = 2  # 连续新帧数；发送前网关另取一张
GONE_FRAMES = 4  # 消失须连续确认的新帧数，防止识别漏掉几帧，初值
CONFIRM_BUDGET, VERIFY_BUDGET, INTERVAL = 12, 40, .15  # 初值，待录像校准
STILL_PIXELS = 4  # 1920×1080 坐标下镜头不动时允许的识别抖动，初值
REWARD_SECONDS = 3.  # 操作后这么久以内新出现的物品列表才算这次的
VERIFY_SECONDS = 6.  # 核验总时限，与次数先到为准：等列表 3 秒，再留出最慢几次读取和一次复核
EVIDENCE_SECONDS = 1.  # 发送前复读从取帧、识别到交给输入驱动的总时限，初值


class State(Enum):
    UNKNOWN = 'unknown'
    UNOPENED = 'unopened'
    OPENED = 'opened'
    RESTRICTED = 'restricted'
    CHANGED = 'changed'  # 镜头没动，但和第一张不一样了；不说明是打开、消失还是被挡住


@dataclass(frozen=True)
class Chest:
    box: tuple  # (x, y, 宽, 高)
    state: State = State.UNKNOWN


@dataclass(frozen=True)
class Prompt:
    owner: int | None = None  # 同一帧 View.chests 的序号；不能用距离推断
    opens_chest: bool = False  # 内容已确认是开普通宝箱，不是通用交互
    key: str = ''
    free: bool = False  # 已确认不消耗任何东西


@dataclass(frozen=True)
class View:
    page: str = 'unknown'
    chests: tuple = ()
    prompt: Prompt | None = None
    reward: str = UNKNOWN  # NONE 表示确认此刻没有奖励反馈
    reward_owner: int | tuple | str | None = None  # chests 的序号、消失前的框，或不指明来源的 LISTED
    still: bool = False  # 已用箱子以外的固定地标确认，镜头与本次第一张画面相比没有动；第一张为真表示地标看得清，可作基准
    empty: tuple = ()  # 已确认看得见、没有遮挡、也没有箱子的位置，写原来的框
    no_prompt: bool = False  # 已确认此刻没有交互提示；prompt 为 None 只表示没读到
    ground: bool = False  # 已确认目标脚下没有动。远处的墙不动时 still 也可能为真，人其实横移了
    items: tuple[tuple[str, int], ...] = ()  # 右侧物品列表，从上到下的 (名称, 数量)。名称可能只读到滚动的一段

    @property
    def clear(self):
        """能作结论的画面：大世界，且镜头确认没有动。操作前后都只用这样的画面。"""
        return self.page == WORLD and self.still is True


@dataclass(frozen=True)
class Outcome:
    target_id: str
    pressed: bool
    opened: bool = False  # 同一目标变为已开，或消失且旁证齐全；为假不代表没有打开
    reward: str = UNKNOWN
    pending: bool = False
    reason: str = ''
    items: tuple[tuple[str, int], ...] = ()  # 同一份新列表里连续读准的行，只说明显示了这些数量


class _Listing:
    """核对操作后新出现的物品列表。只用同一行连续两次同名同量的证据，不推断箱子是否打开。"""

    def __init__(self):
        self.items = ()
        self.conflict = False
        self.started = None
        self.previous = ()
        self.counts = ()
        self.known = {}

    def observe(self, view, elapsed):
        previous, self.previous = self.previous, ()
        if view.reward == NONE and view.clear:
            self.started = None  # 这份列表消失了。即使只读全过一帧，也保留它的行和数量。
            return
        if view.reward_owner != LISTED:
            return  # 中间一帧读不准，不能连算两次，也不重置出现时间
        if self.started is None:
            if self.counts:
                self.conflict = True  # 消失后再次出现算另一份，即使两份内容相同也分不清来源
                return
            self.started = elapsed
        if self.started > REWARD_SECONDS or not view.clear:
            return

        rows = view.items
        if (view.reward not in (SHOWN, RECEIVED) or not isinstance(rows, tuple) or not rows
                or not all(isinstance(row, tuple) and len(row) == 2 and isinstance(row[0], str) and row[0].strip()
                           and type(row[1]) is int and row[1] > 0 for row in rows)):
            self.conflict = True
            return
        counts = tuple(n for _, n in rows)
        positions = {name: i for i, (name, _) in enumerate(rows)}
        if (len(positions) != len(rows) or (self.counts and self.counts != counts)
                or any(self.known.get(name, i) != i for name, i in positions.items())):
            self.conflict = True
            return
        self.known.update(positions)
        self.previous, self.counts = rows, counts
        # 长名称滚动时不猜全名。只保留连续稳定的行，后续画面仍须能核对至少两项。
        if self.items:
            self.items = tuple(row for row in self.items if row in rows)
            if len(self.items) < 2:
                self.conflict = True
        else:
            agreed = tuple(row for row, old in zip(rows, previous) if row == old)
            if len(agreed) >= 2:
                self.items = agreed


def _near(a, b, limit=STILL_PIXELS):
    return len(a) == len(b) and max(abs(x - y) for x, y in zip(a, b)) <= limit


def _overlap(a, b):
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def _alike(old, new, index=None):
    """两组箱子的数量、次序、位置和状态都相同；index 处的状态不比较。"""
    return len(old) == len(new) and all(_near(a.box, b.box) and (i == index or a.state is b.state)
                                        for i, (a, b) in enumerate(zip(old, new)))


class _Track:
    """认定开始时选定的那一个。镜头须全程不动，每一帧都与第一帧比较。操作前跟丢后不再找回。

    箱子数量、次序、每个框的位置和大小（允许差 STILL_PIXELS 像素，不累计）以及其他箱子的状态
    都不变才算同一场景。镜头平移后另一个箱子恰好落在目标原位时，只凭这些分不清，由 View.still 排除。
    """

    def __init__(self, view, at):
        inside = [i for i, chest in enumerate(view.chests)
                  if all(low <= point < low + size for low, point, size in zip(chest.box, at, chest.box[2:]))]
        self.index = inside[0] if len(inside) == 1 else None
        self.first = view.chests
        # 两个框几乎重合时，识别抖动后分不清谁是谁（多半是同一个箱子读成两个）；框太小时，抖动后可能
        # 与原位不再重叠，back 会漏掉它。都不操作。
        if self.index is not None:
            box = self.first[self.index].box
            if min(box[2:]) <= 2 * STILL_PIXELS or any(_near(other.box, box, 2 * STILL_PIXELS) for other in self.others):
                self.index = None

    def placed(self, view):
        return _alike(self.first, view.chests, self.index)

    def same(self, view):
        if self.index is not None and not self.placed(view):
            self.index = None
        return self.index is not None

    @property
    def others(self):
        return self.first[:self.index] + self.first[self.index + 1:]

    def back(self, view):
        """与目标原来的框重叠的箱子状态，不管其他箱子是否对得上。留在自己位置上的旁边箱子不算。"""
        return {chest.state for chest in view.chests if _overlap(chest.box, self.first[self.index].box)
                and not any(_near(chest.box, other.box) for other in self.others)}

    def absent(self, view):
        return _alike(self.others, view.chests)

    def gone(self, view):
        """目标不见了，且能排除遮挡和别的箱子移过来。调用方已确认大世界页面和镜头未动。"""
        prompt = view.prompt
        elsewhere = view.no_prompt is True if prompt is None else prompt.owner in range(len(view.chests))
        return (elsewhere and self.absent(view)
                and any(_near(box, self.first[self.index].box) for box in view.empty))

    def changed(self, view):
        """目标不再是第一张的样子而脚下没动，提示也没了，其他箱子没变。可能只是被挡住，所以不算打开。"""
        return (view.clear and view.ground is True and self.placed(view) and view.chests[self.index].state is State.CHANGED
                and view.prompt is None and view.no_prompt is True)

    def gained(self, view):
        """归到本目标的奖励证据。看不到目标时，须指明是它原来的位置。弹层上看不到地标，只作证据，不作结论。"""
        owner = view.reward_owner
        if isinstance(owner, tuple):
            ours = (view.clear or view.page == REWARD) and _near(owner, self.first[self.index].box)
        else:
            ours = view.clear and self.placed(view) and owner == self.index
        return view.reward if ours else UNKNOWN


def _verdict(view, index, key):
    """这一帧对目标的判断；证据不全时为 None。"""
    if not view.clear:
        return None
    state, prompt = view.chests[index].state, view.prompt
    if state in (State.OPENED, State.RESTRICTED):
        return state
    if (state is State.UNOPENED and prompt is not None and prompt.owner == index and prompt.opens_chest is True
            and prompt.free is True and prompt.key == key and view.reward == NONE and not view.items
            and view.reward_owner != LISTED):
        return 'ready'
    return None


def open_once(task, gateway, lease, driver, recognise, *, target_id, at, key, check, done):
    """对 at 处的箱子最多操作一次。recognise(画面) 返回 View；check 在每次读取前后检查急停、失焦和接管。

    driver.size 是绑定的客户区尺寸。识别结果的坐标为 1920×1080，同一箱子在 chests 中的次序须固定。
    确认阶段证据不足时返回未操作的 Outcome；发送前复读不符或过时，由网关抛 RuntimeError，
    同样没有操作也没有记录。其他异常原样抛出：操作前没有记录，操作后保留记录。
    只有开箱和到账都确认，且最后一张是镜头未动、场景与操作前一致的大世界画面，才清除记录，
    并把编号加入 done（调用方的集合）。done 里的编号直接返回，不取画面也不操作；编号按原样比较，区分大小写。

    操作后目标可能留下已开的外观，也可能消失。消失本身从不算打开，还须同时有归到它的奖励。
    操作前后的每一张都须确认镜头与第一张相比没有动才算数，弹层上的奖励除外。at 须取自第一张之前
    镜头就没有再动过的画面，这里无法核对。被挡住时在核验次数内继续等。
    原位又出现箱子而与已有结论不符时，不看其他箱子，立即按矛盾结束。
    """
    action_id = f'open-{target_id}'
    if not isinstance(target_id, str) or not target_id or not ID.fullmatch(action_id) or LONG_DIGITS.search(action_id):
        raise ValueError('目标编号无法写入待核验记录')
    if not isinstance(key, str) or not key.strip():
        raise ValueError('没有指定按键')
    if not isinstance(done, set):
        raise ValueError('已处理编号须是集合')
    if target_id in done:
        return Outcome(target_id, False, reason='目标已处理，未操作')
    root = gateway.journal
    gateway.journal = root.for_module('exploration')
    try:
        return _open(task, gateway, lease, driver, recognise, target_id, action_id, at, key, check, done)
    finally:
        gateway.journal = root


def _open(task, gateway, lease, driver, recognise, target_id, action_id, at, key, check, done):
    gateway.journal.assert_clear()
    gate = FrameGate()

    def running():
        lease.assert_valid()
        check_task_runtime(task)
        if gateway.expired():
            raise RuntimeError('超过总超时，停止开箱')
        check()

    def look():
        running()
        view = recognise(gate.accept(task.next_frame(), task.executor, client_size=driver.size))
        running()  # 识别期间任务可能已停止、超时或失去租约，这张证据就不能再用
        return view

    view = look()
    if view.still is not True:
        return Outcome(target_id, False, reason='第一张画面没有可作基准的地标，未操作')
    track = _Track(view, at)
    if track.index is None:
        return Outcome(target_id, False, reason='指定位置没有唯一、可区分的宝箱，未操作')
    last, count = None, 0
    for attempt in range(CONFIRM_BUDGET):
        if attempt:
            task.sleep(INTERVAL)
            view = look()
            if not track.same(view):
                return Outcome(target_id, False, reason='目标跟丢，未操作')
        verdict = _verdict(view, track.index, key)
        count = count + 1 if verdict == last else 1
        last = verdict
        if verdict is not None and count >= CONFIRM_FRAMES:
            break
    else:
        return Outcome(target_id, False, reason='目标、提示或按键未连续确认，未操作')
    if last != 'ready':
        return Outcome(target_id, False, reason='目标已开，未操作' if last is State.OPENED else '目标受限，未操作')

    def fresh():
        seen = look()
        return seen, (seen.chests[track.index].box,) if track.same(seen) else ()

    plan = ActionPlan('exploration', action_id, WORLD, key, '同一宝箱由未开变为已开，奖励到账',
                      timeout=EVIDENCE_SECONDS, mutating=True)
    token = gateway.dispatch(plan, lease, driver=driver, observe_fresh=fresh,
                             target_ok=lambda seen, boxes: bool(boxes)
                             and _verdict(seen, track.index, key) == 'ready').token

    pressed, listing = gateway.clock(), _Listing()
    changed = False  # 目标和第一张不一样了。即使有新列表也只是候选
    opened = vanished = looked = False  # looked：连续读成已开，不要求镜头确认，只用来发现矛盾
    reward, hits = UNKNOWN, {}

    def confirm(items=()):
        gateway.journal.confirm(token, '同一目标连续新帧由未开变为已开或消失，且奖励到账')
        done.add(target_id)
        return Outcome(target_id, True, True, RECEIVED, reason='已开，奖励已到账', items=items)

    try:
        for _ in range(VERIFY_BUDGET):
            if gateway.clock() - pressed > VERIFY_SECONDS:
                break
            task.sleep(INTERVAL)
            view = look()
            listing.observe(view, gateway.clock() - pressed)  # 目标矛盾时也要核对最后一帧的数量
            back = track.back(view)
            if State.RESTRICTED in back or (looked and State.UNOPENED in back) or (
                    vanished and back) or (changed and back - {State.CHANGED, State.OPENED}):
                opened = changed = vanished = False  # 读数前后矛盾，不采信。操作前已确认不是受限的箱子
                break
            state = view.chests[track.index].state if view.clear and track.placed(view) else State.UNKNOWN
            if listing.conflict:
                break
            gained = track.gained(view)
            facts = (state, gained, view.clear and track.gone(view), 'looked' if State.OPENED in back else None,
                     'changed' if track.changed(view) else None)
            hits = {fact: hits.get(fact, 0) + 1 for fact in facts}
            for level in (SHOWN, RECEIVED):
                if hits.get(level, 0) >= CONFIRM_FRAMES and reward != RECEIVED:
                    reward = level
            looked = looked or hits.get('looked', 0) >= CONFIRM_FRAMES
            vanished = vanished or hits.get(True, 0) >= GONE_FRAMES
            changed = changed or hits.get('changed', 0) >= CONFIRM_FRAMES
            opened = (opened or hits.get(State.OPENED, 0) >= CONFIRM_FRAMES
                      or vanished and reward in (SHOWN, RECEIVED))
            if opened and reward == RECEIVED and view.clear and (track.placed(view) or track.absent(view)):
                return confirm()
        # 列表没有归属。等核验窗口结束再使用，避免前两帧一致、后帧冲突时过早清除记录。
        if listing.items and not listing.conflict:
            if reward != RECEIVED:
                reward = SHOWN
            if view.clear and ((opened and state is State.OPENED) or (vanished and track.gone(view))):
                running()
                return confirm(listing.items)
    except Exception as error:
        with suppress(Exception):  # 记录仍在，不覆盖原异常
            gateway.journal.mark_uncertain(token, f'核验中断：{type(error).__name__}')
        raise
    reason = ('物品列表或数量冲突，奖励未核实' if listing.conflict
              else '已开且奖励已到账，但没有回到可核对的画面' if opened and reward == RECEIVED
              else '已开，奖励未确认到账' if opened else '奖励已到账，开箱状态未确认' if reward == RECEIVED
              else '目标已消失，没有奖励证据' if vanished else '目标变了、有新列表，不能证明已打开' if changed and listing.items
              else '目标变了，没有新列表' if changed else '开箱结果不明')
    gateway.journal.mark_uncertain(token, reason)
    return Outcome(target_id, True, opened, reward, True, f'{reason}，保留待核验记录，不重试',
                   items=() if listing.conflict else listing.items)
