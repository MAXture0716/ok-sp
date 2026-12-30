"""Structured root candidate generator and kicker-aware fast proposals for 精算最优."""
from collections import Counter
from functools import lru_cache
from itertools import combinations
from math import comb

from .precision_core import (
    CARD_ALLIANCE_SUIT,
    CARD_EVEN,
    CARD_FACE,
    CARD_KQ,
    CARD_ODD,
    CARD_ORDER_KEY,
    CARD_RANK,
    CARD_SUIT,
    CARD_VAL,
    CompiledScorer,
    card_tables,
    JUMP_STRAIGHT_MASKS_LIST,
    RootMove,
    STRAIGHT_MASKS_LIST,
)


def _suit_key(code: int, alliance: bool) -> int:
    return CARD_ALLIANCE_SUIT[code] if alliance else CARD_SUIT[code]


def _pick_kicker_codes(hand, core, k_needed):
    """Avoid forming an unintended pair with kickers (including duplicate copies)."""
    ranks = {CARD_RANK[c] for c in core}
    extras = []
    for c in reversed(hand):
        rank = CARD_RANK[c]
        if rank not in ranks:
            ranks.add(rank)
            extras.append(c)
            if len(extras) == k_needed:
                return tuple(sorted(core + tuple(extras), key=CARD_ORDER_KEY.__getitem__))
    return ()


@lru_cache(maxsize=16384)
def _runs(mask, jump):
    """Only rank geometry is shared across scorers. Never cache score or card identity here."""
    complete = []
    near = 0
    for run in reversed(JUMP_STRAIGHT_MASKS_LIST if jump else STRAIGHT_MASKS_LIST):
        common = mask & run
        if common == run:
            complete.append(run)
        elif not near and common.bit_count() == 4:
            near = common
    return tuple(complete), near


def _run_cards(cards, mask):
    out = []
    for c in cards:
        bit = 1 << CARD_RANK[c]
        if mask & bit:
            out.append(c)
            mask ^= bit
    return tuple(out)


def fast_proposals(hand: tuple[int, ...], scorer: CompiledScorer) -> tuple[tuple[int, ...], ...]:
    return proposal_data(hand, scorer)[0]


def proposal_data(hand, scorer):
    """Reuse only identical ordered hands and card-effect profiles across shop projections."""
    if scorer.proposal_cache is None:
        return _proposals(hand, scorer.proposal_key)
    data = scorer.proposal_cache.get(hand)
    if data is None:
        # Random root simulations have little reuse across decisions.
        data = _build_proposals(hand, scorer.proposal_key)
        if len(scorer.proposal_cache) < 8192:
            scorer.proposal_cache[hand] = data
    return data


def _build_proposals(hand, key):
    alliance, jump, radiate, need_exact2, need_max_u, profile = key
    n = len(hand)
    if not n:
        return (), (), ()
    out = [(hand[0],)]
    pairs = []
    triples = []
    suits = ([], [], [], [])
    suit_ids = CARD_ALLIANCE_SUIT if alliance else CARD_SUIT
    rank_mask = 0
    # Rollout hands are sorted. Equal ranks are contiguous, including exact duplicates.
    prev = -1
    for i, c in enumerate(hand):
        suits[suit_ids[c]].append(c)
        r = CARD_RANK[c]
        if r != prev:
            rank_mask |= 1 << r
            start = i
            prev = r
        else:
            length = i - start + 1
            if length == 2:
                pairs.append((r, hand[start:i + 1]))
            elif length == 3:
                triples.append((r, hand[start:i + 1]))
            if length <= 4:
                out.append(hand[start:i + 1])

    for (_, a), (_, b) in combinations(pairs, 2):
        out.append(a + b)
    for r, a in triples:
        for s, b in pairs:
            if r != s:
                out.append(a + b if r > s else b + a)

    if profile is not None:
        ops, mult_priority = card_tables(profile)
        high_blue = max(hand, key=ops.__getitem__)
        if high_blue != hand[0]:
            out.append((high_blue,))
        high_mult = max(hand, key=mult_priority.__getitem__) if profile[0] or profile[-1] else high_blue
        if high_mult != hand[0] and high_mult != high_blue:
            out.append((high_mult,))
    best_suit = max(suits, key=len)
    if profile and (profile[1] or profile[2]) and 2 <= len(best_suit) <= 4:
        for sg in suits:
            if (sg is not best_suit and len(sg) == len(best_suit)
                    and sum(ops[c][0] for c in sg) > sum(ops[c][0] for c in best_suit)):
                best_suit = sg
    if len(best_suit) >= 5:
        for sg in suits:
            if len(sg) < 5:
                continue
            nat = tuple(sg[:5])
            out.append(nat)
            if len(sg) > 5:
                if profile is not None:
                    fav_blue = tuple(sorted(
                        sorted(sg, key=ops.__getitem__, reverse=True)[:5],
                        key=CARD_ORDER_KEY.__getitem__,
                    ))
                    if fav_blue != nat:
                        out.append(fav_blue)
                    fav_mult = tuple(sorted(
                        sorted(sg, key=mult_priority.__getitem__, reverse=True)[:5],
                        key=CARD_ORDER_KEY.__getitem__,
                    ))
                    if fav_mult != nat and fav_mult != fav_blue:
                        out.append(fav_mult)
                suited_mask = 0
                for c in sg:
                    suited_mask |= 1 << CARD_RANK[c]
                for run in _runs(suited_mask, jump)[0][:3]:
                    out.append(_run_cards(sg, run))
    runs, near = _runs(rank_mask, jump)
    for run in runs[:3]:
        out.append(_run_cards(hand, run))

    def add(combo):
        if combo:
            out.append(combo)

    # Kicker-augmented plays for 孤行之冠 / 稳定结构 / 弃子之冠.
    if (need_exact2 or need_max_u) and not radiate and n >= 3:
        # Single + 2 kickers (unused=2) / Single + 4 kickers (unused=4, max)
        single_core = (hand[0],)
        if need_exact2 and n >= 3:
            add(_pick_kicker_codes(hand, single_core, 2))
        if need_max_u and n >= 5:
            add(_pick_kicker_codes(hand, single_core, 4))
        elif need_max_u and n >= 3:
            add(_pick_kicker_codes(hand, single_core, n - 1))

        # Best pair + 2 kickers (unused=2) / + 3 kickers (unused=3)
        if pairs:
            for _, g in pairs[:2]:
                p2 = (g[0], g[1])
                if need_exact2 and n >= 4:
                    add(_pick_kicker_codes(hand, p2, 2))
                if need_max_u and n >= 5:
                    add(_pick_kicker_codes(hand, p2, 3))
        # Best triple + 2 kickers (unused=2)
        if triples and n >= 5:
            t3 = (triples[0][1][0], triples[0][1][1], triples[0][1][2])
            add(_pick_kicker_codes(hand, t3, 2))

    # Radiate (辐射): every played card scores. Include the top five by contribution.
    if radiate and n >= 5:
        # Rank cards by individual blue+red synergy (KQ, face, suit bonus, odd/even, val)
        scored_cards = sorted(
            range(n),
            key=lambda i: (
                ops[hand[i]][1] > 1.0,
                ops[hand[i]][2],
                ops[hand[i]][0],
                -i,
            ),
            reverse=True,
        )
        top_idx = sorted(scored_cards[:5])
        add(tuple(hand[i] for i in top_idx))
        # Also best pair + 3 highest-scoring other cards
        if pairs:
            g = pairs[0][1]
            p_set = set()
            cnt_p = 0
            for idx in range(n):
                if hand[idx] == g[0] or (cnt_p == 1 and hand[idx] == g[1]):
                    p_set.add(idx)
                    cnt_p += 1
                    if cnt_p == 2:
                        break
            extras = [i for i in scored_cards if i not in p_set][:3]
            if len(p_set) + len(extras) <= 5:
                add(tuple(hand[i] for i in sorted(p_set | set(extras))))

    if radiate:
        add(hand[:5])
    if need_exact2 or need_max_u or radiate or len(best_suit) >= 5:
        out = list(dict.fromkeys(c for c in out if len(c) != 5 or CARD_RANK[c[0]] != CARD_RANK[c[-1]]))
    data = tuple(out), tuple(best_suit), _run_cards(hand, near) if near else ()
    return data


_proposals = lru_cache(maxsize=16384)(_build_proposals)


@lru_cache(maxsize=4096)
def flush_chance(pool, outs, held, slots, turns):
    """Hit five of one chosen suit by cycling off-suit cards without replacement."""
    if held >= 5:
        return 1.0
    draw = min(5, slots - held, pool)
    if turns <= 0 or draw <= 0 or held + min(outs, turns * draw) < 5:
        return 0.0
    return sum(
        comb(outs, hit) * comb(pool - outs, draw - hit)
        * flush_chance(pool - draw, outs - hit, held + hit, slots, turns - 1)
        for hit in range(max(0, draw + outs - pool), min(draw, outs) + 1)
    ) / comb(pool, draw)


def remainder_potential(
    hand_codes: tuple[int, ...],
    keep_mask: int,
    pool_codes: tuple[int, ...],
    scorer: CompiledScorer,
    pool_counts=None,
) -> float:
    """Fast heuristic potential of the kept hand (used to break ties and rank candidate diversity)."""
    kept = [hand_codes[i] for i in range(len(hand_codes)) if (keep_mask >> i) & 1]
    if not kept:
        return 0.0
    alliance = scorer.alliance
    r_cnt = Counter(CARD_RANK[c] for c in kept)
    s_cnt = Counter(_suit_key(c, alliance) for c in kept)
    if pool_counts is None:
        pool_counts = Counter(scorer.suits[c] for c in pool_codes), Counter(CARD_RANK[c] for c in pool_codes)
    p_s_cnt, p_r_cnt = pool_counts

    score = 0.0
    # Pair / triple / quad value
    for r, cnt in r_cnt.items():
        if cnt >= 4:
            score += 65.0
        elif cnt == 3:
            score += 36.0 + 4.0 * p_r_cnt.get(r, 0)
        elif cnt == 2:
            score += 14.0 + 2.5 * p_r_cnt.get(r, 0)
            if scorer.has_pair_knower:
                score += 10.0

    # Flush potential (check pool has enough outs to reach 5!)
    best_flush = 0.0
    for s, cnt in s_cnt.items():
        need_s = 5 - cnt
        outs = p_s_cnt.get(s, 0)
        if need_s <= 0:
            best_flush = max(best_flush, 55.0 + (20.0 if scorer.has_flush_knower else 0.0))
        elif cnt >= 3 and outs >= need_s:
            val = (28.0 if cnt == 4 else 11.0) + outs * (1.8 if cnt == 4 else 0.6)
            if scorer.has_flush_knower:
                val *= 1.45
            best_flush = max(best_flush, val)
    score += best_flush

    # Straight / SF potential
    rmask = 0
    for r in r_cnt:
        rmask |= 1 << r
    run_masks = JUMP_STRAIGHT_MASKS_LIST if scorer.jump else STRAIGHT_MASKS_LIST
    best_run = 0.0
    for rm in run_masks:
        hit = (rmask & rm).bit_count()
        if hit == 5:
            best_run = max(best_run, 50.0 + (22.0 if scorer.has_straight_knower else 0.0))
        elif hit == 4:
            missing_bit = rm ^ (rmask & rm)
            miss_r = missing_bit.bit_length() - 1
            outs = p_r_cnt.get(miss_r, 0)
            if outs > 0:
                val = 16.0 + outs * 2.5
                if scorer.has_straight_knower:
                    val *= 1.6
                best_run = max(best_run, val)
    score += best_run

    # High-card / knower-specific card retention
    for c in kept:
        v = CARD_VAL[c]
        score += 0.35 * v
        if scorer.has_kq_knower and CARD_KQ[c]:
            score += 14.0
        if scorer.has_face_knower and CARD_FACE[c]:
            score += 6.0
        if scorer.has_odd_knower and CARD_ODD[c]:
            score += 4.5
        if scorer.has_even_knower and CARD_EVEN[c]:
            score += 4.5
        if CARD_SUIT[c] in scorer.suit_bonus_suits:
            score += 2.5
    return score


def generate_discard_candidates(
    hand_codes: tuple[int, ...],
    pool_codes: tuple[int, ...],
    available: int,
    scorer: CompiledScorer,
    best_move: RootMove | None,
    limit: int = 16,
) -> list[int]:
    """Generate structured discard masks (0-indexed bitmasks).

    Explicitly covers:
    - 4-card Straight Flush / Royal Flush cores EVEN INSIDE an existing 5-card Flush (fixes AKQJ9!)
    - 3/4/5-card Flush cores (respecting 同盟)
    - 4-card Straight & Jump-Straight cores (all 10 normal or 128 jump masks, incl. low-A)
    - Pairs, Two-Pairs, Triples, Quads, Full House cores
    - Knower-specific cores (加冕 KQ, 人物 JQK, 奇数, 偶数, 花色加成)
    - Keep current best scoring core
    - Full redraw (drop lowest 5 cards)
    """
    n = len(hand_codes)
    max_drop = min(5, n, available)
    if max_drop <= 0:
        return []
    alliance = scorer.alliance
    pool_s_cnt = Counter(_suit_key(c, alliance) for c in pool_codes)
    pool_r_cnt = Counter(CARD_RANK[c] for c in pool_codes)
    pool_c_cnt = Counter(pool_codes)

    # Order indices by lowest value first for capping drops at max_drop
    low_order = sorted(
        range(n),
        key=lambda i: (
            scorer.has_kq_knower and CARD_KQ[hand_codes[i]],
            scorer.has_face_knower and CARD_FACE[hand_codes[i]],
            CARD_VAL[hand_codes[i]],
            CARD_RANK[hand_codes[i]],
            -i,
        ),
    )

    cand_scores = {}  # drop_mask -> priority_score

    def add_keep(keep_indices, prio: float):
        keep_set = set(keep_indices)
        drop_list = [i for i in low_order if i not in keep_set]
        if not drop_list:
            return
        drop_list = drop_list[:max_drop]
        dm = 0
        for i in drop_list:
            dm |= 1 << i
        if dm and prio > cand_scores.get(dm, -1e9):
            cand_scores[dm] = prio

    # 1. Full redraw (drop lowest max_drop cards)
    add_keep((), 50.0)

    # 2. Keep current best scoring cards
    if best_move is not None:
        keep_best = [i for i in range(n) if (best_move.used_mask >> i) & 1]
        add_keep(keep_best, 65.0)

    # Group indices by rank & suit
    by_rank = {}
    by_suit = {}
    for i, c in enumerate(hand_codes):
        by_rank.setdefault(CARD_RANK[c], []).append(i)
        by_suit.setdefault(_suit_key(c, alliance), []).append(i)

    # 3. Straight Flush / Royal Flush 4-card & 3-card cores (CRITICAL: works even inside 5-card flush!)
    run_masks = JUMP_STRAIGHT_MASKS_LIST if scorer.jump else STRAIGHT_MASKS_LIST
    sf_best_candidates = []
    for s, idxs in by_suit.items():
        if len(idxs) < 3:
            continue
        s_rmask = 0
        s_r_to_i = {}
        for i in idxs:
            r = CARD_RANK[hand_codes[i]]
            s_rmask |= 1 << r
            if r not in s_r_to_i:
                s_r_to_i[r] = i
        for rm in run_masks:
            common = s_rmask & rm
            hits = common.bit_count()
            if hits == 4:
                miss_r = (rm ^ common).bit_length() - 1
                # Count exact matching suit+rank cards in pool
                if alliance:
                    suits_match = (0, 1) if s == 0 else (2, 3)
                    outs = sum(pool_c_cnt.get(miss_r * 4 + ms, 0) for ms in suits_match)
                else:
                    outs = pool_c_cnt.get(miss_r * 4 + s, 0)
                if outs > 0:
                    keep = [s_r_to_i[r] for r in range(13) if (common >> r) & 1]
                    top_rank = rm.bit_length() - 1
                    sf_best_candidates.append((100.0 + outs * 12.0 + top_rank * 0.5, keep))
            elif hits == 3 and max_drop >= 2:
                miss = rm ^ common
                outs_ok = True
                outs_prod = 1
                for r in range(13):
                    if (miss >> r) & 1:
                        if alliance:
                            suits_match = (0, 1) if s == 0 else (2, 3)
                            o = sum(pool_c_cnt.get(r * 4 + ms, 0) for ms in suits_match)
                        else:
                            o = pool_c_cnt.get(r * 4 + s, 0)
                        if o == 0:
                            outs_ok = False
                            break
                        outs_prod *= o
                if outs_ok:
                    keep = [s_r_to_i[r] for r in range(13) if (common >> r) & 1]
                    top_rank = rm.bit_length() - 1
                    sf_best_candidates.append((58.0 + outs_prod * 2.0 + top_rank * 0.3, keep))
    sf_best_candidates.sort(key=lambda x: -x[0])
    for prio, keep in sf_best_candidates[:4]:
        add_keep(keep, prio)

    # 4. Flush cores (3, 4, and top-4 of 5+ suit)
    for s, idxs in by_suit.items():
        li = len(idxs)
        outs = pool_s_cnt.get(s, 0)
        if li >= 4 and outs >= 1:
            # Keep top 4 of suit (also handles 5-card flush dropping 5th lowest card!)
            top4 = idxs[:4]
            bonus = 20.0 if scorer.has_flush_knower else 0.0
            add_keep(top4, 88.0 + outs + bonus)
            if li >= 5:
                add_keep(idxs[:5], 62.0 + bonus)
        elif li == 3 and outs >= 2 and max_drop >= 2:
            bonus = 15.0 if scorer.has_flush_knower else 0.0
            add_keep(idxs, 64.0 + outs * 0.8 + bonus)

        elif li == 2 and scorer.has_flush_knower and max_drop >= 3 and outs >= 3:
            add_keep(idxs, 51.0 + outs + sum(scorer.card_ops[hand_codes[i]][0] for i in idxs) * .08)

    # 5. Rank-based cores: Pairs, Two-Pairs, Triples, Quads
    multi_ranks = [(r, idxs) for r, idxs in by_rank.items() if len(idxs) >= 2]
    multi_ranks.sort(key=lambda x: (len(x[1]), x[0]), reverse=True)
    all_multi = [i for _, idxs in multi_ranks for i in idxs]
    if all_multi:
        add_keep(all_multi, 82.0)
    for r, idxs in multi_ranks[:3]:
        if len(idxs) >= 3:
            add_keep(idxs[:3], 86.0 + pool_r_cnt.get(r, 0) * 4.0)
            if len(idxs) >= 4:
                add_keep(idxs[:4], 90.0)
        elif len(idxs) == 2:
            add_keep(idxs, 70.0 + pool_r_cnt.get(r, 0) * 3.0)
    if len(multi_ranks) >= 2:
        # Keep top two pairs (chase Full House)
        add_keep(multi_ranks[0][1][:2] + multi_ranks[1][1][:2], 78.0)

    # 6. Straight / Jump-Straight 4-card cores (and strong 3-card if 跳跃)
    hand_rmask = 0
    for r in by_rank:
        hand_rmask |= 1 << r
    straight_cands = []
    for rm in run_masks:
        common = hand_rmask & rm
        hits = common.bit_count()
        if hits == 4:
            miss_r = (rm ^ common).bit_length() - 1
            outs = pool_r_cnt.get(miss_r, 0)
            if outs > 0:
                keep = [by_rank[r][0] for r in range(13) if (common >> r) & 1]
                # Count open-endedness (how many valid run_masks contain this exact 4-rank common mask)
                top_r = rm.bit_length() - 1
                prio = 74.0 + outs * 2.5 + top_r * 0.25 + (16.0 if scorer.has_straight_knower else 0.0)
                straight_cands.append((prio, common, keep))
    # Aggregate multi-out 4-rank straight draws (e.g. 5-6-7-8 has TWO 4-card windows -> 8 outs!)
    by_common = {}
    for prio, common, keep in straight_cands:
        prev = by_common.get(common)
        if prev is None:
            by_common[common] = [prio, keep]
        else:
            prev[0] += 10.0  # bonus for open-ended / double-gutshot / jump multi-out!
    for prio, keep in sorted(by_common.values(), key=lambda x: -x[0])[:3]:
        add_keep(keep, prio)

    # Preserve a four-rank draw alongside a live flush when they overlap.
    # Choose suited physical copies first, including duplicated ranks.
    for suit, ids in by_suit.items():
        if len(ids) not in (3, 4) or pool_s_cnt[suit] < 5 - len(ids):
            continue
        suited = {CARD_RANK[hand_codes[i]] for i in ids}
        for prio, keep in by_common.values():
            extra = [i for i in keep if CARD_RANK[hand_codes[i]] not in suited]
            if len(extra) == 1 and len(ids) + 1 < n:
                add_keep(ids + extra, prio + 5.0)

    # 7. Knower-specific cores (加冕 KQ, 人物, 奇数, 偶数)
    if scorer.has_kq_knower:
        kq = [i for i, c in enumerate(hand_codes) if CARD_KQ[c]]
        if kq:
            add_keep(kq, 84.0)
    if scorer.has_face_knower:
        faces = [i for i, c in enumerate(hand_codes) if CARD_FACE[c]]
        if 2 <= len(faces) <= 5:
            add_keep(faces, 72.0)
    if scorer.has_odd_knower:
        odds = [i for i, c in enumerate(hand_codes) if CARD_ODD[c]]
        if 3 <= len(odds) <= 5:
            add_keep(odds[:5], 68.0)
    if scorer.has_even_knower:
        evens = [i for i, c in enumerate(hand_codes) if CARD_EVEN[c]]
        if 3 <= len(evens) <= 5:
            add_keep(evens[:5], 68.0)

    # Sort by priority + slight tie-break on drop size & remainder potential
    ranked = sorted(
        cand_scores.items(),
        key=lambda kv: (kv[1], kv[0].bit_count(), -kv[0]),
        reverse=True,
    )
    return [dm for dm, _ in ranked[:limit]]


def root_candidates(
    hand_codes: tuple[int, ...],
    root_moves: list[RootMove],
    pool_codes: tuple[int, ...],
    available: int,
    plays: int,
    disc: int,
    scorer: CompiledScorer,
    growth_weights: tuple[float, ...],
    limit: int = 26,
) -> list[tuple[int, int, RootMove | None]]:
    """Build unified structured root action list: [(kind, mask, RootMove_or_None), ...].

    kind: 0 = PLAY, 1 = DISCARD.
    Eliminates E_s's K=10 5-card kicker truncation AND includes 0-discard cycle plays,
    growth plays, 最后一战 hold plays, and full-coverage discard candidates.
    """
    n = len(hand_codes)
    full_mask = (1 << n) - 1
    by_mask = {m.mask: m for m in root_moves}
    best = root_moves[0]

    actions = []
    seen = set()

    def add_play(m: RootMove | None):
        if m is None:
            return
        k = (0, m.mask)
        if k not in seen:
            seen.add(k)
            actions.append((0, m.mask, m))

    def add_discard(dm: int):
        if not dm or disc <= 0 or available <= 0:
            return
        k = (1, dm)
        if k not in seen:
            seen.add(k)
            actions.append((1, dm, best))

    # Precompute remainder potential cache
    rem_cache = {}
    pool_counts = Counter(scorer.suits[c] for c in pool_codes), Counter(CARD_RANK[c] for c in pool_codes)

    def rem_pot(mask: int) -> float:
        keep_mask = full_mask ^ mask
        v = rem_cache.get(keep_mask)
        if v is None:
            v = remainder_potential(hand_codes, keep_mask, pool_codes, scorer, pool_counts)
            rem_cache[keep_mask] = v
        return v

    # Always include highest-score play first (unless plays==1 and disc>0, where only discards can win)
    if plays > 1 or disc == 0 or available == 0:
        add_play(best)

    # 1. Discard candidates (up to 10 when plays>1, up to limit when plays==1)
    disc_limit = limit if plays == 1 else (10 if disc > 0 else 8)
    disc_masks = generate_discard_candidates(
        hand_codes, pool_codes, available, scorer, best, limit=disc_limit,
    ) if available > 0 else []

    if plays == 1 and disc > 0 and available > 0:
        for dm in disc_masks:
            add_discard(dm)
        return actions[:limit]

    # 2. Size-stratified best plays (1..5 cards!) — fixes E_s K=10 5-card kicker truncation!
    # For each card count k in 1..5, pick the highest-score move, breaking ties by remainder potential + growth
    if plays > 1:
        by_size = {}
        for m in root_moves:
            cur = by_size.get(m.size)
            if cur is None:
                by_size[m.size] = [m]
            elif m.score >= cur[0].score * 0.92:
                cur.append(m)
        for sz in (5, 4, 3, 2, 1):
            bucket = by_size.get(sz)
            if not bucket:
                continue
            top_sc = bucket[0].score
            # Best pure score + remainder potential for this play size
            best_sz = max(
                (m for m in bucket if m.score == top_sc),
                key=lambda m: (rem_pot(m.mask), scorer.weighted_growth(m.gain, growth_weights), -m.mask),
            )
            add_play(best_sz)

        # Also for best scoring core (best.used_mask), include best 5-card kicker play if different
        if best.size < 5:
            same_core_5 = [
                m for m in root_moves
                if m.size == 5 and m.score == best.score and m.used_mask == best.used_mask
            ]
            if same_core_5:
                add_play(max(same_core_5, key=lambda m: (rem_pot(m.mask), scorer.weighted_growth(m.gain, growth_weights))))

        # 3. Growth & unused-card optimal plays (双射 / 饱和 / 孤行 / 稳定 / 弃子)
        if scorer.active_grows:
            for d_pos in range(len(scorer.active_grows)):
                g_cands = [m for m in root_moves if m.gain[d_pos] > 0]
                if g_cands:
                    max_g = max(m.gain[d_pos] for m in g_cands)
                    best_g = max(
                        (m for m in g_cands if m.gain[d_pos] == max_g),
                        key=lambda m: (m.score, rem_pot(m.mask)),
                    )
                    add_play(best_g)
                    # Also highest-scoring move with positive growth in this dim
                    if g_cands[0] is not best_g:
                        add_play(g_cands[0])

        # 4. Cross-hand-type top plays (distinct hand types scoring >= 35% of best)
        seen_types = {best.hand_type}
        for m in root_moves[1:]:
            if m.score < best.score * 0.35:
                break
            if m.hand_type not in seen_types:
                seen_types.add(m.hand_type)
                add_play(m)
                if len(seen_types) >= 5:
                    break

        # 5. Low-score trash cycle plays (CRITICAL for 0-discards, 苦修, 节俭, 穷途之冠!)
        # Convert top discard masks directly into PLAY actions (skipping five_alike automatically via by_mask)
        cycle_templates = disc_masks if disc_masks else generate_discard_candidates(
            hand_codes, pool_codes, min(5, available) if available > 0 else 5, scorer, best, limit=8,
        )
        cycle_added = 0
        for dm in cycle_templates:
            cm = by_mask.get(dm)
            if cm is not None and (0, cm.mask) not in seen:
                add_play(cm)
                cycle_added += 1
                if cycle_added >= (6 if (disc == 0 or scorer.has_kuxiu or scorer.has_thrift) else 3):
                    break

        # 6. 最后一战 hold-strong-core plays (play disjoint cards to preserve big last-play combo!)
        if scorer.has_last_stand:
            holds = [best.used_mask]
            # Also hold 4-flush or 3-of-a-kind / two-pair cores
            for dm in cycle_templates[:4]:
                holds.append(full_mask ^ dm)
            for hold_mask in holds:
                if not hold_mask:
                    continue
                disjoint = [m for m in root_moves if (m.mask & hold_mask) == 0]
                if disjoint:
                    # Pick best scoring disjoint move (prefer drawing more cards on tie)
                    best_disj = max(
                        disjoint[:12],
                        key=lambda m: (m.score + 0.01 * m.size * max(1, best.score * 0.05), m.size, rem_pot(m.mask)),
                    )
                    add_play(best_disj)
                    # Also max-size disjoint move to maximize draw turnover
                    max_sz_disj = max(disjoint, key=lambda m: (m.size, m.score))
                    add_play(max_sz_disj)

    # Reserve space for the highest-priority redraws even with many hold/growth plays.
    if disc > 0 and available > 0:
        del actions[max(1, limit - len(disc_masks)):]
        for dm in disc_masks:
            add_discard(dm)

    return actions[:limit]
