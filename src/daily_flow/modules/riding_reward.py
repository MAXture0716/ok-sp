"""皇家骑术竞技赛的单次结算。行程扣减和道具页是两段先后出现的回执。"""
from dataclasses import dataclass

from src.daily_flow.contracts import ActionPlan
from src.daily_flow.idle_balance import read_idle_balance as _energy
from src.daily_flow.reward_budget import claim_allowed

NEEDS = ('ride_reward_claim', 'ride_reward_coin')
COST = 25
AMOUNT = 25000


@dataclass(frozen=True)
class Reward:
    state: str
    energy: int | None = None
    point: tuple[int, int] | None = None
    amount: int = 0


def read_reward(frame, task, hit, *, debit_only=False):
    if frame is None or frame.shape[:2] != (1080, 1920):
        return None
    if not (hit('ride_success', 866, 153, 1053, 244) and hit('ride_best', 1159, 240, 1313, 321)):
        return None
    if debit_only:
        energy = _energy(frame, task)
        return Reward('balance', energy) if energy is not None else None
    from src.daily_flow.ocr import read_region_words as _read
    if not hit('ride_items', 887, 474, 1033, 553):
        return None
    claim = hit('ride_reward_claim', 1120, 946, 1310, 1024, threshold=.85)
    again = hit('ride_again', 1140, 949, 1294, 1029, threshold=.86)
    cost = hit('ride_cost', 730, 700, 1190, 772)
    skip = hit('ride_skip', 658, 949, 762, 1029, threshold=.91)
    if claim and cost and skip and not again:
        # 领奖后原地变成重新挑战。只认亮底、费用、预览和领取四项同时匹配的画面。
        if frame[973:1006, 1098:1142, :3].mean() < 175:
            return None
        energy = _energy(frame, task)
        if energy is None or energy < COST:
            return None
        if (''.join(_read(frame, task, 1126, 905, 1304, 951)) != '消耗:25'
                or _read(frame, task, 1130, 960, 1296, 1020) != ('领取奖励',)
                or _read(frame, task, 888, 813, 1032, 859) != (str(AMOUNT),)):
            return None
        return Reward('ready', energy, claim, AMOUNT)
    if not again or claim or cost or skip or not hit('ride_exit', 658, 949, 762, 1029):
        return None
    # 首通额外奖励不纳入常规回执。仅匹配预览中同类货币图标和它下方的数量。
    coin = hit('ride_reward_coin', 628, 541, 1292, 683, threshold=.88)
    if coin:
        x, y = coin
        if _read(frame, task, x-73, y+52, x+73, y+100) == (str(AMOUNT),):
            return Reward('paid', amount=AMOUNT)
    return None


def claim_once(task, native, lease, journal, read, guard, budget) -> int:
    """本次只核验一笔 25 行程。结果不明保留 journal，不能用支付页的旧坐标重试。"""
    from src.daily_flow.modules import riding_tracks

    def enabled():
        # 付费资格绑定本场赛前核实的赛道：须等于本轮冻结赛道且回执已核验（改设置时抛出停止）。
        return (task.config.get('仅测试首圈') is False and claim_allowed(task.config, budget, COST)
                and riding_tracks.paid_ready(task)[0])

    def check():
        lease.assert_valid()
        guard()

    def observe(*, debit_only=False):
        check()
        result = read(debit_only=True) if debit_only else read()
        check()
        return result

    if not enabled():
        allowed, reason = riding_tracks.paid_ready(task)
        if not allowed and claim_allowed(task.config, budget, COST) and callable(getattr(task, 'info_set', None)):
            task.info_set('骑术领奖', reason)
        return 0
    journal.assert_clear()
    before = observe()
    if (not before or before.state != 'ready' or before.amount != AMOUNT or not before.point
            or type(before.energy) is not int or not COST <= before.energy <= 300):
        return 0
    x, y = before.point
    if not (1185 <= x <= 1240 and 969 <= y <= 1010):
        return 0
    # 画面切换时新行程可能与旧领取按钮共存约 0.3 秒。跨过该过渡，再用新帧复核。
    for _ in range(2):
        task.sleep(.18)
        if observe() != before or not enabled():
            return 0
    expected = before.energy-COST
    plan = ActionPlan('riding', 'riding_reward', 'result', 'riding_claim',
                      f'空闲行程 {before.energy} → {expected}，获得道具 {AMOUNT}', mutating=True)
    token = journal.begin(plan)
    if not token:
        raise RuntimeError('骑术领奖记录缺失，未提交')

    def input_guard():
        check()
        if not enabled():
            raise RuntimeError('已关闭骑术领奖或预算变化')

    try:
        input_guard()
        native.click_client('riding_claim', before.point, input_guard)
        for _ in range(30):
            value = observe(debit_only=True)
            if value is not None and value.energy != before.energy:
                if value.state != 'balance' or value.energy != expected:
                    raise RuntimeError('行程变化与费用不符')
                break
        else:
            raise RuntimeError('未读到行程扣减')
        previous = None
        for _ in range(24):
            task.sleep(.12)
            after = observe()
            if after == Reward('paid', amount=AMOUNT) and after == previous:
                journal.confirm(token, plan.expected_effect)
                return COST
            previous = after
        raise RuntimeError('未读到连续两帧的道具回执')
    except Exception as error:
        journal.mark_uncertain(token, '骑术领奖未核验：' + type(error).__name__)
        raise RuntimeError('骑术领奖结果不明，已保留记录，不重试') from error
