"""Core state encoding, zero-diff fast scorer, 4D growth model, and role rules for 精算最优."""
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from hashlib import blake2b
from itertools import combinations
from operator import itemgetter

from . import advise

RANKS = advise.RANKS  # "23456789TJQKA"
SUITS = "MRSF"
RANK_INDEX = {r: i for i, r in enumerate(RANKS)}
SUIT_INDEX = {s: i for i, s in enumerate(SUITS)}

HAND_NAMES = (
    '散证', '成对', '双发', '三方', '连环', '同族', '三二互证', '四家族', '族中秘闻',
)
HT_HIGH = 0
HT_PAIR = 1
HT_TWO_PAIR = 2
HT_THREE = 3
HT_STRAIGHT = 4
HT_FLUSH = 5
HT_FULL_HOUSE = 6
HT_FOUR = 7
HT_STRAIGHT_FLUSH = 8

PAIR_TYPES = frozenset((HT_PAIR, HT_TWO_PAIR, HT_THREE, HT_FULL_HOUSE, HT_FOUR))
TWO_PAIR_TYPES = frozenset((HT_TWO_PAIR, HT_FULL_HOUSE))
THREE_TYPES = frozenset((HT_THREE, HT_FULL_HOUSE, HT_FOUR))
FLUSH_TYPES = frozenset((HT_FLUSH, HT_STRAIGHT_FLUSH))
STRAIGHT_TYPES = frozenset((HT_STRAIGHT, HT_STRAIGHT_FLUSH))

# Card encoding: 0..51 = rank_idx * 4 + suit_idx
CARD_STR = tuple(r + s for r in RANKS for s in SUITS)
STR_TO_CARD = {c: i for i, c in enumerate(CARD_STR)}
CARD_RANK = tuple(i // 4 for i in range(52))
CARD_SUIT = tuple(i % 4 for i in range(52))
CARD_ALLIANCE_SUIT = tuple(0 if (i % 4) in (0, 1) else 1 for i in range(52))
CARD_VAL = tuple(11 if (i // 4) == 12 else min(10, (i // 4) + 2) for i in range(52))
CARD_FACE = tuple((i // 4) in (9, 10, 11) for i in range(52))   # J, Q, K
CARD_KQ = tuple((i // 4) in (10, 11) for i in range(52))        # Q, K
CARD_EVEN = tuple((i // 4) in (0, 2, 4, 6, 8) for i in range(52))  # 2,4,6,8,T
CARD_ODD = tuple((i // 4) in (1, 3, 5, 7, 12) for i in range(52))  # 3,5,7,9,A
# Canonical hand sort key: rank descending (-rank), suit ascending (M,R,S,F)
CARD_ORDER_KEY = tuple((12 - i // 4) * 4 + i % 4 for i in range(52))


def _build_straight_masks(step):
    out = []
    for comb in combinations(range(13), 5):
        ok_high = all(1 <= b - a <= step for a, b in zip(comb, comb[1:]))
        ok_low = False
        if comb[-1] == 12:
            low = (-1,) + comb[:-1]
            ok_low = all(1 <= b - a <= step for a, b in zip(low, low[1:]))
        if ok_high or ok_low:
            m = 0
            for r in comb:
                m |= 1 << r
            out.append(m)
    return tuple(out)


STRAIGHT_MASKS_LIST = _build_straight_masks(1)        # exactly 10 masks
JUMP_STRAIGHT_MASKS_LIST = _build_straight_masks(2)   # exactly 128 masks
STRAIGHT_MASKS = frozenset(STRAIGHT_MASKS_LIST)
JUMP_STRAIGHT_MASKS = frozenset(JUMP_STRAIGHT_MASKS_LIST)

# 4 growth knowers in canonical order matching vine_plan.receipt()
GROW_NAMES = ('双射之冠', '饱和集', '孤行之冠', '稳定结构')
GROW_STEP = (8, 4, 4, 10)  # per unit of (pair_play, five_used, unused_cards, unused_eq_2)

SUIT_BONUS_MAP = {'金月之冠': 0, '血蔷之冠': 1, '霜雪之冠': 2, '长风之冠': 3}

# Knower post-card opcodes for fast zero-diff evaluation
OP_QIONGTU = 1
OP_JIENJIAN = 2
OP_TONGMOU = 3
OP_GONGXIN = 4
OP_GUXING = 5
OP_WENDING = 6
OP_SHUANGZI = 7
OP_SHUANGSHE = 8
OP_LUANSHENG = 9
OP_MOQI = 10
OP_JINGZHONG = 11
OP_ZHONGZHE = 12
OP_ERJIN = 13
OP_TONGLE = 14
OP_XUEQIN = 15
OP_QINYUAI = 16
OP_SHUNYUCONG = 17
OP_LIUTANG = 18
OP_CHENGJI = 19
OP_ZUIHOUYIZHAN = 20
OP_BAOHEJI = 21
OP_QIZI = 22
OP_HUCHIJI = 23

NAME_TO_OP = {
    '穷途之冠': OP_QIONGTU,
    '节俭': OP_JIENJIAN,
    '同谋': OP_TONGMOU,
    '公信之冠': OP_GONGXIN,
    '孤行之冠': OP_GUXING,
    '稳定结构': OP_WENDING,
    '双子之冠': OP_SHUANGZI,
    '双射之冠': OP_SHUANGSHE,
    '孪生之冠': OP_LUANSHENG,
    '默契之冠': OP_MOQI,
    '镜中之冠': OP_JINGZHONG,
    '众者之冠': OP_ZHONGZHE,
    '二进之冠': OP_ERJIN,
    '同乐之冠': OP_TONGLE,
    '血亲之冠': OP_XUEQIN,
    '亲与爱': OP_QINYUAI,
    '顺与从': OP_SHUNYUCONG,
    '流淌之冠': OP_LIUTANG,
    '承继之冠': OP_CHENGJI,
    '最后一战': OP_ZUIHOUYIZHAN,
    '饱和集': OP_BAOHEJI,
    '弃子之冠': OP_QIZI,
    '互斥集': OP_HUCHIJI,
}


@dataclass(frozen=True, slots=True)
class EconomyRules:
    remaining_play_income: int = 1
    remaining_discard_income: int = 0
    interest_enabled: bool = True
    interest_cap: int = 5


def economy_for_role(role) -> EconomyRules:
    if role == 4:  # 边沁: no interest, earns clues from remaining plays and discards
        return EconomyRules(1, 1, False, 0)
    return EconomyRules(1, 0, True, 5)


def encode_cards(cards) -> tuple[int, ...]:
    return tuple(STR_TO_CARD[c] for c in cards)


def decode_cards(codes) -> list[str]:
    return [CARD_STR[c] for c in codes]


def sort_codes(codes) -> tuple[int, ...]:
    return tuple(sorted(codes, key=CARD_ORDER_KEY.__getitem__))


def stable_seed(*parts) -> int:
    h = blake2b(digest_size=8)
    for part in parts:
        h.update(repr(part).encode('utf-8'))
        h.update(b'\x1f')
    return int.from_bytes(h.digest(), 'big')


def parse_round(cur_round) -> tuple[int | None, int | None, int]:
    """Return (round_no, total_rounds, rounds_left). left=0 when unknown or final."""
    if not isinstance(cur_round, str) or '/' not in cur_round:
        return None, None, 0
    parts = cur_round.strip().split('/')
    if len(parts) != 2 or not (
        parts[0].isascii() and parts[0].isdigit()
        and parts[1].isascii() and parts[1].isdigit()
    ):
        return None, None, 0
    r, total = int(parts[0]), int(parts[1])
    if 1 <= r <= total:
        return r, total, total - r
    return None, None, 0


@dataclass(frozen=True, slots=True)
class PoolInfo:
    cards: tuple[int, ...]     # multiset as sorted tuple of entity card codes
    available: int             # max cards actually drawable from pile
    consistent: bool


def build_pool(visible_codes: tuple[int, ...], st: dict, masked_count: int = 0) -> PoolInfo:
    """Build multiset of unknown entity cards and actual drawable pile count."""
    suits = st.get('suits') or 'MRSF'
    copies = int(st.get('copies', 1))
    no_face = bool(st.get('no_face', False))
    seen_str = st.get('seen') or ()
    known = Counter(visible_codes)
    for s in seen_str:
        code = STR_TO_CARD.get(s)
        if code is not None:
            known[code] += 1

    deck_cnt = Counter()
    for r_idx, r in enumerate(RANKS):
        if no_face and r in 'JQK':
            continue
        for s in suits:
            code = r_idx * 4 + SUIT_INDEX[s]
            deck_cnt[code] = copies

    consistent = all(known[c] <= deck_cnt[c] for c in known)
    pool_list = []
    for code, cap in deck_cnt.items():
        rem = cap - known.get(code, 0)
        if rem > 0:
            pool_list.extend((code,) * rem)
    pool_tuple = tuple(sorted(pool_list, key=CARD_ORDER_KEY.__getitem__))

    # With masked_count hidden cards still in hand, drawable pile cannot exceed len(pool) - masked_count
    max_from_pool = max(0, len(pool_tuple) - masked_count)
    pile_obs = st.get('pile')
    if pile_obs is None:
        available = max_from_pool
    else:
        available = min(max(0, int(pile_obs)), max_from_pool)
    consistent &= len(pool_tuple) >= masked_count and (pile_obs is None or available == pile_obs)
    return PoolInfo(pool_tuple, available, consistent)


@lru_cache(maxsize=128)
def card_tables(profile):
    """Immutable per-card operations and multiplier priority, independent of slot growth."""
    per_card_effects, odd_top, even_top, encore, all_face, joy_set = profile
    card_ops = []
    for code in range(52):
        v = CARD_VAL[code]
        face = all_face or CARD_FACE[code]
        even = CARD_EVEN[code]
        odd = CARD_ODD[code]
        kq = CARD_KQ[code]
        suit = CARD_SUIT[code]
        in_joy = code in joy_set
        triggers = 1 + int(odd_top and odd) + int(even_top and even) + int(encore and face)
        # Single-trigger exact affine: blue += db1, red = red * m1 + ar1
        db1 = v
        m1 = 1.0
        ar1 = 0.0
        has_mul = False
        for eff in per_card_effects:
            if eff == '储君之冠':
                db1 += 3
                ar1 += 2.0
            elif eff == '偶合之冠' and even:
                ar1 += 4.0
            elif eff == '奇巧之冠' and odd:
                db1 += 31
            elif eff == '首秀' and face:
                ar1 += 6.0
            elif eff == '上流阶层' and face:
                db1 += 30
            elif eff == '加冕' and kq:
                m1 *= 2.0
                ar1 *= 2.0
                has_mul = True
            elif eff in SUIT_BONUS_MAP and SUIT_BONUS_MAP[eff] == suit:
                ar1 += 3.0
        if in_joy:
            m1 *= 1.5
            ar1 *= 1.5
            has_mul = True
        # Compose triggers times
        if not has_mul:
            card_ops.append((db1 * triggers, 1.0, ar1 * triggers, False))
        else:
            db = db1 * triggers
            m = 1.0
            ar = 0.0
            for _ in range(triggers):
                m = m * m1
                ar = ar * m1 + ar1
            card_ops.append((db, m, ar, True))
    return tuple(card_ops), tuple((m, ar, db) for db, m, ar, _ in card_ops)


@lru_cache(maxsize=32768)
def _classify(codes, radiate, alliance, jump):
    """Cache only immutable hand geometry. Scores and growth stay local."""
    n = len(codes)
    if not 1 <= n <= 5:
        raise ValueError('Expected 1–5 cards')
    if n == 1:
        return HT_HIGH, codes, 1, 0
    if n == 2:
        a, b = codes
        if CARD_RANK[a] == CARD_RANK[b]:
            return HT_PAIR, codes, 1, 0
        used = codes if radiate else (a if CARD_RANK[a] > CARD_RANK[b] else b,)
        return HT_HIGH, used, 2, 0

    ranks = tuple(map(CARD_RANK.__getitem__, codes))
    distinct = len(set(ranks))
    if n == 5 and distinct == 1:
        return -1, (), 1, 1
    is_flush = is_straight = False
    if n == 5:
        suits = CARD_ALLIANCE_SUIT if alliance else CARD_SUIT
        is_flush = suits[codes[0]] == suits[codes[1]] == suits[codes[2]] == suits[codes[3]] == suits[codes[4]]
        if distinct == 5:
            rmask = (1 << ranks[0]) | (1 << ranks[1]) | (1 << ranks[2]) | (1 << ranks[3]) | (1 << ranks[4])
            is_straight = rmask in (JUMP_STRAIGHT_MASKS if jump else STRAIGHT_MASKS)
    if distinct == n:
        max_c = 1
    elif distinct == n - 1:
        max_c = 2
    else:
        max_c = max(map(ranks.count, ranks))

    if is_straight and is_flush:
        ht = HT_STRAIGHT_FLUSH
    elif max_c == 4:
        ht = HT_FOUR
    elif max_c == 3 and n == 5 and distinct == 2:
        ht = HT_FULL_HOUSE
    elif is_flush:
        ht = HT_FLUSH
    elif is_straight:
        ht = HT_STRAIGHT
    elif max_c == 3:
        ht = HT_THREE
    elif max_c == 2 and distinct == n - 2:
        ht = HT_TWO_PAIR
    elif max_c == 2:
        ht = HT_PAIR
    else:
        ht = HT_HIGH

    if radiate:
        used = codes
    elif ht == HT_HIGH:
        # First occurrence of max rank (matches python max(cards, key=rank))
        best_c = codes[0]
        best_r = ranks[0]
        for i in range(1, n):
            if ranks[i] > best_r:
                best_r = ranks[i]
                best_c = codes[i]
        used = (best_c,)
    elif ht in (HT_FOUR, HT_THREE, HT_TWO_PAIR, HT_PAIR):
        used = codes if max_c == n or (ht == HT_TWO_PAIR and n == 4) else tuple(
            c for c, r in zip(codes, ranks) if ranks.count(r) > 1
        )
    else:
        used = codes
    return ht, used, distinct, 0

class CompiledScorer:
    """Exact zero-diff fast evaluator matching advise.evaluate(..., enhanced=True)."""

    __slots__ = (
        'alliance', 'radiate', 'jump', 'has_last_stand', 'has_thrift',
        'has_qiongtu', 'has_kuxiu', 'owned_names', 'active_grows', 'grow_slot_idx',
        'base_blue', 'base_red', 'card_ops', 'post_ops', 'knower_count',
        'total_levels', 'has_unused_knower', 'has_erjin', 'has_pair_knower', '_growth_weights',
        'has_five_knower', 'has_flush_knower', 'has_straight_knower',
        'has_face_knower', 'has_kq_knower', 'has_odd_knower', 'has_even_knower',
        'suit_bonus_suits', '_score_cache', '_base_cache', 'proposal_key', 'proposal_cache', 'suits', 'joy', 'flush_value',
    )

    def __init__(self, st: dict, joy=()):
        knowers = st.get('knowers') or ()
        ks = [k.get('id', '') for k in knowers]
        names = [k.get('name', '') for k in knowers]
        self.owned_names = frozenset(names)
        self.knower_count = len(knowers)
        self.alliance = 'alliance' in ks
        self.suits = CARD_ALLIANCE_SUIT if self.alliance else CARD_SUIT
        self.radiate = 'radiate' in ks
        self.jump = '跳跃' in self.owned_names
        self.has_last_stand = '最后一战' in self.owned_names
        self.has_thrift = '节俭' in self.owned_names
        self.has_qiongtu = '穷途之冠' in self.owned_names
        self.has_kuxiu = '苦修' in self.owned_names

        # Active 4D growth dimensions
        self.active_grows = tuple(i for i, n in enumerate(GROW_NAMES) if n in self.owned_names)
        self._growth_weights = None if self.active_grows else ()
        self.grow_slot_idx = {GROW_NAMES[d]: pos for pos, d in enumerate(self.active_grows)}

        # Hand type flags for candidate/proposal pruning
        self.has_unused_knower = bool(self.owned_names & {'孤行之冠', '稳定结构', '弃子之冠'})
        self.has_erjin = '二进之冠' in self.owned_names
        self.has_pair_knower = bool(self.owned_names & {'双射之冠', '双子之冠', '孪生之冠', '默契之冠', '镜中之冠', '众者之冠'})
        self.has_five_knower = bool(self.owned_names & {'饱和集', '互斥集'})
        self.has_flush_knower = bool(self.owned_names & {'同盟', '同乐之冠', '血亲之冠', '亲与爱'})
        self.has_straight_knower = bool(self.owned_names & {'跳跃', '顺与从', '流淌之冠', '承继之冠'})
        self.has_face_knower = bool(self.owned_names & {'上流阶层', '首秀', '安可', '群像'})
        self.has_kq_knower = '加冕' in self.owned_names
        self.has_odd_knower = bool(self.owned_names & {'奇数至上', '奇巧之冠'})
        self.has_even_knower = bool(self.owned_names & {'偶数至上', '偶合之冠'})
        self.suit_bonus_suits = frozenset(SUIT_BONUS_MAP[n] for n in self.owned_names if n in SUIT_BONUS_MAP)

        # Base levels by hand type 0..8
        levels = st.get('levels') or {}
        bb = []
        br = []
        for hname in HAND_NAMES:
            b, r = levels.get(hname, advise.BASE[hname])
            bb.append(b)
            br.append(r)
        self.base_blue = tuple(bb)
        self.base_red = tuple(br)

        # Total levels for 公信之冠 (exact match with advise.py:81-83)
        self.total_levels = 9 + sum(
            (v[0] - advise.BASE[h][0]) // advise.LAGER_STEP[h]
            for h, v in levels.items()
            if h in advise.LAGER_STEP and isinstance(v, (list, tuple)) and v
        )

        # Precompile exact per-card affine transform (d_blue, m_red, a_red) for each card 0..51
        self.joy = frozenset(joy)
        joy_set = frozenset(STR_TO_CARD[c] for c in self.joy if c in STR_TO_CARD)
        all_face = '群像' in self.owned_names
        odd_top = '奇数至上' in self.owned_names
        even_top = '偶数至上' in self.owned_names
        encore = '安可' in self.owned_names

        # Store per-card effect sequence ONLY for effects that actually exist in `names`
        per_card_effects = []
        for eff in names:
            if eff in ('储君之冠', '偶合之冠', '奇巧之冠', '首秀', '上流阶层', '加冕') or eff in SUIT_BONUS_MAP:
                per_card_effects.append(eff)

        profile = (tuple(per_card_effects), odd_top, even_top, encore, all_face, joy_set)
        self.card_ops = card_tables(profile)[0]
        self.proposal_key = (
            self.alliance, self.jump, self.radiate, '稳定结构' in names,
            '孤行之冠' in names or '弃子之冠' in names,
            profile if (self.radiate or self.has_odd_knower or self.has_even_knower or
                        self.has_kq_knower or self.has_face_knower or self.suit_bonus_suits or
                        self.joy or '储君之冠' in names) else None,
        )

        # Precompile post-card knower ops in exact slot order
        # Tuple: (opcode, k_blue, k_red, k_mult, k_joy, grow_pos_or_neg1)
        post_ops = []
        for k in knowers:
            n = k.get('name', '')
            op = NAME_TO_OP.get(n, 0)
            kb = k.get('blue', 0)
            kr = k.get('red', 0)
            km = k.get('mult', 1)
            kj = k.get('joy', 1)
            gpos = self.grow_slot_idx.get(n, -1)
            gdim = GROW_NAMES.index(n) if gpos >= 0 else -1
            post_ops.append((op, kb, kr, km, kj, gpos, gdim))
        self.post_ops = tuple(post_ops)
        self.proposal_cache = None
        self._score_cache = {}
        self._base_cache = {} if (self.active_grows or self.has_last_stand or self.has_thrift
                                  or self.has_qiongtu) else None
        # Representative non-straight flush for rollout draw valuation only.
        self.flush_value = ()
        if self.has_flush_knower:
            flush = (48, 32, 20, 12, 4)
            if not self.has_thrift and not self.has_qiongtu:
                self.flush_value = (self.eval_codes(flush, False, 0)[0],) * 5
            else:
                self.flush_value = tuple(self.eval_codes(flush, False, d)[0] for d in range(5))

    def effective_disc(self, disc: int) -> int:
        if self.has_thrift:
            return disc
        if self.has_qiongtu:
            return 2 if disc >= 2 else 0
        return 0

    def classify_and_used(self, codes: tuple[int, ...]) -> tuple[int, tuple[int, ...], int, int]:
        """Return (hand_type, used_codes, distinct_ranks, five_alike_flag).

        `codes` MUST be in play order (same left-to-right order passed to advise.evaluate).
        """
        return _classify(codes, self.radiate, self.alliance, self.jump)

    def eval_codes(
        self,
        codes: tuple[int, ...],
        last_play: bool,
        disc: int,
        grown: tuple[int, ...] = (),
    ) -> tuple[int, int, tuple[int, ...], tuple[int, ...]]:
        """Return (score, hand_type, used_codes, gain_tuple). Exact match to advise.evaluate(enhanced=True)."""
        if self._base_cache is None:
            key = codes
        else:
            key = (codes, self.has_last_stand and last_play, self.effective_disc(disc), grown)
        cached = self._score_cache.get(key)
        if cached is not None:
            return cached

        # Card effects and gain depend on ordered physical codes alone. A
        # different growth vector / discard count only changes post-card ops.
        base = self._base_cache.get(codes) if self._base_cache is not None else None
        if base is None:
            ht, used, distinct, five = _classify(codes, self.radiate, self.alliance, self.jump)
            if five:
                return -1, -1, (), ()
            blue = self.base_blue[ht]
            red = float(self.base_red[ht])
            for c in used:
                db, m, ar, has_mul = self.card_ops[c]
                blue += db
                red = red * m + ar if has_mul else red + ar
            if self.active_grows:
                unused = len(codes) - len(used)
                gains = (int(ht in PAIR_TYPES), int(len(used) == 5), unused, int(unused == 2))
                gain = ((gains[self.active_grows[0]],) if len(self.active_grows) == 1
                        else tuple(gains[d] for d in self.active_grows))
            else:
                gain = ()
            if self._base_cache is not None and len(self._base_cache) < 16384:
                self._base_cache[codes] = ht, used, distinct, blue, red, gain
        else:
            ht, used, distinct, blue, red, gain = base
        pts = self._finish_score(blue, red, ht, len(codes), len(used), distinct, last_play, disc, grown)
        res = (pts, ht, used, gain)
        if len(self._score_cache) < 65536:
            self._score_cache[key] = res
        return res

    def _finish_score(self, blue, red, ht, n_cards, n_used, distinct, last_play, disc, grown):
        """Apply post-card effects in slot order, also used by the optimistic shop bound."""
        unused = n_cards - n_used
        is_pair = ht in PAIR_TYPES
        is_two_pair = ht in TWO_PAIR_TYPES
        is_three = ht in THREE_TYPES
        is_flush = ht in FLUSH_TYPES
        is_straight = ht in STRAIGHT_TYPES

        for op, kb, kr, km, kj, gpos, gdim in self.post_ops:
            if op:
                if op == OP_QIONGTU:
                    if disc >= 2:
                        red += 15
                elif op == OP_JIENJIAN:
                    blue += 25 * disc
                elif op == OP_TONGMOU:
                    red += 3 * self.knower_count
                elif op == OP_GONGXIN:
                    red += 2 * self.total_levels
                elif op == OP_GUXING:
                    red += 5 + 4 * unused
                elif op == OP_WENDING:
                    if unused == 2:
                        red += 10
                elif op == OP_SHUANGZI:
                    if is_pair:
                        red += 8
                elif op == OP_SHUANGSHE:
                    if is_pair:
                        red += 8
                elif op == OP_LUANSHENG:
                    if is_pair or (is_flush and distinct < n_used):
                        blue += 50
                elif op == OP_MOQI:
                    if is_two_pair:
                        blue += 60
                elif op == OP_JINGZHONG:
                    if is_two_pair:
                        red += 10
                elif op == OP_ZHONGZHE:
                    if is_three:
                        red += 12
                elif op == OP_ERJIN:
                    if n_used == 2:
                        red += 15
                elif op == OP_TONGLE:
                    if is_flush:
                        red += 10
                elif op == OP_XUEQIN:
                    if is_flush:
                        blue += 60
                elif op == OP_QINYUAI:
                    if is_flush:
                        red *= 2
                elif op == OP_SHUNYUCONG:
                    if is_straight:
                        red *= 3
                elif op == OP_LIUTANG:
                    if is_straight:
                        red += 12
                elif op == OP_CHENGJI:
                    if is_straight:
                        blue += 60
                elif op == OP_ZUIHOUYIZHAN:
                    if last_play:
                        red *= 3
                elif op == OP_BAOHEJI:
                    if n_used == 5:
                        red += 4
                elif op == OP_QIZI:
                    blue += 20 * unused
                elif op == OP_HUCHIJI:
                    if n_used >= 2 and distinct == n_cards:
                        blue += 60
            blue += kb
            # receipt updates the slot before scoring. Preserve float addition order.
            red += kr + GROW_STEP[gdim] * grown[gpos] if gpos >= 0 and grown else kr
            if km != 1:
                red *= km
            if kj != 1:
                red *= kj

        return int(blue * red)

    def round_upper_bound(self, deck, hand_size, plays, disc):
        """Optimistic ceiling under nonnegative game effects. Reuse the best cards
        every play, allow incompatible growth triggers simultaneously and bound
        blue and red separately. No claim of reachability follows from this bound.
        """
        limit = min(hand_size, len(deck), 5)
        if not limit or not plays:
            return 0
        effects = [self.card_ops[c] for c in deck]
        blues = sorted((op[0] for op in effects), reverse=True)
        factor = max(op[1] for op in effects)
        add = max(op[2] for op in effects)
        # Minimum scoring size in HAND_NAMES order. Kickers can increase the
        # played size without changing the hand type, and radiation scores them.
        max_growth = (1, 1, limit - 1, 1)
        total = 0
        for step in range(plays):
            grown = tuple(step * max_growth[d] for d in self.active_grows)
            best = 0
            for ht, core in enumerate((1, 2, 4, 3, 5, 5, 5, 4, 5)):
                for size in range(core, limit + 1):
                    used = size if self.radiate else core
                    blue = self.base_blue[ht] + sum(blues[:used])
                    red = float(self.base_red[ht])
                    for _ in range(used):
                        red = red * factor + add
                    # Distinct ranks activate 互斥集. A duplicate inside a flush
                    # can activate 孪生之冠 instead, so try both possibilities.
                    for distinct in (size, 1):
                        score = self._finish_score(blue, red, ht, size, used, distinct,
                                                   step == plays - 1, disc, grown)
                        best = max(best, score)
            total += best
        return total

    def eval_dict(self, codes: tuple[int, ...], last_play: bool, disc: int, grown: tuple[int, ...] = ()) -> dict:
        """Score preview for a legal play. Reject the five-alike sentinel before indexing."""
        pts, ht, used, _ = self.eval_codes(codes, last_play, disc, grown)
        if ht < 0:
            raise ValueError('五张相同点数未验证')
        return dict(
            牌型=HAND_NAMES[ht],
            计分牌=[CARD_STR[c] for c in used],
            分数=pts,
        )

    def raw_red_gain(self, gain: tuple[int, ...]) -> int:
        if not gain:
            return 0
        total = 0
        for g_val, d in zip(gain, self.active_grows):
            total += g_val * GROW_STEP[d]
        return total

    def slot_growth_weights(self) -> tuple[float, ...]:
        """Multiplier downstream of each active growth knower slot (accounts for 亲与爱/顺与从/最后一战/mult/joy)."""
        if self._growth_weights is not None:
            return self._growth_weights
        weights = []
        for d in self.active_grows:
            total_w = 0.0
            for idx, (op, kb, kr, km, kj, gpos, gdim) in enumerate(self.post_ops):
                if gdim != d:
                    continue
                # Product of multipliers at and after this slot
                mult = km * kj
                for op2, _, _, km2, kj2, _, _ in self.post_ops[idx + 1:]:
                    mult *= km2 * kj2
                    if op2 == OP_QINYUAI:
                        mult *= 1.35  # partial flush frequency weight
                    elif op2 == OP_SHUNYUCONG:
                        mult *= 1.25  # partial straight frequency weight
                    elif op2 == OP_ZUIHOUYIZHAN:
                        mult *= 1.25  # last play weight
                total_w += mult
            weights.append(total_w * GROW_STEP[d])
        self._growth_weights = tuple(weights)
        return self._growth_weights

    def weighted_growth(self, gain: tuple[int, ...], weights: tuple[float, ...]) -> float:
        if not gain:
            return 0.0
        total = 0.0
        for g_val, w in zip(gain, weights):
            total += g_val * w
        return total


def add_growth(a: tuple[int, ...], b: tuple[int, ...]) -> tuple[int, ...]:
    if not a:
        return b
    if not b:
        return a
    if len(a) == len(b) == 1:
        return (a[0] + b[0],)
    return tuple(x + y for x, y in zip(a, b))


def mask_to_indices1(mask: int) -> list[int]:
    out = []
    i = 1
    m = mask
    while m:
        if m & 1:
            out.append(i)
        m >>= 1
        i += 1
    return out


def indices1_to_mask(indices) -> int:
    m = 0
    for i in indices:
        m |= 1 << (i - 1)
    return m


def mask_to_codes(hand_codes: tuple[int, ...], mask: int) -> tuple[int, ...]:
    out = []
    m = mask
    i = 0
    while m:
        if m & 1:
            out.append(hand_codes[i])
        m >>= 1
        i += 1
    return tuple(out)


def remove_by_mask(hand_codes: tuple[int, ...], mask: int) -> list[int]:
    return [c for i, c in enumerate(hand_codes) if not ((mask >> i) & 1)]


@dataclass(frozen=True, slots=True)
class RootMove:
    mask: int
    size: int
    codes: tuple[int, ...]
    score: int
    hand_type: int
    used: tuple[int, ...]
    used_mask: int
    unused: int
    gain: tuple[int, ...]


@lru_cache(maxsize=64)
def _selection_table(n, k):
    """Immutable position masks and selectors, independent of the physical deck."""
    return tuple((sum(1 << i for i in ix), ix, itemgetter(*ix)) for ix in combinations(range(n), k))


def solve_root_moves(hand_codes: tuple[int, ...], scorer: CompiledScorer, last_play: bool, disc: int,
                     *, stop_at_win: int | None = None) -> list[RootMove]:
    """Enumerate all plays, optionally stopping after the first winning size."""
    n = len(hand_codes)
    moves = []
    for k in range(1, min(5, n) + 1):
        won = False
        for mask, comb, select in _selection_table(n, k):
            codes = select(hand_codes) if k > 1 else (hand_codes[comb[0]],)
            pts, ht, used, gain = scorer.eval_codes(codes, last_play, disc)
            if pts < 0:
                continue  # five_alike
            if stop_at_win is not None and pts >= stop_at_win:
                won = True
            # Compute exact entity used_mask
            if len(used) == k:
                um = mask
            else:
                um = 0
                # used is an ordered subsequence, even when a code occurs twice.
                j = 0
                for i, c in zip(comb, codes):
                    if c == used[j]:
                        um |= 1 << i
                        j += 1
                        if j == len(used):
                            break
            moves.append(RootMove(mask, k, codes, pts, ht, used, um, k - len(used), gain))
        if won:
            break
    moves.sort(key=lambda m: (-m.score, m.size, m.mask))
    return moves


def exact_return_dict(hand_str: list[str], mask: int, st: dict, disc: int) -> dict:
    """Compute canonical advise.evaluate() dict once for the chosen root action."""
    idx1 = mask_to_indices1(mask)
    play_str = [hand_str[i - 1] for i in idx1]
    res = advise.evaluate(play_str, dict(st, enhanced=True, last_play=st['plays'] == 1),
                          joy=st.get('joy', ()), discards=disc)
    return dict(位置=idx1, 出牌=play_str, **res)
