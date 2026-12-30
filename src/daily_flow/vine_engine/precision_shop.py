"""Deterministic paired shop rollouts. All gains are in projected seconds."""
from dataclasses import dataclass, replace
from functools import lru_cache
import math
import random
import time
from typing import NamedTuple

from . import advise, es_value, market
from .precision_core import (
    CompiledScorer,
    GROW_NAMES,
    GROW_STEP,
    add_growth,
    build_pool,
    economy_for_role,
    sort_codes,
    stable_seed,
)
from .precision_exact import growth_seconds
from .precision_play import _rollout, rollout_from_state

_NATIVE_ROLLOUT = rollout_from_state
_UNSET = object()

# All modeled knowers supported by advise.evaluate + market
MODELED = es_value.MODELED
TARGETS_14 = es_value.TARGETS


@dataclass(frozen=True, slots=True)
class ShopPlan:
    kind: str                 # 'buy', 'swap', 'reroll', 'leave'
    slot: int | None = None   # index in offers list
    sell_index: int | None = None
    refund: int | None = None
    gain: float = 0.0
    reason: str = ''


def project_targets(round_no: int, total_rounds: int, role: int | None, cur_target: int | None) -> tuple[int, ...]:
    """Return tuple of future round targets (index 0 = next round = round_no + 1)."""
    left = max(0, total_rounds - round_no)
    if left == 0:
        return ()
    # Exact 14-round Red Rose / Lauren curve
    if total_rounds == 14 and role in (1, 3, None):
        return TARGETS_14[round_no:]

    # Smooth log-interpolated curve calibrated to observed cur_target (or default scale)
    log_t = [math.log(t) for t in TARGETS_14]

    def interp_log(frac: float) -> float:
        pos = max(0.0, min(1.0, frac)) * 13.0
        lo = int(pos)
        hi = min(13, lo + 1)
        alpha = pos - lo
        return log_t[lo] * (1.0 - alpha) + log_t[hi] * alpha

    denom = max(1, total_rounds - 1)
    cur_f = (round_no - 1) / denom
    base_log = interp_log(cur_f)
    anchor = cur_target if (cur_target and cur_target >= 100) else int(round(math.exp(base_log)))
    out = []
    for r_next in range(round_no + 1, total_rounds + 1):
        nf = (r_next - 1) / denom
        est = int(round(anchor * math.exp(interp_log(nf) - base_log)))
        out.append(max(150, est))
    return tuple(out)


def refund_for(k: dict) -> int | None:
    """Strict safe refund calculation (never sells fated, unverified, or 特权)."""
    name = k.get('name')
    if (
        k.get('fated') is not False
        or not isinstance(k.get('description'), str) or not k['description'].strip()
        or market.sale_status({'desc': k['description'], 'sellable': k.get('sellable')}) is False
        or not isinstance(name, str) or name == '特权'
        or name not in MODELED
        or type(k.get('paid')) is not int
        or not 2 <= k['paid'] <= 18
    ):
        return None
    return k['paid'] // 2


def _apply_round_growth(knowers: list[dict], scorer: CompiledScorer, grown: tuple[int, ...], kuxiu_triggered: bool) -> list[dict]:
    """Return new knower list with observed round growth applied (never mutates input)."""
    out = [dict(k) for k in knowers]
    if grown and scorer.active_grows:
        for d_pos, d in enumerate(scorer.active_grows):
            inc = grown[d_pos] * GROW_STEP[d]
            if inc:
                gname = GROW_NAMES[d]
                for k in out:
                    if k.get('name') == gname:
                        k['red'] = k.get('red', 0) + inc
    if kuxiu_triggered:
        for k in out:
            if k.get('name') == '苦修':
                k['mult'] = round(k.get('mult', 1) + 0.3, 2)
    return out


def _project_knowers(knowers: list[dict], avg_red_per_round: dict[str, float], avg_kuxiu_per_round: float, delta_rounds: int) -> list[dict]:
    """Project measured per-round growth forward by delta_rounds."""
    if delta_rounds <= 0:
        return knowers
    out = [dict(k) for k in knowers]
    for k in out:
        name = k.get('name', '')
        r_inc = avg_red_per_round.get(name, 0.0)
        if r_inc > 0:
            k['red'] = k.get('red', 0) + r_inc * delta_rounds
        if name == '苦修' and avg_kuxiu_per_round > 0:
            k['mult'] = round(k.get('mult', 1) + 0.3 * avg_kuxiu_per_round * delta_rounds, 2)
    return out


# Median costs for retry projections and five-field rollout providers.
PLAY, DISCARD = 13.56, 5.31
BUY, SELL, REROLL = 5.1, 4.5, 6.5
SCREEN = 3
# Estimated future value in seconds beyond a fixed-loadout rollout. Growth
# and reliable blue bonuses scale with later purchases. The alternative is
# reserving the slot and clues for a future shelf.
CONTINUATION = {
    '孤行之冠': 70, '双射之冠': 54, '稳定结构': 38, '苦修': 35, '节俭': 35,
    '孪生之冠': 18, '公信之冠': 18, '奇巧之冠': 16, '饱和集': 16,
    '穷途之冠': 10, '储君之冠': 10, '二进之冠': 6, '同盟': 6,
}
SYNERGIES = (
    {'同盟', '亲与爱', '血亲之冠', '同乐之冠', '同心拉格'},
    {'跳跃', '流淌之冠', '顺与从', '五月拉格'},
    {'双射之冠', '双子之冠', '孪生之冠', '二进之冠', '琥珀拉格'},
    {'默契之冠', '镜中之冠', '双料拉格'},
    {'群像', '首秀', '上流阶层', '安可', '加冕'},
    {'孤行之冠', '弃子之冠', '稳定结构', '二进之冠'},
    {'奇巧之冠', '奇数至上'},
    {'偶合之冠', '偶数至上'},
    {'众者之冠', '三花拉格', '烟熏拉格'},
    {'节俭', '穷途之冠', '苦修'},
)


@dataclass(frozen=True, slots=True)
class _Path:
    loss: float = 0.0
    extra: float = 0.0
    won: bool = False
    survived: bool = True
    one: bool = False
    coverage: float = 0.0


@dataclass(slots=True)
class _PathAcc:
    loss: float = 0.0
    extra: float = 0.0
    won: bool = False
    survived: bool = True
    one: bool = False
    coverage: float = 0.0


class _Candidate(NamedTuple):
    kind: str
    slot: int
    sold: int | None
    state: dict
    cost: int
    uses_slot: bool
    credit: int


@dataclass(frozen=True, slots=True)
class _Scenario:
    """Immutable cache keys let consecutive scans reuse identical CRN blocks."""
    role: int | None
    round_no: int
    total_rounds: int
    targets: tuple[int, ...]
    full_deck: tuple[int, ...]
    max_plays: int
    max_disc: int
    play_income: float
    disc_income: float = 0.0

    @property
    def left(self):
        return len(self.targets)

    @lru_cache(maxsize=128)
    def _get_decks(self, n_decks, salt):
        rng = random.Random(stable_seed('precision_shop_v1', self.role, self.round_no, self.total_rounds, salt))
        decks = []
        for _ in range(n_decks):
            d = list(self.full_deck)
            rng.shuffle(d)
            decks.append(tuple(d))
        return tuple(decks)

    @lru_cache(maxsize=64)
    def _horizons(self):
        # In a short three-play campaign a single skipped round can hide
        # a large jump in the target. Carry each survivor's actual growth.
        if self.max_plays == 3 and self.left <= 7:
            return tuple((r, .86 ** r) for r in range(self.left))
        # Linear quadrature over the unsampled rounds. Later shops can still
        # repair the build, so discount their contribution to today's decision.
        steps = sorted({0, min(1, self.left - 1), self.left - 1})
        if self.left > 5:
            steps.insert(2, 4)
        weights = dict.fromkeys(steps, 0.0)
        for j, step in enumerate(steps):
            prev = steps[j - 1] if j else 0
            weights[step] += .86 ** step
            for r in range(prev + 1, step):
                share = (r - prev) / (step - prev)
                weights[prev] += (1 - share) * .86 ** r
                weights[step] += share * .86 ** r
        return tuple(weights.items())

    def _simulate_uncached(self, key, hand_sz, start, stop, rollout):
        """One paired observation per deck, including the cost of the first loss."""
        cards, levels, _ = key
        st = dict(knowers=[dict(id=k, name=n, red=r, blue=b, mult=m, joy=j)
                           for k, n, r, b, m, j in cards], levels=dict(levels))
        scorer = CompiledScorer(st)
        horizons = self._horizons()
        alive = list(range(stop - start))
        engines = [scorer] * len(alive)
        held = [st['knowers']] * len(alive)
        observed = [()] * len(alive)
        kuxiu_hits = [0] * len(alive)
        paths = [_PathAcc() for _ in alive]
        tail = sum(w for _, w in horizons)
        for j, (step, weight) in enumerate(horizons):
            if not alive:
                break
            tail -= weight
            salt = 101 * (step + 1) if step <= 1 else 303 + step
            decks = self._get_decks(stop, salt=salt)
            target = self.targets[step] + 1
            growth_credit = growth_seconds(self.left - step - 1)
            survivors = []
            cache = {}
            for i in alive:
                engine = engines[i]
                deck = decks[start + i]
                hand = sort_codes(deck[:hand_sz])
                pile = list(deck[hand_sz:])
                if rollout is _NATIVE_ROLLOUT:
                    won, p, d, growth, score, clicks = _rollout(
                        hand, pile, self.max_plays, self.max_disc, target, engine,
                        engine.slot_growth_weights(), (), None, growth_credit=growth_credit)
                    # Subtract the same one-card play from every path. The
                    # remaining clicks include both discards and plays.
                    extra = (9.5 * (self.max_plays - p - 1) + 1.65 * (self.max_disc - d)
                             + .70 * (clicks - 1))
                else:
                    won, p, d, growth, score = rollout(
                        hand, pile, self.max_plays, self.max_disc, target, engine,
                        engine.slot_growth_weights())
                    extra = (self.max_plays - p - 1) * PLAY + (self.max_disc - d) * DISCARD
                path = paths[i]
                path.loss += weight * extra
                if step == 0:
                    path.won = bool(won)
                    path.coverage = score / (score + target)
                    path.one = won and p == self.max_plays - 1
                    if won:
                        path.loss -= p * self.play_income + d * self.disc_income
                if not won:
                    # At fixed throughput, losing forfeits the time invested
                    # through this round plus a restart. Count that only once.
                    # Future shops make distant failures less predictive.
                    retry = 18 + (self.round_no + step + 1) * (14.2 + 1.6 * PLAY)
                    path.loss += retry / (1 + 1.35 * step) ** 1.5
                    path.loss += tail * (self.max_plays - 1) * PLAY
                    path.loss += weight * PLAY * max(0, 1 - score / target)
                    path.survived = False
                    continue
                path.extra += weight * extra
                survivors.append(i)
                if j + 1 == len(horizons) or not (scorer.active_grows or scorer.has_kuxiu):
                    continue
                kx = scorer.has_kuxiu and d >= 3
                observed[i] = add_growth(observed[i], growth)
                kuxiu_hits[i] += int(kx)
                sig = (engine, observed[i], kuxiu_hits[i], growth, kx)
                if sig not in cache:
                    ks = _apply_round_growth(held[i], scorer, growth, kx)
                    skipped = horizons[j + 1][0] - step - 1
                    if skipped:
                        rate = .85 / (j + 1)
                        red = {GROW_NAMES[dim]: rate * GROW_STEP[dim] * val
                               for dim, val in zip(scorer.active_grows, observed[i])}
                        ks = _project_knowers(ks, red, rate * kuxiu_hits[i], skipped)
                    cache[sig] = ks, CompiledScorer(dict(st, knowers=ks))
                held[i], engines[i] = cache[sig]
            alive = survivors
        return tuple(_Path(p.loss, p.extra, p.won, p.survived, p.one, p.coverage) for p in paths)

    @lru_cache(maxsize=256)
    def simulate(self, key, hand_sz, start, stop, rollout):
        return self._simulate_uncached(key, hand_sz, start, stop, rollout)


class PrecisionShop:
    """Compare action costs with discounted play time and restart risk."""

    def __init__(
        self,
        st: dict,
        money: int,
        round_no: int,
        total_rounds: int,
        *,
        role: int | None = None,
        cur_target: int | None = None,
    ):
        if any(isinstance(v, bool) for v in (money, round_no, total_rounds, role)):
            raise TypeError('money, round_no, total_rounds, and role must not be bool')
        self.st = dict(st, enhanced=True, no_face=st.get('no_face', role == 3))
        self.money = int(money)
        self.round_no = int(round_no)
        self.total_rounds = int(total_rounds)
        self.role = None if role is None else int(role)
        self.left = max(0, self.total_rounds - self.round_no)
        self.econ = economy_for_role(self.role)
        # A future upgrade is harder to finance without interest. Larger
        # hands also make more of today's offers useful immediately.
        option_rounds = 12 if not self.econ.interest_enabled else (8 if self.role == 5 else 5)
        self._option_weight = min(1, max(0, self.left - 1) / option_rounds)
        self.targets = project_targets(self.round_no, self.total_rounds, self.role, cur_target)

        # Clean base_hand (caller must pass base_hand WITHOUT 特权; safeguard >= 1)
        self.base_hand = max(1, int(st.get('base_hand', 10 if self.role == 5 else 8)))
        self.max_plays = max(1, int(st.get('max_plays', 3 if self.role == 2 else 4)))
        self.max_disc = max(0, int(st.get('max_disc', 3)))

        # Build base deck for this role once
        pool_st = dict(
            suits=st.get('suits') or ('MF' if self.role == 6 else 'MRSF'),
            copies=st.get('copies', 2 if self.role == 6 else 1),
            no_face=bool(st.get('no_face', self.role == 3)),
            seen=(),
        )
        self.full_deck = list(build_pool((), pool_st).cards)
        self._scenario = _Scenario(self.role, self.round_no, self.total_rounds, self.targets, tuple(self.full_deck),
                                   self.max_plays, self.max_disc,
                                   self._coin_value() * self.econ.remaining_play_income,
                                   self._coin_value() * self.econ.remaining_discard_income)
        self._rollout_id = id(rollout_from_state)
        self._paths = {}
        self._val_cache = {}
        self._survivors = {}

    def _get_decks(self, n_decks: int, salt: int = 0) -> list[list[int]]:
        return [list(d) for d in self._scenario._get_decks(n_decks, salt)]

    def _hand_size(self, st: dict) -> int:
        return self.base_hand + sum(1 for k in st['knowers'] if k.get('name') == '特权')

    def _state_key(self, st: dict, n_decks: int):
        ks = tuple(
            (k.get('id'), k.get('name'), k.get('red', 0), k.get('blue', 0),
             k.get('mult', 1), k.get('joy', 1))
            for k in st['knowers']
        )
        lv = tuple(sorted((h, tuple(v)) for h, v in st['levels'].items() if v))
        return (ks, lv, n_decks)

    def _sync_rollout_cache(self):
        rid = id(rollout_from_state)
        if rid != self._rollout_id:
            self._rollout_id = rid
            self._paths.clear()
            self._val_cache.clear()
            self._survivors.clear()

    def _simulate(self, st, start, stop):
        rollout = rollout_from_state
        key = self._state_key(st, 0)
        hand_sz = self._hand_size(st)
        try:
            hash(rollout)
        except TypeError:
            return self._scenario._simulate_uncached(key, hand_sz, start, stop, rollout)
        return self._scenario.simulate(key, hand_sz, start, stop, rollout)

    def _samples(self, st, n):
        self._sync_rollout_cache()
        key = self._state_key(st, 0)
        rows = self._paths.setdefault(key, [])
        # Fetch along canonical chunk stops so prefer / sell_pair / should_refresh
        # reuse identical cached prefix blocks across consecutive shop scans.
        for stop in (SCREEN, 8, 12, 16, 28, 36):
            if len(rows) < stop <= n:
                rows.extend(self._simulate(st, len(rows), stop))
        if len(rows) < n:
            rows.extend(self._simulate(st, len(rows), n))
        return rows[:n]

    def evaluate_loadout(self, st: dict, n_decks: int = 10) -> tuple[float, float, float]:
        """Return negative projected seconds lost, next survival and coverage."""
        if not self.targets:
            return 0.0, 1.0, 1.0
        if n_decks <= 0:
            raise ValueError('n_decks must be positive')
        self._sync_rollout_cache()
        key = self._state_key(st, n_decks)
        if key not in self._val_cache:
            paths = self._samples(st, n_decks)
            alive = frozenset(i for i, row in enumerate(paths) if row.won)
            self._survivors[key] = alive
            self._val_cache[key] = (-sum(r.loss for r in paths) / n_decks,
                                    len(alive) / n_decks,
                                    sum(r.coverage for r in paths) / n_decks)
        return self._val_cache[key]

    def _coin_value(self):
        # A clue can finance part of a later upgrade. No resale value at the end.
        reserve = 25 if self.econ.interest_enabled else 10
        return .72 * min(1, max(0, self.left - 1) / 4) * min(1, reserve / max(1, self.money))

    def _economic_penalty(self, cost: int, uses_slot: int) -> float:
        m = self.money
        cap = self.econ.interest_cap
        lost = min(cap, m // 5) - min(cap, (m - cost) // 5) if self.econ.interest_enabled else 0
        free = self.st['slots'] - len(self.st['knowers'])
        # Filling the last slot loses the option to take a later engine,
        # especially for roles where sell_pair is unavailable.
        slot_cost = (20 if self.role == 1 else 46) * self._option_weight
        return (cost + 2 * lost) * self._coin_value() + sum(
            slot_cost / (free - i) for i in range(uses_slot))

    def _income_bonus(self, name: str) -> float:
        if name != '白银生长':
            return 0.0
        return 4 * (self.left - 1) * self._coin_value() * .75

    def candidates(self, items: list[dict], allow_sale: bool = True):
        """Yield all legal (kind, slot, sell_index, new_st, cost, uses_slot, refund)."""
        yield from self._candidates(self.st, self.money, items, allow_sale)

    def _candidates(self, st, money, items, allow_sale):
        held_names = {k['name'] for k in st['knowers']}
        free = st['slots'] - len(st['knowers'])

        for slot, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            n = item.get('name')
            price = item.get('price')
            if not isinstance(n, str) or type(price) is not int or not 1 <= price <= 18:
                continue
            if not isinstance(item.get('desc', ''), str):
                continue
            if n in market.LAGER:
                if price > money:
                    continue
                h, b, r = market.LAGER[n]
                a, c = st['levels'].get(h, advise.BASE[h])
                new_lv = dict(st['levels'])
                new_lv[h] = [a + b, c + r]
                yield _Candidate('buy', slot, None, dict(st, levels=new_lv), price, False, 0)
            elif n in MODELED and n not in held_names:
                indices = [None] if free > 0 else (range(len(st['knowers'])) if allow_sale and free == 0 else ())
                for i in indices:
                    credit = 0 if i is None else refund_for(st['knowers'][i])
                    if credit is None or price > money + credit:
                        continue
                    remaining = [k for j, k in enumerate(st['knowers']) if j != i]
                    # Use the same effect recognition and slot eligibility as bought().
                    rated = market.rate(dict(st, knowers=remaining), n, item.get('desc') or '')
                    if not rated or not rated[1]:
                        continue
                    rec = dict(rated[1], paid=price, description=item.get('desc'), fated=market.sale_status(item) is False)
                    new_st = dict(st, knowers=remaining + [rec])
                    if i is not None:
                        ceiling = CompiledScorer(new_st).round_upper_bound(
                            self.full_deck, self._hand_size(new_st), self.max_plays, self.max_disc)
                        if not self.targets or ceiling <= self.targets[0]:
                            continue
                    yield _Candidate('buy' if i is None else 'swap', slot, i, new_st, price - credit, i is None, credit)

    def _continuation(self, action, name):
        # A sale must pay for itself from the paired observations alone.
        if action.sold is not None or self.left <= 1:
            return 0.0
        value = CONTINUATION.get(name, 0)
        if self.role == 6 and name in ('饱和集', '血亲之冠', '亲与爱', '金月之冠', '长风之冠', '同心拉格'):
            value += 15
        if action.uses_slot:
            k = action.state['knowers'][-1]
            value += .6 * k.get('blue', 0) + 1.8 * k.get('red', 0) + 26 * (k.get('joy', 1) - 1)
        reserve = 24 if action.uses_slot else 9
        return self._option_weight * (.85 * value - .95 * reserve)

    def _net_gain(self, candidate, items, value_delta, second=None):
        actions = (candidate, second) if second else (candidate,)
        income = sum(self._income_bonus(items[a.slot]['name']) for a in actions)
        if candidate.sold is not None:
            income -= self._income_bonus(self.st['knowers'][candidate.sold]['name'])
        seconds = BUY * len(actions) + SELL * (candidate.sold is not None)
        penalty = self._economic_penalty(sum(a.cost for a in actions), sum(a.uses_slot for a in actions))
        future = sum(self._continuation(a, items[a.slot]['name']) for a in actions)
        # Never promote an otherwise inert upgrade on its prior alone.
        future = min(future, max(0, value_delta))
        return value_delta + future + income - seconds - penalty

    def _pairs(self, ranked, items):
        """Try both orders for complementary knowers. Swaps must come first."""
        seen = set()
        if len(items) < 2:
            return
        for i, (_, first) in enumerate(ranked):
            name = items[first.slot]['name']
            for second in self._candidates(first.state, self.money - first.cost, items, False):
                if first.slot == second.slot:
                    continue
                other = items[second.slot]['name']
                top_two = i == 0 and len(ranked) > 1 and second.slot == ranked[1][1].slot
                multiplier = second.uses_slot and (other in ('苦修', '亲与爱', '顺与从')
                                                    or second.state['knowers'][-1].get('joy', 1) > 1)
                if not (top_two or (name == other and name in market.LAGER)
                        or (name in GROW_NAMES and multiplier) or any(name in g and other in g for g in SYNERGIES)):
                    continue
                # A Lager commutes with a knower. Keep the stronger first step.
                key = self._state_key(second.state, 0), first.sold, first.cost + second.cost
                if key not in seen:
                    seen.add(key)
                    yield first, second
                    if len(seen) == 5:
                        return

    def _safe(self, state, n, swap):
        before_all = self._survivors[self._state_key(self.st, n)]
        after_all = self._survivors[self._state_key(state, n)]
        if len(after_all) < len(before_all):
            return False
        if not swap:
            return True
        if not after_all:
            return False
        # Exclude the screening decks from the independent confirmation test.
        before = before_all.difference(range(SCREEN))
        after = after_all.difference(range(SCREEN))
        if not after or len(after) < len(before):
            return False
        if before_all == after_all:
            return True
        if len(before_all) == len(after_all):
            return False
        any_loss_all = bool(before_all - after_all)
        lost = len(before - after)
        rescued = len(after - before)
        if not any_loss_all:
            return True
        # Whenever any baseline win was lost (including in screening decks),
        # require net rescues on the independent confirmation slice at p <= 0.10.
        if rescued <= lost:
            return False
        changed = lost + rescued
        return sum(math.comb(changed, i) for i in range(lost + 1)) / 2**changed <= .10

    def _confirm(self, first, second, items, expired):
        swap = first.sold is not None
        state = (second or first).state
        first_confirmed = None
        if second and swap:
            # The caller only executes one step then re-reads the shop.
            # Never depend on a second offer to make a sale independently worthwhile.
            first_confirmed = self._confirm(first, None, items, expired)
            if first_confirmed is None:
                return None
        for n in ((8, 36) if swap else (8, 16, 28)):
            if expired():
                return None
            base, survival, cover = self.evaluate_loadout(self.st, n)
            value, _, new_cover = self.evaluate_loadout(state, n)
            net = self._net_gain(first, items, value - base, second)
            a = self._samples(self.st, n)
            b = self._samples(state, n)
            se = math.sqrt(sum((x.loss - y.loss - (value - base)) ** 2
                               for x, y in zip(a, b)) / (n * (n - 1)))
            margin = 3.0 if swap else 0.0
            # Use paired SE for pruning, not as a nominal confidence interval.
            if n == 8:
                # With no baseline win, eight decks can miss rare rescues.
                if survival == 0 and new_cover > cover + .02:
                    continue
                if net + 1.5 * se <= margin:
                    return None
                if swap or net < margin + 1.2 * se:
                    continue
            # Extend borderline buys on either side of the acceptance
            # threshold. All swaps reaching confirmation still use 36 decks.
            if n == 16 and -.4 * se < net < .8 * se:
                continue
            if net <= margin + (.8 if swap else .4) * se or not self._safe(state, n, swap):
                return None
            if second:
                if swap:
                    if net <= first_confirmed:
                        return None
                else:
                    first_value = self.evaluate_loadout(first.state, n)[0]
                    if not self._safe(first.state, n, False):
                        return None
                    single = self._net_gain(first, items, first_value - base)
                    if net <= single:
                        return None
            return net
        return None

    def _knower_chance(self, cash, free, can_swap):
        """Estimate the chance of an affordable improvement on a new shelf."""
        held = {k['name'] for k in self.st['knowers']}
        if free > 0:
            options = [(0, held)]
        elif can_swap:
            options = [(credit, held - {k['name']}) for k in self.st['knowers']
                       if (credit := refund_for(k)) is not None]
        else:
            return 0.0

        # Shelf model: base price 4..7, sometimes +2 or +3. Check compatibility
        # after the same sale that supplies the refund. The useful fraction
        # among legal items is a prior, not a claim about observed drop rates.
        useful = .09 + .012 * min(free, 4) if free > 0 else .14
        hits = {}
        for credit, remaining in options:
            affordable = sum(w * min(1, max(0, cash + credit - 3 - extra) / 4)
                             for extra, w in ((0, .78), (2, .16), (3, .06)))
            for name in market.WEIGHTS:
                if name in held or name not in MODELED or not market.compatible(name, remaining):
                    continue
                if self.st['no_face'] and name in ('加冕', '上流阶层', '首秀', '安可'):
                    continue
                if self.role == 6 and (name in market.EFFECTS or advise.suit_bonus.get(name) in ('R', 'S')):
                    continue
                if name == '弃子之冠' and self.role != 1 and self.left > 1:
                    continue
                hits[name] = max(hits.get(name, 0), useful * affordable)

        # Two draws without replacement, plus a 60% chance of a third.
        # For k draws from i names, the newest name occurs with probability
        # k/i. Include illegal names with hit probability zero.
        miss = [1.0] * 4
        pool = [name for name in market.WEIGHTS if name not in held]
        for i, name in enumerate(pool, 1):
            fail = 1 - hits.get(name, 0)
            for k in range(min(i, 3), 0, -1):
                miss[k] += k / i * (miss[k - 1] * fail - miss[k])
        return 1 - .4 * miss[min(2, len(pool))] - .6 * miss[min(3, len(pool))]

    def _refresh_gain(self, price, count, allow_sale):
        if (not self.targets or type(count) is not int or count not in (0, 1)
                or type(price) is not int or not 4 <= price <= 4 + count or self.money - price < 3):
            return 0.0
        paths = self._samples(self.st, 12)
        survival = sum(p.survived for p in paths) / len(paths)
        next_s = sum(p.won for p in paths) / len(paths)
        one = sum(p.one for p in paths) / len(paths)
        excess = sum(p.extra for p in paths) / len(paths)
        if survival >= .99 and one >= .90 and excess < BUY + REROLL:
            return 0.0
        free = self.st['slots'] - len(self.st['knowers'])
        can_swap = not free and allow_sale and any(refund_for(k) for k in self.st['knowers'])
        knower = self._knower_chance(self.money - price, free, can_swap)
        # One matching upgrade among nine, with a possible second draw.
        lager = 1 - (1 - 1 / len(market.LAGER)) * (1 - .4 / len(market.LAGER))
        risk = (1 - next_s) + (next_s - survival) / (1 + self.left * 1.05)
        retry = 18 + self.round_no * (14.2 + 1.6 * PLAY)
        restart_loss = risk * retry
        if (self.role == 2 and self.total_rounds == 14 and self.round_no == 2 and self.max_plays == 3
                and count == 0 and len(self.targets) >= 2 and self.money - price >= 7
                and not self.st['knowers'] and not self.st['levels']
                and rollout_from_state is _NATIVE_ROLLOUT
                and self.targets[1] >= 3 * self.targets[0]):
            # Stop on R4 to isolate its first losses on the same paired decks.
            short = replace(self._scenario, targets=self.targets[:2])
            probe = short.simulate(self._state_key(self.st, 0), self._hand_size(self.st),
                                   0, len(paths), rollout_from_state)
            fail4 = sum(p.won and not p.survived for p in probe) / len(probe)
            miss = ((1 - knower) * (1 - lager)) ** 3
            step_cost = 14.2 + 1.6 * PLAY
            cliff = (1 - next_s) * (18 + 3 * step_cost) + fail4 * miss * (18 + 4 * step_cost)
            restart_loss = max(restart_loss, cliff)
        upside = restart_loss + .45 * excess + .35 * (1 - one) * PLAY
        purchase = BUY + (SELL if can_swap else 0)
        gain = knower * max(0, upside - purchase)
        gain += (1 - knower) * lager * max(0, .4 * upside - BUY)
        return gain * (1 - .25 * count) - REROLL - self._economic_penalty(price, False)

    def should_refresh(self, price: int, count: int, *, allow_sale: bool = True) -> bool:
        return self._refresh_gain(price, count, allow_sale) > 0

    def choose(
        self,
        items: list[dict],
        *,
        allow_sale: bool = True,
        allow_refresh: bool = False,
        refreshes: int = 0,
        refresh_price=_UNSET,
        deadline_ms: float | None = None,
    ) -> ShopPlan:
        """Return one verified action. Default work limits depend only on state."""
        if not self.targets:
            return ShopPlan('leave', reason='no_future_round')
        start = time.perf_counter() if deadline_ms is not None else 0.0

        def expired():
            return deadline_ms is not None and (time.perf_counter() - start) * 1000 >= deadline_ms

        timeout = ShopPlan('leave', reason='deadline_hit')
        if expired():
            return timeout
        cands = list(self.candidates(items, allow_sale=allow_sale))
        best = ShopPlan('leave', reason='no_positive_offer')
        if cands:
            n = SCREEN
            base, survival, _ = self.evaluate_loadout(self.st, n)
            if expired():
                return timeout
            # Proof-safe early exit: when no offer provides direct income and every
            # sampled path wins in 1 play with 0 discards and extra < 2.35s, even
            # value_delta + capped future < 4.70s < BUY (5.1s), so net_gain < 0.
            if (not any(self._income_bonus(items[c.slot]['name']) > 0 for c in cands)
                    and all(p.survived and p.one and p.extra < 2.35 for p in self._samples(self.st, n))
                    and all(p.survived and p.one and p.extra < 2.35 for p in self._samples(self.st, 8))):
                return timeout if expired() else ShopPlan('leave', reason='one_shot')
            ranked = []
            for cand in cands:
                if expired():
                    return timeout
                value = self.evaluate_loadout(cand.state, n)[0]
                ranked.append((self._net_gain(cand, items, value - base), cand))
            ranked.sort(key=lambda r: -r[0])
            finalists = [(net, c, None) for net, c in ranked[:2] if net > -2 or survival == 0]
            pairs = []
            for first, second in self._pairs(ranked, items):
                if expired():
                    return timeout
                value = self.evaluate_loadout(second.state, n)[0]
                gain = self._net_gain(first, items, value - base, second)
                if gain > max(0, ranked[0][0]):
                    pairs.append((gain, first, second))
            if pairs:
                finalists.append(max(pairs, key=lambda x: x[0]))
            if expired():
                return timeout
            primary = len(finalists)
            if (self.role == 2 and self.max_plays == 3 and self.total_rounds == 14
                    and 1 <= self.round_no <= 3
                    and not self.st['knowers'] and not self.st['levels']):
                tested = {a.slot for _, a, b in finalists if b is None}
                finalists.extend((v, a, None) for v, a in ranked if a.slot not in tested)
            for i, (_, first, second) in enumerate(finalists):
                if i == primary and best.kind != 'leave':
                    break
                if expired():
                    return timeout
                gain = self._confirm(first, second, items, expired)
                if gain is not None and gain > best.gain:
                    reason = f'{first.kind}:{items[first.slot]["name"]}'
                    if second:
                        reason += '+' + items[second.slot]['name']
                    best = ShopPlan(first.kind, first.slot, first.sold, first.credit or None,
                                    round(gain, 4), reason)
        if expired():
            return timeout
        if best.kind == 'leave' and allow_refresh and type(refreshes) is int:
            price = 4 + refreshes if refresh_price is _UNSET else refresh_price
            gain = self._refresh_gain(price, refreshes, allow_sale)
            if expired():
                return timeout
            if gain > 0:
                return ShopPlan('reroll', gain=round(gain, 4), reason='refresh_positive')
        return best
