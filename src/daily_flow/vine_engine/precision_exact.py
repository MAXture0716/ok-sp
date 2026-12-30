"""Exact endgame solver (1-play kill, multi-play DP, 1-draw redraw)."""
from collections import Counter
from dataclasses import dataclass
from itertools import combinations, product
import math
import random

from .precision_core import (
    CARD_ORDER_KEY,
    CARD_RANK,
    JUMP_STRAIGHT_MASKS_LIST,
    STRAIGHT_MASKS_LIST,
    CompiledScorer,
    RootMove,
    add_growth,
    remove_by_mask,
    solve_root_moves,
    sort_codes,
)
from .precision_moves import fast_proposals, generate_discard_candidates


@dataclass(frozen=True, slots=True)
class ExactDecision:
    kind: int           # 0 = PLAY, 1 = DISCARD
    mask: int
    mode: str           # e.g. 'one_play_win', 'multi_play_finish', 'exact_redraw'
    proof_status: str   # 'EXACT', 'CERTIFIED', 'ESTIMATED'
    est_win_rate: float = 1.0
    nodes: int = 0
    best_move: RootMove | None = None
    cards: int = 0


def pick_one_play_win(
    root_moves: list[RootMove],
    need: int,
    scorer: CompiledScorer,
    growth_weights: tuple[float, ...],
    rounds_left: int,
) -> RootMove | None:
    """Trade only surplus clicks for growth. Excess points carry no value."""
    if not root_moves or root_moves[0].score < need:
        return None
    winners = (m for m in root_moves if m.score >= need)
    if rounds_left > 0 and scorer.active_grows:
        # Discount late growth. At full value +4 red pays for one extra
        # card, +8 for two, and a stacked trigger can justify all four.
        seconds = growth_seconds(rounds_left)
        return max(winners, key=lambda m: (
            seconds * scorer.weighted_growth(m.gain, growth_weights) - .70 * m.size,
            -m.size, scorer.raw_red_gain(m.gain), m.score, -m.mask,
        ))
    return max(winners, key=lambda m: (-m.size, m.score, -m.mask))


def growth_seconds(rounds_left: int) -> float:
    """Conservative future time credit per weighted point of permanent red."""
    return .24 * min(1.0, rounds_left / 6.0)


def certified_multi_play_finish(
    hand_codes: tuple[int, ...],
    root_moves: list[RootMove],
    need: int,
    plays: int,
    disc: int,
    scorer: CompiledScorer,
    growth_weights: tuple[float, ...],
    rounds_left: int,
    pile_empty: bool = False,
    max_nodes: int = 80000,
) -> ExactDecision | None:
    """Iterative-deepening certified multi-play in-hand finish (2..plays hands).

    - Tracks ALL 4 growth knowers + 最后一战 + discards accurately.
    - Prefer fewer plays. At depth two charge clicks on both plays against permanent growth.
    - For depth==3..4 uses memoized DFS with optimistic upper bound pruning.
    """
    if plays < 2 or not root_moves or max_nodes <= 0 or len(hand_codes) < 2:
        return None
    # Re-sorting after a draw can change the order of card multipliers.
    if not pile_empty and hand_codes != sort_codes(hand_codes):
        return None
    # With no unused-card effects every padded play has a root submove
    # with identical points and growth that consumes fewer physical cards.
    if not scorer.has_unused_knower:
        root_moves = [m for m in root_moves if not m.unused]

    zero_g = (0,) * len(scorer.active_grows)
    nodes = 0

    max_gain = tuple(max(gains) for gains in zip(*(m.gain for m in root_moves)))
    # Bound even the best possible second play before constructing per-gain tables.
    if max_gain or (scorer.has_last_stand and plays == 2):
        second_ceiling = max(scorer.eval_codes(m.codes, plays == 2, disc, max_gain)[0] for m in root_moves)
    else:
        second_ceiling = root_moves[0].score

    # --- Depth 2 fast path ---
    b_tables = {}
    second_last = (plays == 2)
    best_d2 = None
    credit = growth_seconds(rounds_left)

    for a in root_moves:
        if a.score + second_ceiling < need:
            break
        # The adapter rejects a zero remaining target even on an empty pile.
        if a.score >= need - 1 or a.size == len(hand_codes):
            continue
        rem_gap = need - a.score
        gsig = a.gain
        table = b_tables.get(gsig)
        if table is None:
            rows = []
            for b in root_moves:
                b_sc, _, _, b_gain = scorer.eval_codes(b.codes, second_last, disc, gsig)
                if b_sc > 0:
                    rows.append((b_sc, b.mask, b_gain))
            rows.sort(key=lambda r: -r[0])
            b_tables[gsig] = rows
            table = rows

        if not table or table[0][0] < rem_gap:
            continue

        for b_sc, b_mask, b_gain in table:
            if nodes >= max_nodes:
                break
            nodes += 1
            if b_sc < rem_gap:
                break
            if a.mask & b_mask:
                continue
            tot_g = add_growth(a.gain, b_gain)
            wg = scorer.weighted_growth(tot_g, growth_weights) if rounds_left > 0 else 0.0
            raw = scorer.raw_red_gain(tot_g) if rounds_left > 0 else 0
            size = a.size + b_mask.bit_count()
            key = (credit * wg - .70 * size, -a.size, raw, a.score + b_sc, -a.mask)
            if best_d2 is None or key > best_d2[:-2]:
                best_d2 = (*key, size, a)
            # A one-card finish already minimizes clicks for this prefix.
            if size == a.size + 1 and (not credit or not scorer.active_grows):
                break
        if nodes >= max_nodes:
            break

    if best_d2 is not None:
        return ExactDecision(
            kind=0,
            mask=best_d2[-1].mask,
            mode='multi_play_finish_2',
            proof_status='CERTIFIED',
            est_win_rate=1.0,
            nodes=nodes,
            best_move=best_d2[-1],
            cards=best_d2[-2],
        )

    if plays < 3 or len(hand_codes) < 3 or nodes >= max_nodes:
        return None

    # --- Depth 3..plays memoized DFS (exact 4D growth + 最后一战) ---
    # Bound work even on ten/eleven-card hands with multiple active growth slots.
    dfs_budget = max_nodes if pile_empty else min(max_nodes, 25000)
    tables = {}

    def get_table(grown: tuple[int, ...], is_last: bool):
        key = (grown, is_last and scorer.has_last_stand)
        t = tables.get(key)
        if t is None:
            scored = []
            for idx, m in enumerate(root_moves):
                sc, _, _, gn = scorer.eval_codes(m.codes, is_last, disc, grown)
                if sc > 0:
                    scored.append((sc, idx, m.mask, gn))
            scored.sort(key=lambda r: -r[0])
            tables[key] = scored
            t = scored
        return t

    # A safe bound may reuse the best move and grant every growth dimension
    # its maximum simultaneously. Use the real turn for 最后一战 even when
    # searching for a line shorter than the number of remaining plays.
    upper = [root_moves[0].score, second_ceiling]
    max_depth = min(plays, len(hand_codes))
    for step in range(2, max_depth):
        optimistic = tuple(step * x for x in max_gain)
        rows = get_table(optimistic, step + 1 == plays)
        upper.append(rows[0][0] if rows else 0)

    for target_depth in range(3, max_depth + 1):
        if sum(upper[:target_depth]) < need:
            continue
        lost = set()
        tails = [sum(upper[i + 1:target_depth]) for i in range(target_depth)]

        def dfs(used_mask, rem_steps, actual_plays_left, grown, gap):
            nonlocal nodes, finish_size
            # Skipping an exact tie makes failure non-monotone in the gap.
            state_key = (used_mask, rem_steps, grown, gap)
            if state_key in lost or nodes >= dfs_budget:
                return None
            table = get_table(grown, actual_plays_left == 1)
            remaining = len(hand_codes) - used_mask.bit_count()
            floor = gap - tails[target_depth - rem_steps]
            for sc, idx, mmask, gn in table:
                if sc < floor or nodes >= dfs_budget:
                    break
                nodes += 1
                if mmask & used_mask:
                    continue
                if sc >= gap:
                    finish_size = used_mask.bit_count() + mmask.bit_count()
                    return idx
                if sc == gap - 1 or remaining - mmask.bit_count() < rem_steps - 1:
                    continue
                next_g = add_growth(grown, gn)
                if dfs(used_mask | mmask, rem_steps - 1, actual_plays_left - 1, next_g, gap - sc) is not None:
                    return idx
            lost.add(state_key)
            return None

        finish_size = 0
        hit_idx = dfs(0, target_depth, plays, zero_g, need)
        if hit_idx is not None:
            hit_move = root_moves[hit_idx]
            return ExactDecision(
                kind=0,
                mask=hit_move.mask,
                mode=f'multi_play_finish_{target_depth}',
                proof_status='CERTIFIED',
                est_win_rate=1.0,
                nodes=nodes,
                best_move=hit_move,
                cards=finish_size,
            )
        if nodes >= dfs_budget:
            break

    return None


def certified_redraw(hand, pool, available, plays, disc, need, scorer, best,
                     backup_cards: int = 0, disc_coin_s: float = 0.0,
                     final_round: bool = False):
    """Can a cheaper discard preserve a proven finish?

    1. 100%-1-play-win redraw: fewer than k misses certifies every k-card draw
       (pick_one_play_win is exhaustive on every hand size).
    2. Guaranteed-backup redraw: strictly limited to 2-play backups on hands of
       at most 8 cards, where next-turn depth-2 search (<= 218^2 = 47,524 < 50,000
       nodes) is mathematically guaranteed to exhaustively re-certify the finish.
    """
    if (not pool or available < 1 or disc < 1 or plays < 2
            or (not final_round and (scorer.active_grows or scorer.has_kuxiu and disc == 3))):
        return None
    pool_counts = Counter(pool)
    pool_n = len(pool)
    candidates = generate_discard_candidates(hand, pool, available, scorer, best, limit=12)
    for mask in sorted(candidates, key=int.bit_count):
        k = mask.bit_count()
        if k > pool_n:
            continue
        kept = remove_by_mask(hand, mask)
        if k == pool_n:
            after = sort_codes(kept + list(pool))
            if any(scorer.eval_codes(c, False, disc - 1)[0] >= need for c in fast_proposals(after, scorer)):
                return mask
        misses = 0
        for card, cnt in pool_counts.items():
            after = sort_codes(kept + [card])
            if not any(scorer.eval_codes(c, False, disc - 1)[0] >= need
                       for c in fast_proposals(after, scorer)):
                misses += cnt
                if misses >= k:
                    break
        else:
            return mask

    # Guaranteed 2-play backup redraw (zero risk, strictly lower expected time).
    # Only enabled when len(hand) <= 8 so next-turn depth-2 search (max_nodes=50000)
    # is guaranteed exhaustive (C(8,<=5)^2 = 47,524 < 50,000) even with unused knowers.
    if backup_cards <= 0 or not 3 <= len(hand) <= 8:
        return None
    n = len(hand)
    max_k = min(4, available, pool_n, n - 2)
    by_suit = {}
    for i, c in enumerate(hand):
        by_suit.setdefault(scorer.suits[c], []).append(i)
    backup_masks = set()
    for s, idxs in by_suit.items():
        if len(idxs) >= 4:
            keep4 = set(idxs[:4])
            off = [i for i in range(n - 1, -1, -1) if i not in keep4]
            for k in range(1, min(max_k, len(off)) + 1):
                dm = 0
                for i in off[:k]:
                    dm |= 1 << i
                backup_masks.add(dm)
    freq = Counter(CARD_RANK[c] for c in hand)
    order = sorted(range(n), key=lambda i: (freq[CARD_RANK[hand[i]]], -i))
    for dm in candidates:
        prefix = 0
        for i in order:
            if dm & (1 << i):
                prefix |= 1 << i
                backup_masks.add(prefix)
                if prefix.bit_count() == max_k:
                    break

    best_saved = 0.25
    best_mask = None
    old_time = 19.0 + 0.70 * backup_cards
    for dm in sorted(backup_masks, key=lambda m: (m.bit_count(), m)):
        k = dm.bit_count()
        kept = tuple(remove_by_mask(hand, dm))
        if len(kept) < 2:
            continue
        if len(kept) < backup_cards and not scorer.active_grows:
            continue
        kept_roots = solve_root_moves(kept, scorer, False, disc - 1)
        backup = certified_multi_play_finish(
            kept, kept_roots, need, plays, disc - 1, scorer, (), 0,
            pile_empty=False, max_nodes=50000,
        )
        if backup is None or backup.mode != 'multi_play_finish_2':
            continue
        backup_time = max(old_time, 19.0 + 0.70 * backup.cards)
        outs = 0
        hit_cards_sum = 0
        for card, cnt in pool_counts.items():
            after = sort_codes(list(kept) + [card])
            min_hit = 6
            for combo in fast_proposals(after, scorer):
                if len(combo) < min_hit and scorer.eval_codes(combo, False, disc - 1)[0] >= need:
                    min_hit = len(combo)
            if min_hit <= 5:
                outs += cnt
                hit_cards_sum += cnt * min_hit
        if outs <= 0:
            continue
        if k > pool_n - outs:
            q = 1.0
        else:
            q = 1.0 - math.comb(pool_n - outs, k) / math.comb(pool_n, k)
        avg_hit = hit_cards_sum / outs
        new_time = (1.65 + 0.70 * k + disc_coin_s) + q * (9.5 + 0.70 * avg_hit) + (1.0 - q) * backup_time
        saved = old_time - new_time
        if saved > best_saved:
            best_saved = saved
            best_mask = dm
    return best_mask


def _scoring_subsets(entities, scorer, max_q):
    """Yield possible scoring cores, in draw order, preserving physical copies.

    Without kicker bonuses or radiation, removing all non-scoring cards
    leaves the same hand type, used cards and score. Only the cores matter.
    """
    if max_q == 1:
        # The pile may have a single card left but many possible identities.
        # Keep draw multiplicity and avoid combining multiple unknowns.
        visible = [e for e in entities if e[1]]
        for size in range(1, 6):
            yield from combinations(visible, size)
        for entity in entities:
            if entity[1]:
                continue
            for size in range(min(5, len(visible))):
                for kept in combinations(visible, size):
                    yield sorted((*kept, entity), key=lambda e: CARD_ORDER_KEY[e[0]])
        return
    if scorer.radiate or scorer.has_unused_knower:
        for n in range(1, 6):
            yield from combinations(entities, n)
        return

    ranks = [[] for _ in range(13)]
    suits = [[] for _ in range(4)]
    for entity in entities:
        c = entity[0]
        yield (entity,)
        ranks[CARD_RANK[c]].append(entity)
        suits[scorer.suits[c]].append(entity)
    groups = [g for g in ranks[::-1] if len(g) >= 2]
    for i, group in enumerate(groups):
        for size in (2, 3, 4):
            yield from combinations(group, size)
        for other in groups[i + 1:]:
            for a, b in ((2, 2), (3, 2), (2, 3)):
                for x in combinations(group, a):
                    for y in combinations(other, b):
                        yield x + y
    for group in suits:
        yield from combinations(group, 5)
    for run in (JUMP_STRAIGHT_MASKS_LIST if scorer.jump else STRAIGHT_MASKS_LIST):
        yield from product(*(ranks[r] for r in range(12, -1, -1) if run & (1 << r)))


def _draw_events(pool_size, max_q, rng):
    """One bit per physical draw. Large q use common random prefixes across masks."""
    sizes = [math.comb(pool_size, q) for q in range(1, max_q + 1)]
    exact = sum(sizes) <= 9000
    samples = [] if exact else [rng.sample(range(pool_size), max_q) for _ in range(768)]
    events = [0] * pool_size
    by_size = [0]
    pos = 0
    for q, size in enumerate(sizes, 1):
        start = pos
        draws = (combinations(range(pool_size), q) if exact or size <= len(samples)
                 else (sample[:q] for sample in samples))
        for draw in draws:
            bit = 1 << pos
            for j in draw:
                events[j] |= bit
            pos += 1
        by_size.append((1 << pos) - (1 << start))
    return events, by_size, exact


def _redraw_probabilities(hand, pool, max_q, need, scorer, rng):
    """Evaluate every legal mask at once by unioning winning draw events."""
    draw_bits, by_size, exact = _draw_events(len(pool), max_q, rng)
    entities = [(c, 1 << i, -1) for i, c in enumerate(hand)]
    entities.extend((c, 0, bits) for c, bits in zip(pool, draw_bits))
    entities.sort(key=lambda x: CARD_ORDER_KEY[x[0]])
    full = (1 << len(hand)) - 1
    wins = [0] * (full + 1)
    for subset in _scoring_subsets(entities, scorer, max_q):
        required = 0
        event = -1
        for _, bit, draws in subset:
            required |= bit
            event &= draws
            if not event:
                break
        # A kept-only combo cannot improve after consuming a discard, but
        # check it too in case a previously unsorted hand changes order.
        if event and event & ~wins[required]:
            combo = tuple(e[0] for e in subset)
            if scorer.eval_codes(combo, True, 0)[0] >= need:
                wins[required] |= event
    # Subset zeta transform with OR: each keep mask can use any winning
    # sub-hand. Multiple winners on the same draw count exactly once.
    for i in range(len(hand)):
        bit = 1 << i
        for kept in range(bit, full + 1):
            if kept & bit:
                wins[kept] |= wins[kept ^ bit]
    probs = {}
    for dm in range(1, full + 1):
        q = dm.bit_count()
        if q <= max_q:
            events = by_size[q]
            probs[dm] = (wins[full ^ dm] & events).bit_count() / events.bit_count()
    return probs, exact


def exact_last_redraw(
    hand_codes: tuple[int, ...],
    root_moves: list[RootMove],
    pool_codes: tuple[int, ...],
    available: int,
    need: int,
    scorer: CompiledScorer,
    rng: random.Random,
) -> ExactDecision:
    """Solve the final redraw. Dropping beyond available never improves a keep."""
    best = root_moves[0]
    max_q = min(5, len(hand_codes), available, len(pool_codes))
    if max_q <= 0:
        return ExactDecision(0, best.mask, 'empty_pool_fallback', 'EXACT', 0.0, 0, best)
    n = len(hand_codes) + len(pool_codes)
    # Large decks with arbitrary kicker effects or very many runs would
    # otherwise visit millions of five-card subsets. Keep that path explicit.
    # For radiate/unused_knower, _scoring_subsets enumerates all 1..5 subsets C(n, <=5),
    # which spikes >250ms at n=25; cap full subset enumeration at n <= 20.
    unstructured = scorer.radiate or scorer.has_unused_knower
    if max_q == 1 or (n <= 20 if unstructured else (
        n <= 25 or not (scorer.jump or scorer.alliance or len(set(pool_codes)) < len(pool_codes))
    )):
        probs, exact = _redraw_probabilities(hand_codes, pool_codes, max_q, need, scorer, rng)
    else:
        exact = False
        candidates = generate_discard_candidates(hand_codes, pool_codes, max_q, scorer, best, limit=16)
        samples = [rng.sample(pool_codes, max_q) for _ in range(256)]
        probs = {}
        for dm in candidates:
            kept = remove_by_mask(hand_codes, dm)
            q = dm.bit_count()
            draws = combinations(pool_codes, q) if q == 1 else (d[:q] for d in samples)
            wins = 0
            for draw in draws:
                hand = sort_codes(kept + list(draw))
                if any(scorer.eval_codes(c, True, 0)[0] >= need for c in fast_proposals(hand, scorer)):
                    wins += 1
            probs[dm] = wins / (len(pool_codes) if q == 1 else len(samples))

    dm = max(probs, key=lambda m: (probs[m], m.bit_count(), -m))
    return ExactDecision(1, dm, 'exact_last_redraw', 'EXACT' if exact else 'ESTIMATED',
                         probs[dm], len(probs), best)
