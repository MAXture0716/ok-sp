"""Precision play solver (精算最优): exact endgame + adaptive 4D-growth CRN rollout."""
from functools import lru_cache
from math import comb
import random
import time

from .precision_core import (
    CARD_KQ,
    CARD_RANK,
    CompiledScorer,
    add_growth,
    build_pool,
    economy_for_role,
    encode_cards,
    exact_return_dict,
    mask_to_indices1,
    parse_round,
    remove_by_mask,
    solve_root_moves,
    sort_codes,
    stable_seed,
)
from .precision_exact import (
    certified_multi_play_finish,
    certified_redraw,
    exact_last_redraw,
    growth_seconds,
    pick_one_play_win,
)
from .precision_moves import _run_cards, _runs, flush_chance, proposal_data, root_candidates


def paired_pvalue(b: int, c: int) -> float:
    """Exact one-sided McNemar binomial p-value for H0: P(win_A) <= P(win_B)."""
    n = b + c
    if n <= 0:
        return 1.0
    return sum(comb(n, i) for i in range(b, n + 1)) / (1 << n)


def _coin_seconds(role, money, rounds_left: int) -> float:
    """Future time credit for one coin, independent of the time saved by the play itself."""
    if rounds_left <= 0:
        return 0.0
    econ = economy_for_role(role)
    if econ.remaining_play_income <= 0:
        return 0.0
    v = 1.9 * min(1.0, rounds_left / 6.0)
    if money is None:
        return v
    if not econ.interest_enabled:
        return v * (0.85 if money < 16 else (0.45 if money < 28 else 0.15))
    if money < 25:
        bonus = 0.55 if (money + 1) % 5 == 0 else 0.22
        return v * (1.0 + bonus * min(rounds_left, 4) / 4.0)
    # Above interest cap: still slight spending value (not literally zero if low-mid round, smaller than below cap)
    return v * (0.25 if money < 35 else 0.10)


def _time_credit(plays_left, disc_left, cards_selected, coin_seconds, growth, kuxiu_seconds,
                 disc_coin_seconds=0.0):
    """Seconds saved relative to spending every action. Charge clicks on both kinds."""
    return ((9.5 + coin_seconds) * plays_left + (1.65 + disc_coin_seconds) * disc_left
            - .70 * cards_selected + growth + (kuxiu_seconds if disc_left >= 3 else 0.0))


def _choose_rollout_keep(hand, best_used, best_ht, scorer, suit, near):
    """Prefer live flush draws when the loadout makes one worth several ordinary plays."""
    if len(suit) >= 4 and (len(best_used) < 4 or scorer.has_flush_knower):
        if len(suit) >= 5:
            mask = 0
            for c in suit:
                mask |= 1 << CARD_RANK[c]
            sf = _runs(mask, scorer.jump)[1]
            if sf:
                return _run_cards(suit, sf)
        return suit[:4]
    if len(suit) >= 3 and scorer.has_flush_knower and not scorer.has_straight_knower:
        return suit
    if best_ht in (2, 3):
        return best_used
    if near and (scorer.has_straight_knower or not scorer.has_flush_knower):
        return near
    if scorer.has_kq_knower:
        kq = tuple(c for c in hand if CARD_KQ[c])
        if len(kq) >= 2:
            return kq[:4]
    if len(best_used) < 2 and scorer.has_flush_knower:
        return suit[:3]
    return best_used


def _remove_cards_entity(hand, gone):
    """Small physical multisets. Each remove consumes just one occurrence."""
    kept = list(hand)
    for c in gone:
        kept.remove(c)
    return kept


def _drop_for_keep(hand, keep, max_drop=5):
    if max_drop <= 0:
        return ()
    return tuple(_remove_cards_entity(hand, keep)[-max_drop:])


@lru_cache(maxsize=96)
def _trajectory_cache(proposal_key, names, post_ops, blue, red, total_levels, weights):
    """Shared deterministic trajectories for repeated projections of the same loadout.

    Only immutable result tuples are retained. Never store a scorer or a live deck.
    """
    return {}


def rollout_from_state(
    hand: tuple[int, ...],
    deck: list[int],
    plays: int,
    disc: int,
    need: int,
    scorer: CompiledScorer,
    growth_weights: tuple[float, ...],
    initial_grown: tuple[int, ...] = (),
    first_action: tuple[int, int, int, tuple[int, ...]] | None = None,
) -> tuple[int, int, int, tuple[int, ...], int]:
    """Scale-free adaptive rollout supporting 4D growth, 最后一战, 苦修, 节俭, 辐射, 0-disc cycle, partial draw.

    first_action: optional (kind, mask, score, gain) already evaluated at root.
    Returns: (won, plays_left, disc_left, total_grown, final_score).
    """
    if first_action is not None:
        return _rollout(hand, deck, plays, disc, need, scorer, growth_weights, initial_grown, first_action)[:5]
    cache = _trajectory_cache(scorer.proposal_key, scorer.owned_names, scorer.post_ops,
                              scorer.base_blue, scorer.base_red, scorer.total_levels, growth_weights)
    key = (hand, tuple(deck), plays, disc, need, initial_grown)
    result = cache.get(key)
    if result is None:
        result = _rollout(hand, deck, plays, disc, need, scorer, growth_weights, initial_grown, None)[:5]
        if len(cache) < 128:
            cache[key] = result
    return result


def _rollout(hand, deck, plays, disc, need, scorer, growth_weights, initial_grown, first_action,
             root_keep=None, suit_pool=None, growth_credit=None):
    """Also return the number of selected cards, including plays after pile exhaustion."""
    clicks = 0
    p = plays
    d = disc
    gap = need
    total_score = 0
    grown = initial_grown if initial_grown else ((0,) * len(scorer.active_grows))
    offset = 0
    deck_len = len(deck)
    has_grows = bool(scorer.active_grows)
    has_ls = scorer.has_last_stand
    has_kuxiu = scorer.has_kuxiu
    has_qiongtu = scorer.has_qiongtu
    has_thrift = scorer.has_thrift
    radiate = scorer.radiate

    # Apply root action first if provided
    if first_action is not None:
        kind, mask, sc, gn = first_action
        if kind == 0:
            gap -= sc
            total_score += sc
            p -= 1
            if has_grows:
                grown = add_growth(grown, gn)
            if gap <= 0:
                return 1, p, d, grown, total_score, mask.bit_count()
            if p <= 0:
                return 0, 0, d, grown, total_score, mask.bit_count()
        else:
            d -= 1
        kept = root_keep if root_keep is not None else remove_by_mask(hand, mask)
        clicks = mask.bit_count()
        q = min(clicks, deck_len)
        if q > 0:
            hand = sort_codes(kept + deck[offset:offset + q])
            offset += q
        else:
            hand = tuple(kept)
        if not hand:
            return 0, p, d, grown, total_score, clicks

    # Adaptive follow-up loop (strictly terminates in <= plays + disc steps)
    while p > 0 and gap > 0 and hand:
        is_last = (p == 1)
        props, suit, near = proposal_data(hand, scorer)
        if not props:
            break

        # Evaluate all proposals; check for instant winning move (pick max growth among winners!)
        best_pts = -1
        best_combo = props[0]
        best_ht = 0
        best_used = ()
        best_gain = ()

        win_combo = None
        win_pts = -1
        win_gain = ()
        win_wg = 0.0

        for combo in props:
            pts, ht, used, gain = scorer.eval_codes(combo, is_last, d, grown)
            if pts >= gap:
                # Root rollouts cap coverage at the target. Shop valuation uses
                # uncapped points, so finish comparing winning proposals there.
                if not has_grows and first_action is not None:
                    return 1, p - 1, d, grown, total_score + pts, clicks + len(combo)
                wg = scorer.weighted_growth(gain, growth_weights) if has_grows else 0.0
                if growth_credit is not None:
                    wg = growth_credit * wg - .70 * len(combo)
                if win_combo is None or wg > win_wg or (wg == win_wg and pts > win_pts):
                    win_combo = combo
                    win_pts = pts
                    win_gain = gain
                    win_wg = wg
            if pts > best_pts:
                best_pts = pts
                best_combo = combo
                best_ht = ht
                best_used = used
                best_gain = gain

        # 1. Instant kill available -> execute growth-optimal win immediately!
        if win_combo is not None:
            clicks += len(win_combo)
            total_score += win_pts
            p -= 1
            if has_grows:
                grown = add_growth(grown, win_gain)
            return 1, p, d, grown, total_score, clicks

        pile_rem = deck_len - offset
        if is_last and (d <= 0 or pile_rem <= 0):
            if has_grows:
                grown = add_growth(grown, best_gain)
            return 0, 0, d, grown, total_score + best_pts, clicks + len(best_combo)

        # If 最后一战 is owned and p > 1, save the strongest combo for the final 3x play!
        if has_ls and p > 1:
            # Check if best_combo played on last_play (3x) would carry most of the gap
            last_pts = scorer.eval_codes(best_combo, True, d, grown)[0]
            if last_pts >= gap * 0.72:
                # Play trash cards disjoint from best_used to dig / chip while preserving best_used for last play!
                hold = best_combo if scorer.has_unused_knower else best_used
                trash = _drop_for_keep(hand, hold)
                if trash and (pile_rem or len(hand) - len(trash) >= p - 1):
                    t_pts, _, _, t_gain = scorer.eval_codes(trash, False, d, grown)
                    if t_pts >= 0 and (pile_rem > 0 or p > 2 or last_pts + t_pts >= gap):
                        clicks += len(trash)
                        if pile_rem and d > 0 and last_pts < gap and (not has_kuxiu or d > 3) and (
                            scorer.eval_codes(best_combo, True, d - 1, grown)[0] == last_pts
                        ):
                            # Discard trash to upgrade last-play hand if last_pts alone isn't quite enough yet
                            d -= 1
                            kept = _remove_cards_entity(hand, trash)
                            q = min(len(trash), pile_rem)
                            hand = sort_codes(kept + deck[offset:offset + q])
                            offset += q
                            continue
                        # Play trash to burn down plays to p == 1 while preserving last-play hand!
                        gap -= t_pts
                        total_score += t_pts
                        p -= 1
                        if has_grows:
                            grown = add_growth(grown, t_gain)
                        kept = _remove_cards_entity(hand, trash)
                        q = min(len(trash), pile_rem)
                        hand = sort_codes(kept + deck[offset:offset + q])
                        offset += q
                        continue

        pace = gap / p
        if pile_rem and (is_last or best_pts < pace or
                         (d and scorer.has_flush_knower and len(suit) in (3, 4) and best_pts < pace * 1.25)):
            keep = _choose_rollout_keep(hand, best_used, best_ht, scorer, suit, near)
            drop = _drop_for_keep(hand, keep, min(5, pile_rem))
            if drop:
                want_discard = bool(d)
                if d and not is_last:
                    # Price the discard at the actual slot order and remaining count.
                    # A crown only loses its +15 at 2 -> 1. A held flush draw is
                    # worth chasing when its upside covers that recurring cost.
                    loss = 0
                    if has_thrift or (has_qiongtu and d == 2):
                        loss = best_pts - scorer.eval_codes(best_combo, False, d - 1, grown)[0]
                    upside = pace - best_pts
                    if scorer.has_flush_knower and keep == suit and len(suit) in (3, 4):
                        projected = scorer.flush_value[d - 1]
                        if suit_pool:
                            # Only the sampled prefix is visible at this decision.
                            # Unknown masked cards belong to the population, not the draw count.
                            population, counts = suit_pool
                            suit_id = scorer.suits[suit[0]]
                            outs = counts[suit_id]
                            for j in range(offset):
                                outs -= scorer.suits[deck[j]] == suit_id
                            chance = flush_chance(population - offset, outs, len(suit),
                                                  len(suit) + len(drop), 1)
                        else:
                            # Standalone shop projections lack a known pool.
                            chance = (1 - .75 ** len(drop) if len(suit) == 4 else
                                      1 - .75 ** len(drop) - len(drop) * .25 * .75 ** (len(drop) - 1))
                        upside += chance * max(0, min(gap, projected) - best_pts)
                    want_discard = upside > loss * (p - 1) + (pace * .25 if has_kuxiu and d == 3 else 0)
                    if want_discard and has_thrift and keep == suit and p >= 2:
                        # Bank a strong off-suit pair while drawing the same
                        # cards. Preserving thrift raises all subsequent scores.
                        cycle = scorer.eval_codes(drop, False, d, grown)[0]
                        if cycle >= .5 * pace and cycle >= .8 * best_pts:
                            want_discard = False
                if want_discard:
                    clicks += len(drop)
                    d -= 1
                    kept = _remove_cards_entity(hand, drop)
                    q = len(drop)
                    hand = sort_codes(kept + deck[offset:offset + q])
                    offset += q
                    continue
                # The draw can be useful even if it turns over the same number
                # of cards (two pair -> four off-suit) or just two in a short hand.
                if p >= 2 and not radiate and best_pts < pace and (
                    len(drop) > len(best_combo) or len(suit) >= 3 and keep == suit or keep == near
                ):
                    pts, _, _, gain = scorer.eval_codes(drop, False, d, grown)
                    if pts >= 0:
                        best_combo, best_pts, best_gain = drop, pts, gain

        clicks += len(best_combo)
        gap -= best_pts
        total_score += best_pts
        p -= 1
        if has_grows:
            grown = add_growth(grown, best_gain)
        kept = _remove_cards_entity(hand, best_combo)
        q = min(len(best_combo), pile_rem)
        hand = sort_codes(kept + deck[offset:offset + q]) if q else tuple(kept)
        offset += q

    return (1 if gap <= 0 else 0), p, d, grown, total_score, clicks


def choose(
    cards: list[str],
    st: dict,
    need: int,
    *,
    stats: dict | None = None,
    deadline_ms: float | None = None,
) -> tuple[str, list[int], dict]:
    """Main entry point for 精算最优 (PRECISION_POLICY).

    Returns ('play'|'discard', 1-indexed position list, advise.evaluate dict).
    Never mutates `cards` or `st`.
    """
    t_start = time.perf_counter() if deadline_ms is not None else 0.0
    plays = int(st['plays'])
    disc = int(st['disc'])
    role = st.get('role')
    masked_count = int(st.get('masked_count', 0))
    money = st.get('money')
    rnd_no, _, rounds_left = parse_round(st.get('cur_round'))
    final_round = rnd_no is not None and rounds_left == 0
    hand_codes = encode_cards(cards)
    if not hand_codes or not 1 <= plays <= 4 or not 0 <= disc <= 4 or need < 1:
        raise ValueError('Invalid hand, plays, discards or target')
    scorer = CompiledScorer(st, st.get('joy', ()))
    growth_weights = scorer.slot_growth_weights()
    pool_info = build_pool(hand_codes, st, masked_count=masked_count)
    available = pool_info.available

    def finish_return(kind: int, mask: int, mode: str, proof: str, win_rate: float = 1.0,
                      cand_cnt: int = 1, samples: int = 0, b_val: int = 0, c_val: int = 0,
                      deadline_hit: bool = False, validation_n: int = 0):
        if stats is not None:
            stats.update(
                precision_mode=mode,
                proof_status=proof,
                candidate_count=cand_cnt,
                sample_count=samples,
                estimated_win_rate=round(win_rate, 4),
                validation_samples=validation_n,
                paired_pvalue=(paired_pvalue(b_val, c_val)
                               if validation_n and not deadline_hit else None),
                paired_b=b_val,
                paired_c=c_val,
                deck_consistent=pool_info.consistent,
                masked_count=masked_count,
                deadline_hit=deadline_hit,
            )
        idx1 = mask_to_indices1(mask)
        if kind == 0:
            return 'play', idx1, exact_return_dict(cards, mask, st, disc)
        # For discard, return evaluation dict of current best hand (matching ok-sp contract)
        return 'discard', idx1, exact_return_dict(cards, root_moves[0].mask, st, disc)

    # 1. Single root solve using zero-diff CompiledScorer
    root_moves = solve_root_moves(hand_codes, scorer, plays == 1, disc)
    best_move = root_moves[0]

    # 2. Bank a certain win. Even zero-income roles pay for an extra play.
    one_win = pick_one_play_win(root_moves, need, scorer, growth_weights, rounds_left)
    if one_win is not None:
        return finish_return(0, one_win.mask, 'one_play_win', 'EXACT', 1.0)

    # 3. Last play and no possible redraw.
    if plays == 1 and (disc == 0 or available == 0):
        return finish_return(0, best_move.mask, 'last_play_max', 'EXACT', 0.0)

    # 4. A budget-limited failure to certify is not a proof of impossibility.
    if available == 0:
        cert = certified_multi_play_finish(
            hand_codes, root_moves, need, plays, disc, scorer, growth_weights,
            rounds_left, pile_empty=True, max_nodes=120000,
        )
        if cert is not None:
            return finish_return(0, cert.mask, cert.mode, cert.proof_status, 1.0)
        return finish_return(0, best_move.mask, 'empty_pile_best', 'ESTIMATED', 0.0)

    # Deterministic per-state RNG (cross-process reproducible; ignore irrelevant money on confirmed final round)
    seed_money = None if final_round else money
    seed = stable_seed(
        'precision_v1', role, cards, plays, disc, need, available,
        st.get('cur_round'), seed_money,
        tuple((k.get('name'), k.get('red', 0), k.get('mult', 1)) for k in st.get('knowers', ())),
        tuple(sorted((h, tuple(v)) for h, v in (st.get('levels') or {}).items() if v)),
        len(pool_info.cards),
    )
    rng = random.Random(seed)

    # 5. Last play + single discard (plays == 1, disc == 1) -> precision redraw oracle!
    if plays == 1 and disc == 1:
        dec = exact_last_redraw(hand_codes, root_moves, pool_info.cards, available, need, scorer, rng)
        return finish_return(dec.kind, dec.mask, dec.mode, dec.proof_status, dec.est_win_rate, cand_cnt=dec.nodes)

    econ = economy_for_role(role)
    coin_w = _coin_seconds(role, money, rounds_left)
    disc_coin_w = coin_w * econ.remaining_discard_income

    # 6. Multi-play in-hand certified finish (BEFORE MC! Covers 最后一战 + 4D growth + min-plays-first!)
    if plays >= 2:
        # Depth-2 on <=8 cards has at most C(8,<=5)^2 = 47,524 pairs; 50,000 nodes guarantees exhaustive certification.
        cert_nodes = 50000 if len(hand_codes) <= 8 else 35000
        cert = certified_multi_play_finish(
            hand_codes, root_moves, need, plays, disc, scorer, growth_weights,
            rounds_left, pile_empty=False, max_nodes=cert_nodes,
        )
        if cert is not None:
            # Even a five-card discard plus five-card kill costs less
            # than two singles. Preserve valuable guaranteed growth unless confirmed final round.
            if (disc and pool_info.consistent
                    and (final_round or (not scorer.active_grows and not (scorer.has_kuxiu and disc == 3)))):
                if deadline_ms is not None and (time.perf_counter() - t_start) * 1000.0 >= deadline_ms:
                    return finish_return(0, cert.mask, cert.mode, cert.proof_status, 1.0, deadline_hit=True)
                # Guaranteed 2-play backup redraw requires next-turn depth-2 search to be exhaustive (total hand <= 8).
                backup_cards = (cert.cards if cert.mode == 'multi_play_finish_2'
                                and len(hand_codes) + masked_count <= 8 else 0)
                redraw = certified_redraw(
                    hand_codes, pool_info.cards, available, plays, disc, need, scorer, best_move,
                    backup_cards=backup_cards, disc_coin_s=disc_coin_w,
                    final_round=final_round,
                )
                if redraw:
                    return finish_return(1, redraw, 'certified_redraw', 'CERTIFIED')
            return finish_return(0, cert.mask, cert.mode, cert.proof_status, 1.0)

    # 7. Include both play and discard representatives.
    n_cards = len(hand_codes)
    cand_limit = 22 if n_cards >= 10 else 26
    actions = root_candidates(
        hand_codes, root_moves, pool_info.cards, available, plays, disc,
        scorer, growth_weights, limit=cand_limit,
    )
    if len(actions) == 1:
        k0, m0, _ = actions[0]
        return finish_return(k0, m0, 'single_action', 'ESTIMATED', 0.0, cand_cnt=1)

    scorer.proposal_cache = {}

    # 8. 3-Stage CRN Paired Successive Halving with strict survival guard & dynamic economy
    # Dinkelbach lambda + T_restart (~500s per clear): balances real speed vs survival.
    win_seconds = 500.0
    grow_w = growth_seconds(rounds_left)
    kuxiu_w = 12.0 * min(1.0, rounds_left / 6.0) if scorer.has_kuxiu else 0.0

    draw_len = min(available, len(pool_info.cards), 5 * (plays + disc - 1))
    # Deterministic compute budget purely from state complexity (no wall-clock drift when deadline_ms is None).
    horizon = plays + disc
    heavy = int(scorer.has_unused_knower) + int(scorer.radiate) + int(scorer.alliance) + int(scorer.jump)
    if (n_cards >= 10 and (horizon >= 5 or heavy >= 1)) or (horizon >= 6 and heavy >= 2):
        stages = ((20, 4), (36, 2), (72, 1))
    elif n_cards >= 9 or heavy >= 2 or (horizon >= 6 and heavy >= 1):
        stages = ((28, 5), (48, 2), (96, 1))
    elif horizon >= 6:
        stages = ((40, 6), (72, 2), (144, 1))
    elif horizon >= 5 or heavy >= 1:
        stages = ((44, 7), (76, 2), (152, 1))
    else:
        stages = ((48, 8), (80, 2), (160, 1))

    # Pre-unpack root actions
    act_tuples = []
    for kind, mask, rm in actions:
        if kind == 0:
            act_tuples.append((0, mask, rm.score, rm.gain))
        else:
            act_tuples.append((1, mask, 0, ()))

    root_keeps = [remove_by_mask(hand_codes, m) for _, m, _ in actions]
    m_cnt = len(actions)
    active = list(range(m_cnt))
    finalist_pair = None
    b_diag = c_diag = validation_n = 0
    wins = [0] * m_cnt
    sec_sum = [0.0] * m_cnt
    cov_sum = [0.0] * m_cnt
    total_n = 0
    completed_winner = 0
    completed_wins = 0
    completed_n = 0
    deadline_hit = False

    pool_list = list(pool_info.cards)
    suit_pool = None
    if scorer.has_flush_knower:
        suits = [scorer.suits[c] for c in pool_list]
        suit_pool = (len(suits), tuple(suits.count(i) for i in range(4)))

    # Couple equivalent flush draws across suits: a common random index
    # falls into the most-retained suit first. Every ordering is a permutation
    # of the physical pool, chosen before seeing any sampled deck.
    aligned = []
    if not disc and scorer.has_flush_knower and not scorer.alliance and not scorer.has_last_stand:
        groups = [[] for _ in range(4)]
        for c in pool_list:
            groups[scorer.suits[c]].append(c)
        for kept in root_keeps:
            count = [0] * 4
            for card in kept:
                count[scorer.suits[card]] += 1
            order = sorted(range(4), key=lambda s: (count[s], len(groups[s])), reverse=True)
            aligned.append([c for s in order for c in groups[s]])
        pool_list = list(range(len(pool_list)))

    def utility(i):
        # Avoid optimizing the speed of a forced loss on sparse samples.
        if not wins[i]:
            return False, cov_sum[i], 0.0, -i
        return True, wins[i] * win_seconds + sec_sum[i], cov_sum[i], -i

    for stage_idx, (batch_n, keep_k) in enumerate(stages):
        batch_done = 0
        for _ in range(batch_n):
            if deadline_ms is not None and (time.perf_counter() - t_start) * 1000.0 >= deadline_ms:
                deadline_hit = True
                break
            # Share proposals across actions on this deck only.
            scorer.proposal_cache.clear()
            deck = rng.sample(pool_list, draw_len)
            for ai in active:
                w, p_rem, d_rem, tot_g, f_sc, clicks = _rollout(
                    hand_codes, [aligned[ai][j] for j in deck] if aligned else deck,
                    plays, disc, need, scorer, growth_weights,
                    (), act_tuples[ai], root_keeps[ai], suit_pool, grow_w,
                )
                if finalist_pair:
                    if ai == finalist_pair[0]:
                        leader_win = w
                    else:
                        b_diag += int(leader_win > w)
                        c_diag += int(w > leader_win)
                        validation_n += 1
                wins[ai] += w
                cov_sum[ai] += min(f_sc, need) / need
                growth = grow_w * scorer.weighted_growth(tot_g, growth_weights) if w and tot_g else 0.0
                sec_sum[ai] += _time_credit(p_rem, d_rem, clicks, coin_w if w else 0.0,
                                            growth, kuxiu_w if w else 0.0,
                                            disc_coin_w if w else 0.0)
            batch_done += 1
        if not deadline_hit and deadline_ms is not None and (time.perf_counter() - t_start) * 1000.0 >= deadline_ms:
            deadline_hit = True
        if deadline_hit:
            break
        total_n += batch_done
        if stage_idx == 0:
            active.sort(key=utility, reverse=True)
            completed_winner = active[0]
            completed_wins = wins[completed_winner]
            completed_n = total_n
            active = active[:keep_k]
        elif stage_idx == 1:
            leader = max(active, key=utility)
            surv_champ = max(active, key=lambda i: (wins[i], sec_sum[i], cov_sum[i], -i))
            if surv_champ != leader:
                contender = surv_champ
            else:
                contender = max((i for i in active if i != leader), key=utility)
            completed_winner = leader
            completed_wins = wins[leader]
            completed_n = total_n
            finalist_pair = (leader, contender)
            active = list(finalist_pair)
        else:
            completed_winner = max(active, key=utility)
            completed_wins = wins[completed_winner]
            completed_n = total_n
        if len(active) <= 1:
            break

    # b/c are leader-only / contender-only wins on the independent holdout.
    # If an explicit deadline interrupts a stage, never act on arbitrary partial
    # samples; fall back to the last completed stage (or deterministic actions[0]).
    if deadline_hit:
        chosen_ai = completed_winner
        win_rate = completed_wins / completed_n if completed_n else 0.0
        sample_out = completed_n
        b_diag = c_diag = validation_n = 0
    else:
        chosen_ai = max(active, key=utility)
        # Keep the independent holdout as a survival veto.
        if finalist_pair and validation_n == stages[-1][0]:
            leader, contender = finalist_pair
            if b_diag > c_diag and paired_pvalue(b_diag, c_diag) <= .05:
                chosen_ai = leader
            elif c_diag > b_diag and paired_pvalue(c_diag, b_diag) <= .05:
                chosen_ai = contender
        win_rate = wins[chosen_ai] / total_n if total_n else 0.0
        sample_out = total_n

    c_kind, c_mask, _ = actions[chosen_ai]
    return finish_return(
        c_kind,
        c_mask,
        'crn_halving',
        'ESTIMATED',
        win_rate,
        cand_cnt=m_cnt,
        samples=sample_out,
        b_val=b_diag,
        c_val=c_diag,
        deadline_hit=deadline_hit,
        validation_n=validation_n,
    )
