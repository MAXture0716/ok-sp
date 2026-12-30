"""Comprehensive unit tests for 精算最优 (PRECISION_POLICY)."""
from copy import deepcopy
from itertools import combinations
import random
import unittest
from unittest.mock import patch

from src.daily_flow.modules import vine_plan
from src.daily_flow.modules.vine_shop_goods import Offer
from src.daily_flow.vine_engine import (
    advise, es_value, market, precision_core, precision_exact, precision_moves, precision_play, precision_shop, strategy,
)


def _knower(name, **extra):
    d = dict(id=es_value.IDS.get(name, 'named'), name=name)
    d.update(extra)
    return d


class PrecisionCoreZeroDiffTest(unittest.TestCase):
    def test_straight_mask_counts(self):
        self.assertEqual(len(precision_core.STRAIGHT_MASKS), 10)
        self.assertEqual(len(precision_core.JUMP_STRAIGHT_MASKS), 128)

    def test_compiled_scorer_zero_diff_vs_advise_10000_combos(self):
        rng = random.Random(20261228)
        all_names = sorted(market.WEIGHTS.keys())
        deck_std = [r + s for r in advise.RANKS for s in 'MRSF']
        deck_kurati = [r + s for r in advise.RANKS for s in 'MF' for _ in range(2)]
        hand_types = list(advise.BASE.keys())

        checked = 0
        for trial in range(250):
            k_cnt = rng.randint(0, 6)
            picked = rng.sample(all_names, k_cnt)
            knowers = []
            for n in picked:
                k = _knower(n)
                if rng.random() < 0.35:
                    k['red'] = rng.choice([4, 8, 10, 24, 64])
                if rng.random() < 0.25:
                    k['blue'] = rng.choice([20, 50])
                if rng.random() < 0.20:
                    k['mult'] = rng.choice([1.3, 1.6, 2.2])
                if rng.random() < 0.20:
                    k['joy'] = 1.5
                knowers.append(k)
            levels = {}
            for ht in hand_types:
                if rng.random() < 0.3:
                    step_b = advise.LAGER_STEP[ht]
                    lv_inc = rng.randint(1, 5)
                    b0, r0 = advise.BASE[ht]
                    levels[ht] = [b0 + step_b * lv_inc, r0 + 2 * lv_inc]

            st = dict(knowers=knowers, levels=levels, enhanced=True)
            scorer = precision_core.CompiledScorer(st)

            # Sample 40 random 1..5 card combos per loadout (mix of std & Kurati duplicates)
            pool = deck_kurati if (trial % 5 == 0) else deck_std
            for _ in range(40):
                sz = rng.randint(1, 5)
                raw = rng.sample(pool, sz)
                # Keep play order matching canonical hand sort
                codes = precision_core.sort_codes(precision_core.encode_cards(raw))
                play_str = precision_core.decode_cards(codes)
                last_play = rng.choice([False, True])
                disc = rng.randint(0, 4)
                if advise.five_alike(play_str):
                    pts, _, _, _ = scorer.eval_codes(codes, last_play, disc)
                    self.assertEqual(pts, -1)
                    continue
                ref = advise.evaluate(play_str, dict(st, last_play=last_play), discards=disc)
                pts, ht_id, used_codes, gain = scorer.eval_codes(codes, last_play, disc)
                self.assertEqual(pts, ref['分数'], f'Mismatch on {play_str} knowers={knowers}')
                self.assertEqual(precision_core.HAND_NAMES[ht_id], ref['牌型'])
                self.assertEqual(precision_core.decode_cards(used_codes), ref['计分牌'])
                checked += 1

            # Also verify 4D dynamic growth delta matches direct red additions
            if scorer.active_grows:
                grown = tuple(rng.randint(0, 4) for _ in scorer.active_grows)
                ks_grown = deepcopy(knowers)
                for pos, dim in enumerate(scorer.active_grows):
                    gname = precision_core.GROW_NAMES[dim]
                    for k in ks_grown:
                        if k['name'] == gname:
                            k['red'] = k.get('red', 0) + grown[pos] * precision_core.GROW_STEP[dim]
                raw = rng.sample(pool, rng.randint(2, 5))
                codes = precision_core.sort_codes(precision_core.encode_cards(raw))
                play_str = precision_core.decode_cards(codes)
                if not advise.five_alike(play_str):
                    ref_g = advise.evaluate(play_str, dict(knowers=ks_grown, levels=levels, enhanced=True, last_play=True), discards=2)
                    pts_g, _, _, _ = scorer.eval_codes(codes, True, 2, grown)
                    self.assertEqual(pts_g, ref_g['分数'])

        self.assertGreaterEqual(checked, 9500)


class PrecisionExactAndOracleTest(unittest.TestCase):
    def test_akqj9_royal_flush_unique_optimal_discard_all_suits(self):
        # All 4 suit permutations of AKQJ9 + 3 off-suit cards, need 1501 (only Royal Flush 1510 wins)
        for suit, others in (('Y', ('B', 'R', 'G')), ('R', ('B', 'Y', 'G')),
                             ('B', ('Y', 'R', 'G')), ('G', ('Y', 'R', 'B'))):
            cards = [f'a{suit}', f'k{suit}', f'q{suit}', f'j{suit}', f'9{suit}',
                     f'8{others[0]}', f'4{others[1]}', f'3{others[2]}']
            s = vine_plan.Strategy()
            s.policy = vine_plan.PRECISION_POLICY
            s.role = 1
            action, chosen, _, _ = s.decide(cards, 1, 1, 1500, {})
            with self.subTest(suit=suit):
                self.assertEqual(action, 'discard')
                self.assertEqual(chosen, (4, 5, 6, 7))  # Must drop 9 + 3 off-suit (4/44 = 9.09% vs 3/44 = 6.82%)

    def test_last_stand_3_plays_certified_win(self):
        # Counterexample where highscore failed (761) and precision must win (>2000)
        s = vine_plan.Strategy()
        s.policy = vine_plan.PRECISION_POLICY
        s.role = 1
        s.knowers = [_knower('最后一战')]
        cards = 'aY aR aB kB kG 8Y 6R 3G'.split()
        action, chosen, _, _ = s.decide(cards, 0, 3, 1400, {})
        self.assertEqual(action, 'play')
        # Must preserve AAAKK (indices 0..4) for last play!
        self.assertTrue(set(chosen).isdisjoint(range(5)))

    def test_one_play_win_maximizes_permanent_growth(self):
        # Pair + 2 trash beats 500 AND triggers 双射(+8) + 孤行(+8) + 稳定(+10) = +26 red,
        # whereas Flush beats 500 with only 饱和(+4). Must pick the high-growth win!
        s = vine_plan.Strategy()
        s.policy = vine_plan.PRECISION_POLICY
        s.role = 1
        s.round = '5/14'
        s.knowers = [_knower('双射之冠', red=16), _knower('孤行之冠', red=16), _knower('稳定结构', red=10)]
        cards = 'aY kY qY jY 9Y 9R 4B 2G'.split()
        action, chosen, kind, pts = s.decide(cards, 2, 3, 500, {})
        self.assertEqual(action, 'play')
        self.assertGreater(pts, 500)
        # Should pick Pair + 2 trash (4 cards total, 2 unused -> +8+8+10 = +26 red), NOT 5-card flush (+0 red)!
        self.assertEqual(len(chosen), 4)
        self.assertEqual(kind, '成对')

    def test_two_play_certified_finish_with_guxing_growth(self):
        s = vine_plan.Strategy()
        s.policy = vine_plan.PRECISION_POLICY
        s.role = 1
        s.knowers = [_knower('孤行之冠')]
        cards = 'aR aB tY tG 9Y 9G 3B 2G'.split()
        action, chosen, _, sc1 = s.decide(cards, 0, 2, 1900, {})
        self.assertEqual(action, 'play')
        # Verify play 1 + play 2 strictly exceeds 1900 after applying receipt growth
        s.receipt(dict(cards=cards, action='play', choice=chosen, plays=2, discards=0), {})
        rest = [c for i, c in enumerate(cards) if i not in chosen]
        rest_eng = list(map(vine_plan.convert, rest))
        best2 = advise.solve(rest_eng, dict(knowers=s.knowers, levels={}, enhanced=True, last_play=True), discards=0)[0]
        self.assertGreater(sc1 + best2['分数'], 1900)

    def test_all_six_roles_and_masked_and_immutability(self):
        cases = [
            (1, 'aY kY qY jY 8B 7R 5G 2B'.split(), 2, 3, 2250),
            (2, 'aY aR kB qG 9Y 8R 5B 2G'.split(), 2, 3, 2500),
            (3, 'aB tR 9B 8G 7Y 5R 4B 2G'.split(), 2, 3, 4000),
            (4, 'aR aB kG qY 9R 8B 5G 2Y'.split(), 2, 4, 2500),
            (5, 'aY kY qY jY 9B 8B 7R 6G 5G 2R'.split(), 2, 4, 5000),
            (6, 'aY aY kG qG 9Y 7G 5Y 2G'.split(), 2, 4, 4500),
            (1, '?? aB kR 9B ?? 8B 7B 4G'.split(), 2, 3, 2250),
        ]
        for role, cards, disc, plays, need in cases:
            with self.subTest(role=role, cards=cards):
                s = vine_plan.Strategy()
                s.policy = vine_plan.PRECISION_POLICY
                s.role = role
                s.round = '6/14'
                s.knowers = [_knower('节俭')]
                before_k = deepcopy(s.knowers)
                action, chosen, _, _ = s.decide(cards, disc, plays, need, {})
                self.assertEqual(s.decision_trace['path'], 'precision')
                self.assertEqual(s.decision_trace['scoring_mode'], 'enhanced')
                self.assertIn(action, ('play', 'discard'))
                self.assertTrue(1 <= len(chosen) <= 5)
                self.assertTrue(all(cards[i] != '??' for i in chosen))
                self.assertEqual(s.knowers, before_k)
                # Reproducibility check
                action2, chosen2, _, _ = s.decide(cards, disc, plays, need, {})
                self.assertEqual((action, chosen), (action2, chosen2))


class PrecisionShopSafetyTest(unittest.TestCase):
    def test_blocks_p0_suicide_swap_guxing_240_on_round_13(self):
        # High-stack 孤行(240) can 1-shot 43,860, while 0-stack 双射 upper bound is 35,280 < 37,501!
        s = vine_plan.Strategy()
        s.policy = vine_plan.PRECISION_POLICY
        s.role = 1
        s.round = '13/14'
        s.round_shape = (8, 4, 3)
        s.knowers = [
            dict(id='named', name='孤行之冠', red=240, paid=6, fated=False, description='孤行之冠说明'),
            dict(id='alliance', name='同盟', paid=6, fated=True, description='同盟说明'),
            dict(id='named', name='跳跃', paid=5, fated=True, description='跳跃说明'),
            dict(id='named', name='奇数至上', paid=5, fated=True, description='奇数说明'),
            dict(id='named', name='偶数至上', paid=5, fated=True, description='偶数说明'),
        ]
        offer = Offer('双射之冠', (0, 0), 20, (0, 0), (894, 475), price=6, category='white',
                      name='双射之冠', owned=5, description='打出的传闻包含成对类型+8可信度', capacity=5)
        self.assertIsNone(s.sell_pair([offer]))

    def test_blocks_p0_suicide_swap_kuxiu_31_on_round_13(self):
        s = vine_plan.Strategy()
        s.policy = vine_plan.PRECISION_POLICY
        s.role = 1
        s.round = '13/14'
        s.round_shape = (8, 4, 3)
        s.latest_levels = {'成对': (105, 12), '同族': (110, 18)}
        s.knowers = [
            dict(id='kuxiu', name='苦修', mult=3.1, paid=6, fated=False, description='苦修说明'),
            dict(id='named', name='孤行之冠', red=140, paid=6, fated=True, description='孤行说明'),
            dict(id='named', name='最后一战', paid=6, fated=True, description='最后一战说明'),
            dict(id='named', name='节俭', paid=5, fated=True, description='节俭说明'),
            dict(id='named', name='加冕', paid=6, fated=True, description='加冕说明'),
        ]
        offer = Offer('饱和集', (0, 0), 25, (0, 0), (894, 475), price=5, category='white',
                      name='饱和集', owned=5, description='5张牌计分+4可信度', capacity=5)
        self.assertIsNone(s.sell_pair([offer]))

    def test_unlocks_straight_lager_for_gongxin_and_straight_build(self):
        s = vine_plan.Strategy()
        s.policy = vine_plan.PRECISION_POLICY
        s.role = 1
        s.round = '5/14'
        s.round_shape = (8, 4, 3)
        s.knowers = [_knower('公信之冠', paid=6, fated=False), _knower('跳跃', paid=5, fated=False), _knower('顺与从', paid=6, fated=False)]
        straight_lager = Offer('连环', (30, 3), 25, (0, 0), (894, 475), price=3, category='upgrade',
                               name='五月拉格', description='提升连环等级,+30传闻+3可信度')
        self.assertEqual(s.prefer([straight_lager]), straight_lager)

    def test_privilege_base_hand_not_double_counted(self):
        s = vine_plan.Strategy()
        s.policy = vine_plan.PRECISION_POLICY
        s.role = 1
        s.knowers = [_knower('特权', paid=6, fated=False)]
        # 9-card hand observed while owning 特权 -> base_hand must be 8, NOT 9!
        cards = 'aY kY qY jY tR 9B 8G 5R 2B'.split()
        s.decide(cards, 3, 4, 150, {})
        self.assertEqual(s._precision_base_hand(), 8)
        # Never auto-sell 特权
        self.assertIsNone(precision_shop.refund_for(s.knowers[0]))


class PrecisionBoundaryTest(unittest.TestCase):
    def test_all_knowers_slot_order_card_joy_and_growth(self):
        self.assertEqual(len(market.WEIGHTS), 41)
        hands = ('KM QR KM QF 5M', 'AM AR 5M 4R 3M', 'AM 3M 5M 7M 9M',
                 '2F 2F 2M 3M 3F', 'QF 8M 5S', 'AR')
        joy = ('KM', 'QF', 'AM', '2F')
        for name in sorted(market.WEIGHTS):
            others = ['储君之冠', '加冕', '安可', '同盟', '稳定结构']
            ordered = list(dict.fromkeys([name, *others]))
            for order in (ordered, ordered[::-1]):
                ks = [_knower(n, mult=1.3 if j == 0 else 1, red=7, joy=1.5 if j == 2 else 1)
                      for j, n in enumerate(order)]
                st = dict(knowers=ks, levels={'成对': [60, 6]}, enhanced=True)
                scorer = precision_core.CompiledScorer(st, joy)
                for raw in hands:
                    cards = raw.split()
                    codes = precision_core.encode_cards(cards)
                    for last, disc, amount in ((True, 2, 3), (False, 1, 0), (True, 2, 3)):
                        grown = (amount,) * len(scorer.active_grows)
                        after = precision_shop._apply_round_growth(ks, scorer, grown, False)
                        ref = advise.evaluate(cards, dict(st, knowers=after, last_play=last), joy, disc)
                        pts, kind, used, _ = scorer.eval_codes(codes, last, disc, grown)
                        self.assertEqual((pts, precision_core.HAND_NAMES[kind], precision_core.decode_cards(used)),
                                         (ref['分数'], ref['牌型'], ref['计分牌']), (order, raw, last, disc))
        bad = (48,) * 5
        self.assertEqual(scorer.eval_codes(bad, True, 0), (-1, -1, (), ()))
        with self.assertRaises(ValueError):
            scorer.eval_dict(bad, True, 0)
        self.assertNotIn(bad, precision_moves.fast_proposals(bad, scorer))

    def test_hand_cache_is_local_immutable_and_duplicate_safe(self):
        hand = precision_core.encode_cards('AM AM KR QR 8M 6F 2F'.split())
        normal = precision_core.CompiledScorer({})
        alliance = precision_core.CompiledScorer(dict(knowers=[_knower('同盟')]))
        props = precision_moves.fast_proposals(hand, normal)
        self.assertIs(props, precision_moves.fast_proposals(hand, normal))
        self.assertIsInstance(props, tuple)
        self.assertNotIn(hand[:5], props)
        self.assertIn(hand[:5], precision_moves.fast_proposals(hand, alliance))
        self.assertEqual(precision_play._remove_cards_entity(hand, (48,)), list(hand[1:]))
        self.assertEqual(precision_play._drop_for_keep(hand, (48,), 0), ())
        pool = precision_core.build_pool((48, 48), dict(suits='MF', copies=2, pile=50), 2)
        self.assertFalse(pool.consistent)
        self.assertEqual(pool.available, 48)
        self.assertNotIn(48, pool.cards)

    def test_all_physical_redraw_masks_against_independent_enumeration(self):
        hand = precision_core.encode_cards('AM AM KR 5F 4F'.split())
        pool = precision_core.encode_cards('KM KM 3F 2F'.split())
        for names, need in ((['同盟', '孪生之冠'], 500), (['孤行之冠', '稳定结构'], 1300),
                            (['辐射', '二进之冠'], 900)):
            st = dict(knowers=[_knower(n) for n in names], enhanced=True, levels={}, last_play=True)
            scorer = precision_core.CompiledScorer(st)
            probs, exact = precision_exact._redraw_probabilities(hand, pool, 3, need, scorer, random.Random(1))
            self.assertTrue(exact)
            self.assertEqual(len(probs), 25)
            for mask, prob in probs.items():
                kept = precision_core.remove_by_mask(hand, mask)
                outcomes = []
                for draw in combinations(pool, mask.bit_count()):
                    codes = precision_core.sort_codes(kept + list(draw))
                    best = advise.solve(precision_core.decode_cards(codes), st, discards=0)[0]
                    outcomes.append(best['分数'] >= need)
                self.assertEqual(prob, sum(outcomes) / len(outcomes), (names, mask))

    def test_one_available_card_with_unknown_duplicates_is_exact(self):
        hand = precision_core.encode_cards('AM KM QM JM 9F'.split())
        pool = precision_core.encode_cards(['TM'] * 2 + ['2F'] * 20)
        scorer = precision_core.CompiledScorer(dict(knowers=[_knower('辐射')]))
        roots = precision_core.solve_root_moves(hand, scorer, True, 1)
        dec = precision_exact.exact_last_redraw(hand, roots, pool, 1, 1501, scorer, random.Random(4))
        self.assertEqual((dec.mask, dec.nodes, dec.proof_status), (16, 5, 'EXACT'))
        self.assertAlmostEqual(dec.est_win_rate, 2 / 22)

    def test_six_oracle_outliers_use_physical_draws(self):
        # Oracle seed 7777. Masks below maximize full enumeration, including k=4,5.
        cases = (
            ('AM AF QS TM 8R 5R 4F 3M', 'KM 4M 3S TR AR 7S 8M 9R 2S AS 3R 5S 6F JM', 445, 116),
            ('AM QF TM TR 9M 8M 8F 4R', 'KR 3F AS 9R 7S 6R JR 7F 4S AF 7M QR JF 9F', 354, 202),
            ('AM KR KS 8F 5R 4M 3F 2S', '5F KF 8R KM 7F 7M QS TM JF 9M JR 6S TS 7R', 436, 233),
            ('QM JM JF 9R 9F 7R 5R 5S', 'AM JR 9M 3R 4S TS 4R 3S 5M 2S KF 2R 6F AF', 357, 39),
            ('AS QS QF 6M 6F 5R 5F 2F', '3M 6S 3S AR 9M 7F 8R JM TS 7R 2S 9R 5S 4S', 382, 135),
            ('AS QR 8M 6R 5R 4S 4F 3F', 'JF 2S 6S 5S AM QF 6F 4M 7M 9R 9F 8R 8S 7R', 375, 155),
        )
        for cards, pool, need, expected in cases:
            st = dict(knowers=[_knower('血亲之冠')], levels={'同族': [65, 9], '成对': [45, 4]})
            scorer = precision_core.CompiledScorer(st)
            hand = precision_core.encode_cards(cards.split())
            roots = precision_core.solve_root_moves(hand, scorer, True, 1)
            result = precision_exact.exact_last_redraw(hand, roots, precision_core.encode_cards(pool.split()),
                                                       14, need, scorer, random.Random(0))
            self.assertEqual((result.mask, result.nodes, result.proof_status), (expected, 218, 'EXACT'))

    def test_four_card_cycle_and_real_discard_cost(self):
        hand = precision_core.encode_cards('AM AR KM KS 8M 6M 5F 2S'.split())
        deck = list(precision_core.encode_cards('3M 4S 7R JS'.split()))
        for bonus, d, need, expected in (('', 0, 1201, (1, 0, 0)), ('节俭', 3, 1201, (1, 1, 2)),
                                         ('穷途之冠', 2, 1901, (1, 0, 2))):
            ks = [_knower('血亲之冠')] + ([_knower(bonus)] if bonus else [])
            levels = {'同族': [80, 12]}
            if bonus:
                levels['成对'] = [45, 4]
            scorer = precision_core.CompiledScorer(dict(knowers=ks, levels=levels))
            if not bonus:
                self.assertEqual(precision_core.solve_root_moves(hand, scorer, False, d)[0].size, 4)
            result = precision_play.rollout_from_state(hand, deck, 2, d, need, scorer, ())
            self.assertEqual(result[:3], expected)

    def test_disjoint_depth_three_four_and_true_last_play(self):
        hand = precision_core.encode_cards('AM KR 9S 6F'.split())
        scorer = precision_core.CompiledScorer(dict(knowers=[_knower('最后一战')]))
        roots = precision_core.solve_root_moves(hand, scorer, False, 0)
        for plays, need in ((3, 101), (4, 117)):
            dec = precision_exact.certified_multi_play_finish(hand, roots, need, plays, 0, scorer, (), 0)
            self.assertEqual(dec.mode, f'multi_play_finish_{plays}')
            self.assertFalse(dec.mask & 1)
        self.assertIsNone(precision_exact.certified_multi_play_finish(hand, roots, 119, 4, 0, scorer, (), 0))
        self.assertIsNone(precision_exact.certified_multi_play_finish(hand, roots, 110, 4, 0, scorer, (), 0,
                                                                     max_nodes=1))

    def test_bank_win_even_with_zero_income_or_capped_interest(self):
        st = dict(plays=2, disc=0, pile=0, knowers=[_knower('双射之冠')], levels={}, cur_round='6/14')
        for role, money in ((4, 24), (1, 25)):
            for need in (341, 350):
                stats = {}
                action, indices, result = precision_play.choose(
                    'AM AR 2S 2F'.split(), dict(st, role=role, money=money), need, stats=stats)
                self.assertEqual(stats['precision_mode'], 'one_play_win')
                self.assertEqual((action, indices), ('play', [1, 2]))
                self.assertGreaterEqual(result['分数'], need)
        s = vine_plan.Strategy()
        s.policy, s.pile = vine_plan.PRECISION_POLICY, 0
        self.assertEqual(s.decide(['??', 'aR'], 1, 2, 10, {})[:2], ('play', (1,)))

    def test_click_cost_and_growth_horizon(self):
        hand = 'AM AR KM QM JM 8M 6F 2F'.split()
        st = dict(plays=3, disc=2, levels={}, knowers=[], cur_round='6/14')
        for target, size in ((21, 1), (90, 2)):
            action, idx, result = precision_play.choose(hand, st, target)
            self.assertEqual((action, len(idx)), ('play', size))
            self.assertGreaterEqual(result['分数'], target)
        st['knowers'] = [_knower('双射之冠')]
        self.assertEqual(len(precision_play.choose(hand, st, 21)[1]), 2)
        st['cur_round'] = '13/14'
        self.assertEqual(len(precision_play.choose(hand, st, 21)[1]), 1)
        credit = precision_play._time_credit
        self.assertGreater(credit(1, 0, 10, 0, 0, 0), credit(0, 1, 2, 0, 0, 0))
        self.assertAlmostEqual(credit(1, 1, 5, 0, 0, 0) - credit(1, 0, 10, 0, 0, 0), 5.15)
        self.assertEqual(precision_core.economy_for_role(4), precision_core.EconomyRules(1, 1, False, 0))

    def test_redraw_before_two_plays_requires_a_proof_and_supports_guaranteed_backup(self):
        hand = 'AM AR KM KR 7M 6F 4M 2F'.split()
        st = dict(plays=2, disc=1, pile=1, levels={}, knowers=[_knower('血亲之冠')])
        for unseen, action in (
            (['3M'], 'discard'),
            (['3M', '3S'], 'discard'),
            (['3M', '3S', '3F', '3R', '4S'], 'play'),
        ):
            st['seen'] = [c for c in precision_core.CARD_STR if c not in hand and c not in unseen]
            stats = {}
            actual, idx, _ = precision_play.choose(hand, st, 190, stats=stats)
            self.assertEqual((actual, stats['proof_status']), (action, 'CERTIFIED'))
            if actual == 'discard':
                self.assertEqual(len(idx), 1)
                self.assertNotEqual(hand[idx[0] - 1][1], 'M')
        # Astra #4 Kulati 11,480-branch counterexample: 21M + 21F in 42-card pile; discard 3 Feathers keeping AA+KK backup.
        kulati_hand = 'AM AM KM KM QF QF 7F 4F'.split()
        seen = ['2M', '2F']
        kst = dict(plays=2, disc=3, pile=42, role=6, suits='MF', copies=2,
                   seen=seen, levels={}, knowers=[], cur_round='2/14')
        stats = {}
        actual, idx, _ = precision_play.choose(kulati_hand, kst, 191, stats=stats)
        self.assertEqual((actual, stats['precision_mode'], stats['proof_status']),
                         ('discard', 'certified_redraw', 'CERTIFIED'))
        self.assertEqual(idx, [6, 7, 8])
        # Final round ignores economically irrelevant balance in RNG seed AND allows certified_redraw with active growth.
        st_fin = dict(plays=3, disc=1, levels={'同族': [65, 9]}, knowers=[_knower('血亲之冠')], cur_round='14/14')
        r_a = precision_play.choose('AM KR QS JF 9S 7R 5M 2F'.split(), dict(st_fin, money=0), 1800)
        r_b = precision_play.choose('AM KR QS JF 9S 7R 5M 2F'.split(), dict(st_fin, money=99), 1800)
        self.assertEqual((r_a[0], r_a[1]), (r_b[0], r_b[1]))
        # Unknown round (cur_round=None) must NOT treat active growth as final_round=True.
        kst_grow = dict(kst, knowers=[_knower('饱和集')], cur_round=None)
        stats_unk = {}
        act_unk, _, _ = precision_play.choose(kulati_hand, kst_grow, 191, stats=stats_unk)
        self.assertEqual((act_unk, stats_unk['precision_mode']), ('play', 'multi_play_finish_2'))
        # Confirmed final round (14/14) DOES allow certified_redraw even with active growth.
        kst_fin = dict(kst, knowers=[_knower('饱和集')], cur_round='14/14')
        stats_fin = {}
        act_fin, idx_fin, _ = precision_play.choose(kulati_hand, kst_fin, 191, stats=stats_fin)
        self.assertEqual((act_fin, stats_fin['precision_mode'], stats_fin['proof_status'], idx_fin),
                         ('discard', 'certified_redraw', 'CERTIFIED', [6, 7, 8]))
        # P2-05: explicit deadline_ms=0 skips optional certified_redraw and keeps the certified play.
        stats_dl = {}
        act_dl, _, _ = precision_play.choose(kulati_hand, kst_fin, 191, stats=stats_dl, deadline_ms=0)
        self.assertEqual((act_dl, stats_dl['precision_mode'], stats_dl['deadline_hit']),
                         ('play', 'multi_play_finish_2', True))
        # P2-04: malformed numeric round strings must not be accepted as final_round.
        for bad_round in ('1_4/14', '+8/8', '14/+14', '0/14', '15/14', 'abc', None, 14):
            self.assertEqual(precision_core.parse_round(bad_round), (None, None, 0))
        stats_bad = {}
        act_bad, _, _ = precision_play.choose(kulati_hand, dict(kst, knowers=[_knower('饱和集')], cur_round='1_4/14'),
                                              191, stats=stats_bad)
        self.assertEqual((act_bad, stats_bad['precision_mode']), ('play', 'multi_play_finish_2'))

    def test_large_hand_certified_backup_redraw_never_drops_proven_win(self):
        # Stage 3 P1-01 regression: 11-card Erge+特权 final-round counterexample with 孤行之冠.
        # Sequential Strategy.decide() + receipt() replay MUST realize the certified win (>= 1930).
        ui_suit = {'M': 'Y', 'R': 'R', 'S': 'B', 'F': 'G'}
        hand = 'AM QF JS 8S 7M 7F 5M 5S 5F 3F 2M'.split()
        seen = '8F AF JR KF'.split()
        prefix = '8M 6S 2S 6M TS 9S 3S 2R'.split()
        rest = [c for c in precision_core.CARD_STR if c not in hand and c not in seen and c not in prefix]
        pile = prefix + rest
        self.assertEqual(len(hand) + len(seen) + len(pile), 52)
        s = vine_plan.Strategy()
        s.policy = vine_plan.PRECISION_POLICY
        s.role = 5
        s.round = '12/12'
        s.money = 12
        s.target = 1930
        s.seen = list(seen)
        s.knowers = [_knower('孤行之冠'), _knower('首秀'), _knower('加冕'), _knower('特权')]
        levels = {}
        plays, disc, total = 2, 1, 0
        while plays > 0 and total < 1930:
            s.pile = len(pile)
            ui_hand = [c[0].lower() + ui_suit[c[1]] for c in hand]
            action, chosen, _, _ = s.decide(ui_hand, disc, plays, max(1, 1930 - total), levels)
            picked = [hand[i] for i in chosen]
            hdict = dict(cards=ui_hand, action=action, choice=chosen, plays=plays, discards=disc)
            if action == 'play':
                ev = advise.evaluate(picked, dict(knowers=s.knowers, levels=levels, enhanced=True,
                                                  last_play=(plays == 1)), discards=disc)
                total += ev['分数']
                s.receipt(hdict, levels)
                plays -= 1
            else:
                s.receipt(hdict, levels)
                disc -= 1
            chosen_set = set(chosen)
            kept = [c for i, c in enumerate(hand) if i not in chosen_set]
            draw_n = min(len(chosen), len(pile))
            hand = sorted(kept + pile[:draw_n], key=strategy.order)
            pile = pile[draw_n:]
        self.assertGreaterEqual(total, 1930)

    def test_cached_trajectory_preserves_slot_order_levels_and_draw_order(self):
        hand = precision_core.encode_cards('AM AR KR 9M 8M 7M 5S 3F'.split())
        deck = list(precision_core.encode_cards('2M 2R 9S 4S 7R TF'.split()))
        for names in (['节俭', '双射之冠'], ['最后一战', '双射之冠'], ['双射之冠', '最后一战']):
            for pair in ([45, 4], [60, 6]):
                scorer = precision_core.CompiledScorer(dict(knowers=[_knower(n) for n in names],
                                                           levels={'成对': pair}))
                for draw in (deck, deck[::-1], deck):
                    args = (hand, draw, 2, 1, 1700, scorer, scorer.slot_growth_weights())
                    expected = precision_play._rollout(*args, (), None)[:5]
                    self.assertEqual(precision_play.rollout_from_state(*args), expected)

    def test_crn_cache_is_local_to_one_deck_without_changing_results(self):
        cards = 'AM KR 9S 8F 7S 5R 4M 2F'.split()
        afu = dict(plays=3, disc=3, knowers=[], levels={}, role=2, cur_round='4/14', money=25, pile=44)
        rose = dict(afu, plays=4, role=1, cur_round='12/14', knowers=[_knower('双射之冠'), _knower('最后一战')])
        for st, need in ((afu, 1501), (rose, 20001)):
            with self.subTest(role=st['role']):
                # Keep one identical proposal profile across all decks as the reference.
                shared = precision_core.CompiledScorer(st)
                shared.proposal_cache = {}

                def reuse(hand, scorer):
                    return precision_moves.proposal_data(hand, shared)

                expected_stats, stats = {}, {}
                with patch.object(precision_play, 'proposal_data', reuse):
                    expected = precision_play.choose(cards, st, need, stats=expected_stats)

                local = precision_core.CompiledScorer(st)
                sizes = []

                class DeckRandom(random.Random):
                    def sample(self, population, k):
                        sizes.append(len(local.proposal_cache))
                        return super().sample(population, k)

                with patch.object(precision_play, 'CompiledScorer', return_value=local), \
                        patch.object(precision_play.random, 'Random', DeckRandom):
                    actual = precision_play.choose(cards, st, need, stats=stats)
                self.assertEqual((actual, stats), (expected, expected_stats))
                self.assertEqual(stats['precision_mode'], 'crn_halving')
                self.assertEqual(sizes, [0] * stats['sample_count'])
                # Only two finalists remain, each taking at most one proposal per follow-up.
                bound = 2 * (st['plays'] + st['disc'] - 1)
                self.assertTrue(0 < len(local.proposal_cache) <= bound < len(shared.proposal_cache))

    def test_paired_holdout_and_deadline(self):
        self.assertEqual(precision_play.paired_pvalue(5, 0), 1 / 32)
        self.assertEqual(precision_play.paired_pvalue(130, 0), 2 ** -130)
        st = dict(plays=3, disc=1, knowers=[], levels={})
        for limit, hit in ((0, True), (5000, False)):
            stats = {}
            precision_play.choose('AM KR 9S 8F 7S 5R 4M 2F'.split(), st, 1000, stats=stats, deadline_ms=limit)
            self.assertEqual(stats['deadline_hit'], hit)
            self.assertLessEqual(stats['paired_b'] + stats['paired_c'], stats['validation_samples'])
            if hit:
                self.assertIsNone(stats['paired_pvalue'])
                self.assertEqual(stats['validation_samples'], 0)
            else:
                self.assertEqual(stats['paired_pvalue'], precision_play.paired_pvalue(
                    stats['paired_b'], stats['paired_c']))
                self.assertTrue(0 < stats['validation_samples'] < stats['sample_count'])


class PrecisionShopSpeedTest(unittest.TestCase):
    def setUp(self):
        self.st = dict(knowers=[], levels={}, slots=5)
        self.pair = [dict(name='双射之冠', desc='打出的传闻包含成对类型+8可信度', price=5),
                     dict(name='孪生之冠', desc='成对时增加传闻', price=5)]

    def test_seconds_and_prefix_reuse(self):
        shop = precision_shop.PrecisionShop(self.st, 10, 13, 14, role=1)
        item = [dict(name='琥珀拉格', price=3, desc='提升成对等级')]
        cand, = shop.candidates(item)

        def play(hand, deck, p, d, need, scorer, weights):
            fast = scorer.base_blue != precision_core.CompiledScorer(self.st).base_blue
            return 1, p - (1 if fast else 2), d - (0 if fast else 1), (), need

        with patch.object(precision_shop, 'rollout_from_state', side_effect=play) as roll:
            shop.evaluate_loadout(self.st, 3)
            base = shop.evaluate_loadout(self.st, 8)[0]
            self.assertEqual(roll.call_count, 8)
            again = precision_shop.PrecisionShop(self.st, 10, 13, 14, role=1)
            again.evaluate_loadout(self.st, 3)
            self.assertEqual(roll.call_count, 8)
            again.should_refresh(4, 0)
            self.assertEqual(roll.call_count, 12)
            gain = shop.evaluate_loadout(cand.state, 8)[0] - base
            self.assertAlmostEqual(gain, 13.56 + 5.31)
            self.assertAlmostEqual(shop._net_gain(cand, item, gain), gain - 5.1)

    def test_refresh_respects_survival_speed_and_budget(self):
        shop = precision_shop.PrecisionShop(self.st, 10, 5, 14, role=1)
        self.assertTrue(shop.should_refresh(4, 0))
        self.assertEqual(shop.choose([], allow_refresh=True, refreshes=1, refresh_price=5).kind, 'reroll')
        self.assertEqual(shop.choose([]).kind, 'leave')
        for price, count in [(5, 0), (3, 0), (4.0, 0), (4, True), (5, 2)]:
            self.assertFalse(shop.should_refresh(price, count))
        self.assertFalse(precision_shop.PrecisionShop(self.st, 7, 5, 14).should_refresh(5, 1))
        rich = precision_shop.PrecisionShop(self.st, 50, 10, 14, role=1)
        with patch.object(precision_shop, 'rollout_from_state', return_value=(1, 3, 3, (), 50000)):
            self.assertFalse(rich.should_refresh(4, 0))
            self.assertEqual(rich.choose(self.pair, allow_refresh=True).kind, 'leave')
        # P2-03: explicit refresh_price=None is treated as unknown price (rejects reroll),
        # while omitting refresh_price keeps default 4 + refreshes derivation.
        self.assertEqual(shop.choose([], allow_refresh=True, refreshes=0).kind, 'reroll')
        self.assertEqual(shop.choose([], allow_refresh=True, refreshes=0, refresh_price=None).kind, 'leave')

    def test_one_shot_does_not_skip_income_offer_and_handles_unhashable_or_swapped_rollout(self):
        # P2-01 regression: 白银生长 (+恐惧) yields positive net gain even when all 8 paths survive with low extra.
        joy_st = dict(
            slots=5, levels={},
            knowers=[
                _knower('节俭', joy=1.5),
                _knower('双射之冠', red=8, joy=1.5),
                _knower('苦修', mult=1.6, joy=1.5),
            ],
        )
        silver = [dict(name='白银生长', price=6, desc='回合结束时获得4则秘密线索 恐惧：+50传闻')]
        plan = precision_shop.PrecisionShop(joy_st, 14, 3, 14, role=1).choose(silver)
        self.assertEqual((plan.kind, plan.slot), ('buy', 0))

        # P2-02 regression: unhashable callable works without TypeError, and swapping provider resets instance caches.
        class UnhashableRollout:
            __hash__ = None

            def __init__(self, plays_left):
                self.plays_left = plays_left
                self.calls = 0

            def __call__(self, hand, deck, p, d, need, scorer, weights):
                self.calls += 1
                return 1, self.plays_left, d, (), need

        shop = precision_shop.PrecisionShop(self.st, 10, 13, 14, role=1)
        u_fast = UnhashableRollout(3)
        u_slow = UnhashableRollout(1)
        with patch.object(precision_shop, 'rollout_from_state', u_fast):
            v_fast = shop.evaluate_loadout(self.st, 3)[0]
        with patch.object(precision_shop, 'rollout_from_state', u_slow):
            v_slow = shop.evaluate_loadout(self.st, 3)[0]
        self.assertGreater(u_fast.calls, 0)
        self.assertGreater(u_slow.calls, 0)
        self.assertGreater(v_fast, v_slow)

    def test_strategy_should_refresh_routes_precision_policy_dynamically(self):
        s = vine_plan.Strategy()
        s.policy = vine_plan.PRECISION_POLICY
        s.role = 1
        s.round = '5/14'
        self.assertTrue(s.should_refresh(10, 4, 0))
        # P2-05: invalid types return False instead of raising TypeError
        for bad_m, bad_p, bad_c in ((None, 4, 0), (11, None, 0), (11, 4, None), (True, 4, 0), (11, True, 0)):
            self.assertFalse(s.should_refresh(bad_m, bad_p, bad_c))
        s.hold = True
        self.assertFalse(s.should_refresh(30, 4, 0))
        s.hold = False
        # P2-02: full stock with partially verified knowers must not fabricate free slots; abnormal stock rejected
        s.knowers = [_knower('最后一战'), _knower('双子之冠')]
        s.stock = (5, 5)
        self.assertEqual(s._precision_slots(), 2)
        self.assertFalse(s.should_refresh(10, 4, 0))
        s.stock = (6, 5)
        self.assertIsNone(s._precision_slots())
        self.assertFalse(s.should_refresh(30, 4, 0))
        # P2-03 & P2-B: default allow_sale=False blocks sale-dependent full-slot refresh;
        # even with allow_sale=True, incomplete round_shape or stock/knowers mismatch blocks sale credit.
        s.stock = None
        s.round_shape = None
        s.knowers = [_knower(n, paid=6, fated=False, description='已核验知情者')
                     for n in ('奇数至上', '最后一战', '双子之冠', '二进之冠', '首秀')]
        self.assertFalse(s.should_refresh(10, 4, 0))
        self.assertFalse(s.should_refresh(10, 4, 0, allow_sale=True))
        s.round_shape = (8, 4, 3)
        self.assertTrue(s.should_refresh(10, 4, 0, allow_sale=True))
        s.knowers = s.knowers[:3]
        s.stock = (5, 5)
        self.assertFalse(s.should_refresh(10, 4, 0, allow_sale=True))
        s.stock = None
        with patch.object(precision_shop, 'rollout_from_state', return_value=(1, 3, 3, (), 50000)):
            self.assertFalse(s.should_refresh(50, 4, 0, allow_sale=True))

    def test_stage3_p1_swap_confirmation_and_immutable_cache_regressions(self):
        # P1-01: loss in screening decks (0..2) cannot pass when confirmation slice (3..35) is tied 18-18.
        held = _knower('节俭', paid=6, description='根据剩余次数增加传闻', fated=False)
        shop = precision_shop.PrecisionShop(dict(knowers=[held], levels={}, slots=1), 5, 3, 14, role=1)

        def simulate_screen_bias(st, start, stop):
            swap = st['knowers'][0]['name'] == '双射之冠'
            out = []
            for i in range(start, stop):
                won = (i in (1, 2) or 3 <= i <= 20) if swap else (i == 0 or 3 <= i <= 20)
                out.append(precision_shop._Path(loss=10 if swap else 60, survived=False, won=won))
            return out

        with patch.object(shop, '_simulate', side_effect=simulate_screen_bias):
            self.assertEqual(shop.choose(self.pair[:1]).kind, 'leave')

        # P1-01 residual: zero survivors on confirmation slice (3..35) must reject swap even if before_all == after_all == {0}.
        ks_zero = [
            _knower('安可', paid=6, fated=False, description='人物再触发'),
            _knower('同盟', paid=6, fated=False, description='花色合并'),
            _knower('血蔷之冠', paid=6, fated=False, description='蔷薇加分'),
            _knower('二进之冠', paid=18, fated=False, description='双发加分'),
            _knower('霜雪之冠', paid=6, fated=False, description='雪花加分'),
        ]
        shop_zero = precision_shop.PrecisionShop(dict(knowers=ks_zero, levels={}, slots=5), 14, 9, 14, role=1)
        silver = [dict(name='白银生长', desc='回合结束时获得4则秘密线索', price=4)]
        self.assertEqual(shop_zero.choose(silver, allow_sale=True).kind, 'leave')

        # P1-02: two-card synergy cannot approve a swap whose first step fails standalone confirmation.
        ks = [
            _knower('偶数至上', paid=6, fated=False, description='偶数加分'),
            _knower('孪生之冠', paid=6, fated=True, description='成对加分'),
            _knower('亲与爱', paid=6, fated=True, description='同族加分'),
            _knower('奇数至上', paid=6, fated=True, description='奇数加分'),
            _knower('二进之冠', paid=6, fated=True, description='双发加分'),
        ]
        st_full = dict(knowers=ks, levels={}, slots=5)
        shop_full = precision_shop.PrecisionShop(st_full, 15, 9, 14, role=1)
        items = [
            dict(name='同盟', desc='月牙与蔷薇视为同一花色，雪花与羽毛视为同一花色', price=6),
            dict(name='同心拉格', desc='提升同族等级,+15传闻+3可信度', price=3),
        ]
        self.assertEqual(shop_full.choose([items[0]], allow_sale=True).kind, 'leave')
        self.assertEqual(shop_full.choose(items, allow_sale=True).kind, 'leave')

        # P2-01: cached _Scenario paths and decks are immutable across shop instances.
        s1 = precision_shop.PrecisionShop(self.st, 10, 5, 14, role=1)
        s2 = precision_shop.PrecisionShop(self.st, 10, 5, 14, role=1)
        p1 = s1._samples(self.st, 3)[0]
        with self.assertRaises(AttributeError):
            p1.loss = 999.0
        self.assertIsInstance(s1._scenario._get_decks(3, 101), tuple)
        self.assertIsInstance(s1._scenario._get_decks(3, 101)[0], tuple)
        self.assertEqual(s1._samples(self.st, 3)[0].loss, s2._samples(self.st, 3)[0].loss)

    def test_interest_steps_cap_and_role_four(self):
        def penalty(m, role):
            shop = precision_shop.PrecisionShop(self.st, m, 5, 14, role=role)
            return shop._economic_penalty(4, False) / shop._coin_value()

        self.assertGreater(penalty(20, 1), penalty(24, 1))
        self.assertAlmostEqual(penalty(30, 1), 4)
        self.assertEqual(penalty(20, 4), penalty(24, 4))

    def test_synergy_uses_distinct_affordable_slots_then_replans(self):
        shop = precision_shop.PrecisionShop(self.st, 10, 3, 14, role=1)
        plan = shop.choose(self.pair)
        self.assertEqual(plan.kind, 'buy')
        self.assertIn('+', plan.reason)
        first = list(shop.candidates(self.pair))[plan.slot]
        follow = precision_shop.PrecisionShop(first.state, 5, 3, 14, role=1)
        self.assertEqual(follow.choose([self.pair[1 - plan.slot]]).kind, 'buy')
        poor = precision_shop.PrecisionShop(self.st, 9, 3, 14, role=1)
        self.assertNotIn('+', poor.choose(self.pair).reason)
        self.assertEqual(self.st['knowers'], [])

    def test_paired_rescues_can_outweigh_one_loss(self):
        held = _knower('节俭', paid=6, description='根据剩余次数增加传闻', fated=False)
        shop = precision_shop.PrecisionShop(dict(knowers=[held], levels={}, slots=1), 5, 3, 14, role=1)

        def simulate(st, start, stop):
            swap = st['knowers'][0]['name'] == '双射之冠'
            return [precision_shop._Path(loss=10 if swap else 60, survived=False,
                                         won=i != 4 if swap else i < 20) for i in range(start, stop)]

        with patch.object(shop, '_simulate', side_effect=simulate):
            plan = shop.choose(self.pair[:1])
            self.assertEqual((plan.kind, plan.sell_index, plan.refund), ('swap', 0, 3))
            self.assertAlmostEqual(plan.gain, 50 - 9.6 - shop._economic_penalty(2, False))
            self.assertEqual(shop.choose(self.pair[:1], allow_sale=False).kind, 'leave')
        for changes in (dict(fated=True), dict(fated=None), dict(sellable=False),
                        dict(description=''), dict(name='未知'), dict(name='特权')):
            self.assertIsNone(precision_shop.refund_for(dict(held, **changes)))


class PrecisionEarlyShopTest(unittest.TestCase):
    def setUp(self):
        self.st = dict(knowers=[], levels={}, slots=6)

    def test_afu_r2_first_refresh_insures_the_r4_cliff(self):
        shop = precision_shop.PrecisionShop(self.st, 14, 2, 14, role=2, cur_target=225)
        original = deepcopy(shop.st)
        scenario = shop._scenario
        paths = shop._samples(shop.st, 12)
        self.assertTrue(all(p.won and not p.survived for p in paths))
        self.assertAlmostEqual(shop._refresh_gain(4, 0, False), 3.8079490991354055)
        self.assertIs(shop.should_refresh(4, 0), True)
        self.assertAlmostEqual(shop._refresh_gain(5, 1, False), -8.6193953797)
        self.assertIs(shop.should_refresh(5, 1), False)
        self.assertEqual(shop.choose([], allow_refresh=False).kind, 'leave')
        self.assertEqual(shop.choose([], allow_refresh=True).kind, 'reroll')
        self.assertIs(shop._scenario, scenario)
        self.assertEqual(shop._samples(shop.st, 12), paths)
        self.assertEqual(shop.st, original)
        for money, expected in ((10, False), (11, True)):
            shop = precision_shop.PrecisionShop(self.st, money, 2, 14, role=2)
            self.assertIs(shop.should_refresh(4, 0), expected)
        for price, count in ((4, False), (4, True), (4, 2), (5, 0), (3, 0), (True, 0), (None, 0)):
            self.assertEqual(shop._refresh_gain(price, count, False), 0.0)

    def test_cliff_probe_preserves_baseline_outside_naked_afu_r2(self):
        # Refresh gains at 8884965, including builds which already want to refresh.
        cases = (
            (2, 2, 14, dict(knowers=[_knower('饱和集')]), 6.4115134331),
            (2, 2, 14, dict(levels={'双发': [60, 4]}), -7.6649208395),
            (2, 2, 14, dict(max_plays=4), -4.2516712580),
            (2, 2, 8, {}, 21.3053543374),
            (2, 1, 14, {}, -2.6289271493),
            (2, 3, 14, {}, 30.9557714938),
            (1, 2, 14, {}, -2.8473664384),
            (1, 2, 14, dict(max_plays=3), -3.5186622359),
            (3, 2, 14, {}, -.4037197029),
            (4, 2, 14, {}, 1.5855395426),
            (5, 2, 14, {}, 1.3663860444),
            (6, 2, 14, {}, -2.1002332422),
        )
        for role, rnd, total, changes, expected in cases:
            with self.subTest(role=role, rnd=rnd, total=total, changes=changes):
                shop = precision_shop.PrecisionShop(dict(self.st, **changes), 14, rnd, total, role=role)
                self.assertAlmostEqual(shop._refresh_gain(4, 0, False), expected)

    def test_cliff_probe_requires_native_rollout_and_a_threefold_jump(self):
        class UnhashableRollout:
            __hash__ = None

            def __call__(self, hand, deck, p, d, need, scorer, weights):
                return int(need < 500), 1, d, (), min(need, 500)

        shop = precision_shop.PrecisionShop(self.st, 14, 2, 14, role=2)
        with patch.object(precision_shop, 'rollout_from_state', UnhashableRollout()):
            self.assertAlmostEqual(shop._refresh_gain(4, 0, False), -5.4188770285)
        for targets, gain in (((300,), -7.6441503646), ((300, 899), -4.3455509058), ((300, 900), .2770056671)):
            with patch.object(precision_shop, 'project_targets', return_value=targets):
                shop = precision_shop.PrecisionShop(self.st, 14, 2, 14, role=2)
                self.assertAlmostEqual(shop._refresh_gain(4, 0, False), gain)

    def test_afu_fallback_checks_remaining_singles_once_in_rank_order(self):
        cases = (
            (1, 11, [('烟熏拉格', 3), ('孤独拉格', 3), ('偶合之冠', 4), ('镜中之冠', 6)],
             [3, 2, 0, 1], '偶合之冠', 13.5125),
            (2, 19, [('四彩拉格', 3), ('饱和集', 5), ('最后一战', 6), ('辐射', 5)],
             [1, 0, 3, 2], '饱和集', 1.9762),
            (3, 25, [('三花拉格', 3), ('苦修', 7), ('奇数至上', 4), ('流淌之冠', 6)],
             [0, 1, 2, 3], '流淌之冠', 16.0805),
        )
        for rnd, money, rows, order, name, gain in cases:
            with self.subTest(rnd=rnd):
                shop = precision_shop.PrecisionShop(self.st, money, rnd, 14, role=2)
                items = [dict(name=n, price=p, desc=market.EFFECTS.get(n, '')) for n, p in rows]
                with patch.object(shop, '_confirm', wraps=shop._confirm) as confirm:
                    plan = shop.choose(items, allow_sale=False, allow_refresh=True)
                singles = [a.slot for (a, b, *_), _ in confirm.call_args_list if b is None]
                self.assertEqual(singles, order)
                self.assertEqual((plan.kind, items[plan.slot]['name'], plan.gain), ('buy', name, gain))

    def test_rejected_pair_still_allows_each_single_and_checks_deadline(self):
        shop = precision_shop.PrecisionShop(dict(self.st, slots=6), 19, 2, 14, role=2)
        items = [dict(name=n, price=p, desc=market.EFFECTS.get(n, '')) for n, p in (
            ('完美拉格', 3), ('上流阶层', 6), ('同乐之冠', 5), ('同心拉格', 3))]
        with patch.object(shop, '_confirm', return_value=None) as confirm:
            self.assertEqual(shop.choose(items).kind, 'leave')
        calls = [(a.slot, b and b.slot) for (a, b, *_), _ in confirm.call_args_list]
        singles = [slot for slot, second in calls if second is None]
        self.assertEqual(sorted(singles), [0, 1, 2, 3])
        self.assertEqual(len(singles), 4)

        # Expire just after the first fallback single, before checking the next one.
        with patch.object(shop, '_confirm', return_value=None) as confirm, \
                patch.object(precision_shop.time, 'perf_counter', side_effect=lambda: float(confirm.call_count >= 2)):
            self.assertEqual(shop.choose(items, deadline_ms=10).reason, 'deadline_hit')
            self.assertEqual(confirm.call_count, 2)

    def test_primary_buy_skips_fallback_and_deadline_prevents_confirmation(self):
        shop = precision_shop.PrecisionShop(self.st, 11, 1, 14, role=2)
        items = [dict(name=n, price=p, desc=market.EFFECTS.get(n, '')) for n, p in (
            ('双料拉格', 3), ('孤独拉格', 3), ('偶合之冠', 4), ('镜中之冠', 6))]
        with patch.object(shop, '_confirm', wraps=shop._confirm) as confirm:
            self.assertEqual(shop.choose(items, deadline_ms=0).reason, 'deadline_hit')
            confirm.assert_not_called()
            plan = shop.choose(items)
        self.assertEqual((plan.kind, plan.slot, plan.gain), ('buy', 0, 21.6408))
        self.assertEqual([(a.slot, b) for (a, b, *_), _ in confirm.call_args_list], [(0, None), (3, None)])

    def test_rejected_primaries_do_not_extend_search_outside_empty_early_shops(self):
        items = [dict(name=n, price=p) for n, p in (
            ('四彩拉格', 3), ('饱和集', 5), ('最后一战', 6), ('辐射', 5))]
        for role, rnd, total, changes, slots in (
            (2, 2, 14, dict(knowers=[_knower('节俭')]), [1]),
            (2, 2, 14, dict(levels={'双发': [60, 4]}), [1]),
            (2, 4, 14, {}, [1, 0]),
            (2, 0, 14, {}, []),
            (2, -1, 14, {}, [1]),
            (2, 2, 8, {}, [1, 2]),
            (1, 2, 14, dict(slots=5), [1]),
            (2, 2, 14, dict(max_plays=4), [1]),
            (3, 2, 14, dict(slots=5, max_plays=3), [0]),
            (6, 2, 14, dict(slots=5, max_plays=3), [1]),
        ):
            with self.subTest(role=role, rnd=rnd, total=total, changes=changes):
                shop = precision_shop.PrecisionShop(dict(self.st, **changes), 19, rnd, total, role=role)
                with patch.object(shop, '_confirm', return_value=None) as confirm:
                    self.assertEqual(shop.choose(items).kind, 'leave')
                self.assertEqual([call.args[0].slot for call in confirm.call_args_list], slots)

    def test_shop_rejects_bool_parameters_and_preserves_cross_instance_determinism(self):
        for kw in (
            dict(money=True, round_no=1, total_rounds=14, role=2),
            dict(money=14, round_no=True, total_rounds=14, role=2),
            dict(money=14, round_no=1, total_rounds=True, role=2),
            dict(money=14, round_no=1, total_rounds=14, role=True),
        ):
            with self.subTest(kw=kw), self.assertRaises(TypeError):
                precision_shop.PrecisionShop(
                    self.st, kw['money'], kw['round_no'], kw['total_rounds'], role=kw['role'],
                )
        items = [dict(name='饱和集', price=4, desc='')]
        # Exact P1-02 & P2-01 regressions: round_no=0 stays leave; bool round raises and never pollutes cache.
        self.assertEqual(precision_shop.PrecisionShop(self.st, 14, 0, 14, role=2).choose(items).kind, 'leave')
        first = precision_shop.PrecisionShop(self.st, 14, 1, 14, role=2).choose(items)
        with self.assertRaises(TypeError):
            precision_shop.PrecisionShop(self.st, 14, True, 14, role=2)
        second = precision_shop.PrecisionShop(self.st, 14, 1, 14, role=2).choose(items)
        self.assertEqual(first, second)
        self.assertEqual(first.kind, 'leave')
        # Exact P1-01 regression: resumed 4-play roles observing plays=3 stay identical to baseline.
        self.assertEqual(
            precision_shop.PrecisionShop(dict(self.st, slots=5, max_plays=3), 14, 2, 14, role=3).choose(items).kind,
            'leave',
        )
        kulati_items = [dict(name='血亲之冠', price=4, desc='')]
        self.assertEqual(
            precision_shop.PrecisionShop(dict(self.st, slots=5, max_plays=3), 14, 2, 14, role=6).choose(kulati_items).kind,
            'leave',
        )


class PrecisionShopCostTest(unittest.TestCase):
    def setUp(self):
        self.st = dict(knowers=[], levels={}, slots=5)

    def test_click_cost_matches_native_rollout_and_keeps_five_field_api(self):
        shop = precision_shop.PrecisionShop(self.st, 12, 7, 8, role=2, cur_target=150)
        scorer = precision_core.CompiledScorer(self.st)
        paths = shop._samples(self.st, 8)
        seen = set()
        for deck, path in zip(shop._get_decks(8, 101), paths):
            args = (precision_core.sort_codes(deck[:8]), deck[8:], 3, 3, shop.targets[0] + 1, scorer, ())
            result = precision_play._rollout(*args, (), None, growth_credit=0)
            self.assertEqual(len(precision_shop.rollout_from_state(*args)), 5)
            won, p, d, _, _, clicks = result
            if won:
                seen.add((p, d, clicks))
                seconds = (3 - p) * 9.5 + (3 - d) * 1.65 + .70 * clicks
                self.assertAlmostEqual(path.loss, seconds - 10.2)
        self.assertTrue(any(d < 3 for _, d, _ in seen))
        self.assertGreater(len(seen), len({(p, d) for p, d, _ in seen}))

    def test_short_campaign_checks_each_target_and_preserves_growth_option(self):
        shop = precision_shop.PrecisionShop(self.st, 12, 1, 8, role=2)
        self.assertEqual([step for step, _ in shop._scenario._horizons()], list(range(7)))
        items = [dict(name='双射之冠', price=5)]
        cand, = shop.candidates(items)
        self.assertLess(shop._net_gain(cand, items, 0), 0)
        late = precision_shop.PrecisionShop(self.st, 12, 7, 8, role=2)
        self.assertAlmostEqual(late._net_gain(cand, items, 4.9), -.2)
        rich = precision_shop.PrecisionShop(self.st, 25, 2, 12, role=4)
        poor = precision_shop.PrecisionShop(self.st, 10, 2, 12, role=4)
        self.assertLess(rich._coin_value(), poor._coin_value())

    def test_reroll_draws_without_replacement_count_role_bans_and_budget(self):
        # Only one of three names is usable by Kulati. It can occur in
        # either of the first two slots or in the optional third.
        pool = {'节俭': 14, '霜雪之冠': 7, '孤行之冠': 15}
        with patch.object(market, 'WEIGHTS', pool):
            shop = precision_shop.PrecisionShop(self.st, 14, 4, 16, role=6)
            chance = shop._knower_chance(10, 5, False)
            self.assertAlmostEqual(chance, (.09 + .012 * 4) * 2.6 / 3)
            self.assertEqual(shop._knower_chance(3, 5, False), 0)
            self.assertLess(shop._knower_chance(6, 5, False), chance)
            self.assertEqual(shop._knower_chance(10, 0, False), 0)
        lauren = precision_shop.PrecisionShop(self.st, 14, 4, 14, role=3)
        with patch.object(market, 'WEIGHTS', dict.fromkeys(('加冕', '首秀', '安可', '上流阶层'), 1)):
            self.assertEqual(lauren._knower_chance(10, 5, False), 0)

    def test_swap_projection_uses_only_compatible_refund(self):
        held = [_knower('辐射', paid=4, fated=False, description='计分'),
                _knower('节俭', paid=18, fated=False, description='节俭')]
        shop = precision_shop.PrecisionShop(dict(self.st, knowers=held, slots=2), 10, 5, 14, role=1)
        with patch.object(market, 'WEIGHTS', {'二进之冠': 13}):
            # Selling 节俭 yields more cash but leaves the conflict in place.
            self.assertLess(shop._knower_chance(3, 0, True), shop._knower_chance(8, 0, True))
            held[0]['fated'] = True
            self.assertEqual(shop._knower_chance(8, 0, True), 0)

    def test_pairs_include_duplicate_lagers_and_growth_before_multiplier(self):
        items = [dict(name=n, price=p) for n, p in (
            ('苦修', 6), ('特权', 6), ('双射之冠', 5), ('琥珀拉格', 3), ('琥珀拉格', 3))]
        shop = precision_shop.PrecisionShop(self.st, 11, 3, 14, role=1)
        ranked = [(0, c) for c in shop.candidates(items)]
        pairs = list(shop._pairs(ranked, items))
        self.assertIn((2, 0), [(a.slot, b.slot) for a, b in pairs])
        self.assertTrue(all(a.slot != b.slot and a.cost + b.cost <= 11 for a, b in pairs))
        double, = [b for a, b in pairs if {a.slot, b.slot} == {3, 4}]
        blue, red = advise.BASE['成对']
        self.assertEqual(double.state['levels']['成对'], [blue + 30, red + 4])
        self.assertEqual(self.st['levels'], {})


class PrecisionShopTrajectoryTest(unittest.TestCase):
    def test_only_survivor_carries_its_growth_to_second_round(self):
        st = dict(knowers=[_knower('双射之冠'), _knower('苦修')], levels={}, slots=5)
        shop = precision_shop.PrecisionShop(st, 8, 12, 14, role=1)
        original = deepcopy(st)
        calls = []

        def play(hand, deck, p, d, need, scorer, weights):
            calls.append((need, scorer.post_ops[0][2], scorer.post_ops[1][3]))
            if len(calls) == 1:
                return 0, 0, 0, (4,), 0
            return 1, 1, 3, (2,), need

        with patch.object(precision_shop, 'rollout_from_state', side_effect=play):
            value, survival, smooth = shop.evaluate_loadout(st, 2)
            self.assertEqual(shop.evaluate_loadout(st, 2), (value, survival, smooth))
        self.assertEqual((survival, smooth), (.5, .25))
        self.assertEqual(calls, [(25001, 0, 1), (25001, 0, 1), (37501, 16, 1.3)])
        self.assertEqual(st, original)

    def test_midpoint_failure_does_not_reappear_in_boss_projection(self):
        shop = precision_shop.PrecisionShop(dict(knowers=[], levels={}, slots=5), 15, 7, 14, role=1)
        calls = []

        def play(hand, deck, p, d, need, scorer, weights):
            calls.append(need)
            return int(need < 20001), 1, 1, (), 10000

        with patch.object(precision_shop, 'rollout_from_state', side_effect=play):
            shop.evaluate_loadout(shop.st, 1)
        self.assertEqual(calls, [6001, 8001, 20001])

    def test_swap_cannot_trade_a_safe_deck_for_another_at_equal_win_rate(self):
        held = _knower('节俭', paid=6, fated=False, description='根据剩余次数增加传闻')
        shop = precision_shop.PrecisionShop(dict(knowers=[held], levels={}, slots=1), 15, 1, 14, role=1)
        item = dict(name='双射之冠', price=6, desc='打出的传闻包含成对类型+8可信度')
        self.assertEqual(len(list(shop.candidates([item]))), 1)

        def simulate(st, start, stop):
            swap = st['knowers'][0]['name'] == '双射之冠'
            return [precision_shop._Path(loss=0 if swap else 60, won=i % 2 == int(swap), survived=False)
                    for i in range(start, stop)]

        with patch.object(shop, '_simulate', side_effect=simulate):
            self.assertEqual(shop.choose([item]).kind, 'leave')
        self.assertIn(shop._state_key(shop.st, 36), shop._survivors)

    def test_impossible_swap_blocked_before_simulation_and_bound_dominates_growth(self):
        ks = [_knower(n) for n in ('双射之冠', '同盟', '跳跃', '奇数至上', '偶数至上')]
        scorer = precision_core.CompiledScorer(dict(knowers=ks))
        deck = tuple(range(52))
        self.assertLess(scorer.round_upper_bound(deck, 8, 4, 3), 37501)
        ks[0] = _knower('孤行之冠', red=240, paid=6, fated=False, description='计分时每有1张不计分的传闻+4可信度')
        for k in ks[1:]:
            k.update(paid=6, fated=True, description='已核验宿命知情者')
        st = dict(knowers=ks, levels={}, slots=5)
        shop = precision_shop.PrecisionShop(st, 12, 13, 14, role=1)
        with patch.object(precision_core.CompiledScorer, 'round_upper_bound',
                          wraps=precision_core.CompiledScorer.round_upper_bound, autospec=True) as bound:
            self.assertEqual(list(shop.candidates([dict(name='双射之冠', price=6, desc='成对加分')])), [])
            self.assertGreaterEqual(bound.call_count, 1)
        for names in (precision_core.GROW_NAMES + ('最后一战', '苦修'), ('辐射', '首秀', '加冕', '安可')):
            scorer = precision_core.CompiledScorer(dict(knowers=[_knower(n, mult=1.3, joy=1.5) for n in names]))
            ceiling = scorer.round_upper_bound(deck, 8, 4, 3)
            hand = precision_core.encode_cards('AM KM KR QM QF 9F 8S 2R'.split())
            grown = ()
            score = 0
            for p in (4, 3, 2, 1):
                pts, _, _, change = max(scorer.eval_codes(c, p == 1, 3, grown)
                                         for k in range(1, 6) for c in combinations(hand, k))
                score += pts
                grown = precision_core.add_growth(grown, change)
            self.assertLessEqual(score, ceiling)

    def test_rejects_unverified_offers_refunds_and_final_shop(self):
        s = vine_plan.Strategy()
        s.policy, s.role, s.round = vine_plan.PRECISION_POLICY, 1, '13/14'
        offer = Offer('节俭', (0, 0), 30, (0, 0), (894, 475), price=6, category='white',
                      name='节俭', owned=1, description='根据剩余次数增加传闻', capacity=5)
        self.assertIsNone(s.prefer([offer]))
        self.assertIsNone(precision_shop.refund_for(_knower('节俭', paid=6, fated=False, description='宿命')))
        self.assertIsNone(precision_shop.refund_for(_knower('节俭', paid=1, fated=False)))
        st = dict(knowers=[], slots=5, levels={})
        shop = precision_shop.PrecisionShop(st, 30, 14, 14, role=1)
        self.assertEqual(shop.choose([dict(name='节俭', price=6)], allow_refresh=True).kind, 'leave')

    def test_proposals_prioritize_multiplier_over_flat_blue_and_cap_unstructured_redraw(self):
        # 奇巧之冠 gives +31 blue to odd cards (A,9,7,5,3), while 加冕 gives x2 red to K/Q!
        st = dict(knowers=[_knower('奇巧之冠'), _knower('加冕')], levels={'散证': [50, 9]}, enhanced=True)
        sc = precision_core.CompiledScorer(st)
        # Single high card: KM ((50+10)*18=1080) beats AM ((50+42)*9=828) -> KM MUST be proposed!
        hand_single = precision_core.sort_codes(precision_core.encode_cards(['AM', 'KM', '8R', '6S', '4F', '2R']))
        props_s = precision_moves.fast_proposals(hand_single, sc)
        self.assertIn((precision_core.STR_TO_CARD['KM'],), props_s)

        # Single-card face knowers individually (首秀 / 上流阶层 / 安可) must also propose KM over AM
        for fname in ('首秀', '上流阶层', '安可'):
            sc_f = precision_core.CompiledScorer(dict(knowers=[_knower(fname)], levels={}, enhanced=True))
            props_f = precision_moves.fast_proposals(hand_single, sc_f)
            with self.subTest(face_knower=fname):
                self.assertIn((precision_core.STR_TO_CARD['KM'],), props_f)

        # Standalone joy card with zero knowers (kills removal of `or scorer.joy` mutant)
        sc_joy = precision_core.CompiledScorer(dict(knowers=[], levels={}, enhanced=True), joy=('8R',))
        hand_joy = precision_core.sort_codes(precision_core.encode_cards(['AM', '8R', '6S', '4F', '2R']))
        props_joy = precision_moves.fast_proposals(hand_joy, sc_joy)
        self.assertIn((precision_core.STR_TO_CARD['8R'],), props_joy)

        # 7 suited cards where natural top-5 (3888) loses to multiplier-priority (4560)
        hand_mult = precision_core.sort_codes(precision_core.encode_cards(['AM', 'KM', 'QM', 'TM', '9M', '7M', '5M', '2R']))
        props_m = precision_moves.fast_proposals(hand_mult, sc)
        nat_sc = sc.eval_codes(hand_mult[:5], True, 0)[0]
        best_prop_m = max(sc.eval_codes(c, True, 0)[0] for c in props_m)
        best_real_m = precision_core.solve_root_moves(hand_mult, sc, True, 0)[0].score
        self.assertLess(nat_sc, best_real_m)
        self.assertEqual(best_prop_m, best_real_m)

        # 7 suited cards where natural & mult-priority (22800) lose to blue-priority AM 9M 7M 5M 3M (24480)
        st_blue = dict(knowers=[_knower('奇巧之冠'), _knower('加冕'), _knower('双射之冠', red=96)],
                       levels={}, enhanced=True)
        sc_blue = precision_core.CompiledScorer(st_blue)
        hand_blue = precision_core.sort_codes(precision_core.encode_cards(['AM', 'KM', 'QM', '9M', '7M', '5M', '3M', '2R']))
        props_b = precision_moves.fast_proposals(hand_blue, sc_blue)
        best_prop_b = max(sc_blue.eval_codes(c, True, 0)[0] for c in props_b)
        best_real_b = precision_core.solve_root_moves(hand_blue, sc_blue, True, 0)[0].score
        self.assertEqual(best_prop_b, best_real_b)

        # Unstructured n=25 with 孤行之冠 must NOT invoke full-mask enumeration; n=20 MUST invoke it
        deck = [r + su for r in advise.RANKS for su in 'MRSF']
        cards = 'aY kY qY jY 9Y 8B 4B 3G'.split()
        h_eng = [vine_plan.convert(c) for c in cards]
        rem = [c for c in deck if c not in h_eng]

        s25 = vine_plan.Strategy()
        s25.policy = vine_plan.PRECISION_POLICY
        s25.role = 1
        s25.knowers = [_knower('孤行之冠')]
        s25.seen = rem[:27]
        s25.pile = 17  # n = 8 + 17 = 25 > 20 cap
        with patch.object(precision_exact, '_redraw_probabilities',
                          wraps=precision_exact._redraw_probabilities) as spy_exact:
            action, chosen, _, _ = s25.decide(cards, 1, 1, 5000, {})
            spy_exact.assert_not_called()
        self.assertEqual(action, 'discard')
        self.assertEqual(s25.decision_trace['proof_status'], 'ESTIMATED')
        self.assertLess(s25.decision_trace['candidate_count'], 218)

        s20 = vine_plan.Strategy()
        s20.policy = vine_plan.PRECISION_POLICY
        s20.role = 1
        s20.knowers = [_knower('孤行之冠')]
        s20.seen = rem[:32]
        s20.pile = 12  # n = 8 + 12 = 20 <= 20 cap
        with patch.object(precision_exact, '_redraw_probabilities',
                          wraps=precision_exact._redraw_probabilities) as spy_exact:
            s20.decide(cards, 1, 1, 5000, {})
            spy_exact.assert_called_once()
        self.assertEqual(s20.decision_trace['proof_status'], 'EXACT')
        self.assertEqual(s20.decision_trace['candidate_count'], 218)


class PrecisionSafetyAndDeterminismTest(unittest.TestCase):
    def test_p1_01_hand_limit_replacement_requires_confirmed_hand_count_eight(self):
        from types import SimpleNamespace as NS
        from unittest.mock import Mock
        import numpy as np
        from src.daily_flow.modules import vine_sale, vine_shop_goods as goods

        # 1) read_offers(include_full=True) must still reject 特权 unless task.vine_hand_count == 8
        frame = np.zeros((1080, 1920, 3), np.uint8)
        frame[290:470, 449:463, :3] = 180  # white card border
        task_goods = NS(vine_hand_count=None)

        def fake_read(fr, t, x1, y1, x2, y2):
            if (x1, y1, x2, y2) == (821, 460, 937, 496):
                return ('7', '购买')
            if (x1, y1, x2, y2) == (589, 285, 945, 430):
                return ('特权', '手牌上限+1')
            if (x1, y1, x2, y2) == (246, 208, 405, 255):
                return ('知情者5/5',)
            return ()

        with patch.object(goods, 'shop_ready', return_value=True), \
                patch.object(goods, 'buy_button', side_effect=lambda f, h, x, y: (894, 475) if (x, y) == (0, 0) else None), \
                patch.object(goods, '_read', side_effect=fake_read):
            for hc, expected_len in ((None, 0), (9, 0), (8, 1)):
                task_goods.vine_hand_count = hc
                got = goods.read_offers(frame, task_goods, lambda *a, **k: None, 25, include_full=True)
                with self.subTest(read_offers_hand_count=hc):
                    self.assertEqual(len(got), expected_len)

        # 2) execute_sale must reject 特权 when vine_hand_count != 8 both at entry and right before click
        priv_offer = Offer('特权', (0, 0), 25, (0, 0), (894, 475), price=7, category='white',
                           name='特权', owned=5, effect='hand_limit', description='手牌上限+1', capacity=5)
        held = [dict(name='长风之冠', paid=6, fated=False, description='顺子计分时增加传闻')] + [
            dict(name=f'牌{i}', paid=6, fated=True, description=f'其他说明文本内容{i}') for i in range(4)
        ]
        pos = NS(center=lambda: (320, 229), name='知情者5/5')

        class Frame(str):
            def __getitem__(self, item):
                return self if isinstance(item, tuple) else super().__getitem__(item)

        for hc in (None, 9):
            ops = []
            task = NS(config={'使用秘密线索升级牌型': True, vine_sale.SALE_OPTION: True,
                              vine_plan.POLICY_OPTION: vine_plan.PRECISION_POLICY},
                      vine_hand_count=hc, ocr=lambda *a, **k: [pos], sleep=lambda _: None)
            journal = NS(assert_clear=Mock(), begin=Mock(return_value='tok'), confirm=Mock(), mark_uncertain=Mock())
            native = NS(point=None, click_client=lambda label, pt, g: ops.append(label))
            res = vine_sale.execute_sale(
                task, native, NS(assert_valid=lambda: None), journal,
                lambda: (Frame('shop'), None), lambda: None,
                offer=priv_offer, index=0, held=held, all_offers=lambda *a, **k: [priv_offer],
                shop=lambda f, h: True, clues=lambda f, t: 25, refund=3,
                plan_policy=vine_plan.PRECISION_POLICY,
            )
            with self.subTest(execute_sale_hand_count=hc):
                self.assertIsNone(res)
                self.assertEqual(ops, [])
                journal.begin.assert_not_called()

        # 3) Mid-sale change of vine_hand_count (8 -> 9 before vine_sell) must abort before journal.begin / click
        ops = []
        stage = ['shop']
        task_mid = NS(config={'使用秘密线索升级牌型': True, vine_sale.SALE_OPTION: True,
                              vine_plan.POLICY_OPTION: vine_plan.PRECISION_POLICY},
                      vine_hand_count=8, ocr=lambda *a, **k: [pos], sleep=lambda _: None)
        journal_mid = NS(assert_clear=Mock(), begin=Mock(return_value='tok'), confirm=Mock(), mark_uncertain=Mock())
        native_mid = NS(point=None)

        def click_mid(label, pt, guard):
            native_mid.point = None
            if label == 'vine_sell':
                task_mid.vine_hand_count = 9
            guard()
            native_mid.point = pt
            try:
                guard()
                ops.append(label)
                if label == 'vine_inspect_knower':
                    stage[0] = 'popup'
            finally:
                native_mid.point = None

        native_mid.click_client = click_mid
        with patch.object(vine_sale, 'stock', return_value=(5, 5)), \
                patch.object(vine_sale, 'read_sale', return_value=vine_sale.Sale((511, 280), 3)):
            with self.assertRaisesRegex(RuntimeError, '自动卖卡已关闭'):
                vine_sale.execute_sale(
                    task_mid, native_mid, NS(assert_valid=lambda: None), journal_mid,
                    lambda: (Frame(stage[0]), None), lambda: None,
                    offer=priv_offer, index=0, held=held, all_offers=lambda *a, **k: [priv_offer],
                    shop=lambda f, h: True, clues=lambda f, t: 25, refund=3,
                    plan_policy=vine_plan.PRECISION_POLICY,
                )
        self.assertEqual(ops, ['vine_inspect_knower'])
        journal_mid.begin.assert_not_called()

        # 4) Strategy.sell_pair accepts 特权 on 8-card hand_shape, rejects it on 9-card hand_shape
        #    (positive + negative pair kills removal of the `hand == 8` filter mutant)
        priv_joy = Offer('特权', (0, 0), 25, (0, 0), (894, 475), price=6, category='white',
                         name='特权', owned=5, effect='hand_limit', description='手牌上限+1 愉悦：可信度x1.5', capacity=5)
        real_held = [
            dict(id='named', name='长风之冠', paid=6, fated=False, description='羽毛花色传闻计分时+3可信度'),
            dict(id='named', name='霜雪之冠', paid=6, fated=True, description='雪花花色传闻计分时+3可信度'),
            dict(id='named', name='金月之冠', paid=6, fated=True, description='月牙花色传闻计分时+3可信度'),
            dict(id='named', name='血蔷之冠', paid=6, fated=True, description='蔷薇花色传闻计分时+3可信度'),
            dict(id='named', name='节俭', paid=6, fated=True, description='每有1次剩余弃牌次数+25传闻'),
        ]
        s8 = vine_plan.Strategy()
        s8.policy = vine_plan.PRECISION_POLICY
        s8.role = 1
        s8.round = '7/14'
        s8.round_shape = (8, 4, 3)
        s8.base_hand_obs = 8
        s8.knowers = deepcopy(real_held)
        swap8 = s8.sell_pair([priv_joy])
        self.assertIsNotNone(swap8)
        self.assertEqual(swap8[0], priv_joy)

        s9 = deepcopy(s8)
        s9.round_shape = (9, 4, 3)
        self.assertIsNone(s9.sell_pair([priv_joy]))

    def test_p1_02_sale_plan_bound_to_originating_policy_blocks_cross_policy_dispatch(self):
        from types import SimpleNamespace as NS
        from unittest.mock import Mock
        from src.daily_flow.modules import vine_sale, vine_shop

        held = [
            dict(id='named', name='饱和集', red=0, paid=6, fated=False, description='5张牌计分+4可信度'),
            dict(id='named', name='节俭', paid=6, fated=True, description='每有1次剩余弃牌次数+25传闻'),
            dict(id='named', name='奇数至上', paid=6, fated=True, description='奇数计分牌重新触发'),
            dict(id='named', name='偶数至上', paid=6, fated=True, description='偶数计分牌重新触发'),
            dict(id='named', name='双子之冠', paid=6, fated=True, description='包含成对+50传闻'),
        ]
        wanted = Offer('加冕', (0, 0), 25, (0, 0), (894, 475), price=6, category='white',
                       name='加冕', owned=5, description='K和Q计分时可信度x2', capacity=5)

        s = vine_plan.Strategy()
        s.policy = vine_plan.PRECISION_POLICY
        s.role = 1
        s.round = '10/14'
        s.round_shape = (8, 4, 3)
        s.knowers = deepcopy(held)
        s.last_sale_policy = vine_plan.PRECISION_POLICY

        pos = NS(center=lambda: (320, 229), name='知情者5/5')

        class Frame(str):
            def __getitem__(self, item):
                return self if isinstance(item, tuple) else super().__getitem__(item)

        # Case A: Plan originated from PRECISION_POLICY, but config switched to ES_POLICY before execute_sale
        ops = []
        task = NS(config={'使用秘密线索升级牌型': True, vine_sale.SALE_OPTION: True,
                          vine_plan.POLICY_OPTION: vine_plan.ES_POLICY},
                  vine_hand_count=8, ocr=lambda *a, **k: [pos], sleep=lambda _: None)
        journal = NS(assert_clear=Mock(), begin=Mock(return_value='tok'), confirm=Mock(), mark_uncertain=Mock())
        native = NS(point=None, click_client=lambda label, pt, g: ops.append(label))
        res = vine_sale.execute_sale(
            task, native, NS(assert_valid=lambda: None), journal,
            lambda: (Frame('shop'), None), lambda: None,
            offer=wanted, index=0, held=s.knowers, all_offers=lambda *a, **k: [wanted],
            shop=lambda f, h: True, clues=lambda f, t: 25, refund=3,
            strategy=s, plan_policy=vine_plan.PRECISION_POLICY,
        )
        self.assertIsNone(res)
        self.assertEqual(ops, [])
        journal.begin.assert_not_called()

        # Case B: Both strategy.policy and config switched to ES_POLICY after plan creation
        s2 = deepcopy(s)
        s2.policy = vine_plan.ES_POLICY
        res2 = vine_sale.execute_sale(
            task, native, NS(assert_valid=lambda: None), journal,
            lambda: (Frame('shop'), None), lambda: None,
            offer=wanted, index=0, held=s2.knowers, all_offers=lambda *a, **k: [wanted],
            shop=lambda f, h: True, clues=lambda f, t: 25, refund=3,
            strategy=s2,  # last_sale_policy is still PRECISION_POLICY!
        )
        self.assertIsNone(res2)
        self.assertEqual(ops, [])

        # Case C: Mid-sale policy switch (after vine_inspect_knower, before vine_sell) aborts before journal.begin
        s3 = deepcopy(s)
        task3 = NS(config={'使用秘密线索升级牌型': True, vine_sale.SALE_OPTION: True,
                           vine_plan.POLICY_OPTION: vine_plan.PRECISION_POLICY},
                   vine_hand_count=8, ocr=lambda *a, **k: [pos], sleep=lambda _: None)
        journal3 = NS(assert_clear=Mock(), begin=Mock(return_value='tok'), confirm=Mock(), mark_uncertain=Mock())
        native3 = NS(point=None)
        stage3 = ['shop']
        ops3 = []

        def click3(label, pt, guard):
            native3.point = None
            if label == 'vine_sell':
                task3.config[vine_plan.POLICY_OPTION] = vine_plan.ES_POLICY
            guard()
            native3.point = pt
            try:
                guard()
                ops3.append(label)
                if label == 'vine_inspect_knower':
                    stage3[0] = 'popup'
            finally:
                native3.point = None

        native3.click_client = click3
        with patch.object(vine_sale, 'stock', return_value=(5, 5)), \
                patch.object(vine_sale, 'read_sale', return_value=vine_sale.Sale((511, 280), 3)):
            with self.assertRaisesRegex(RuntimeError, '自动卖卡已关闭'):
                vine_sale.execute_sale(
                    task3, native3, NS(assert_valid=lambda: None), journal3,
                    lambda: (Frame(stage3[0]), None), lambda: None,
                    offer=wanted, index=0, held=s3.knowers, all_offers=lambda *a, **k: [wanted],
                    shop=lambda f, h: True, clues=lambda f, t: 25, refund=3,
                    strategy=s3, plan_policy=vine_plan.PRECISION_POLICY,
                )
        self.assertEqual(ops3, ['vine_inspect_knower'])
        journal3.begin.assert_not_called()

        # Case D: handle_shop passes strategy & plan_policy and blocks when config differs from strategy.policy
        task4 = NS(config={vine_shop.OPTION: True, vine_sale.SALE_OPTION: True,
                           vine_plan.POLICY_OPTION: vine_plan.ES_POLICY},
                   vine_hand_count=8, sleep=lambda _: None, info_set=lambda *a: None)
        s4 = deepcopy(s)
        s4.sell_pair = lambda opts: (setattr(s4, 'last_sale_policy', vine_plan.PRECISION_POLICY) or (wanted, 0, 3))
        with patch.object(vine_shop, '_offer', return_value=None), \
                patch.object(vine_shop, '_all_offers', return_value=(wanted,)), \
                patch.object(vine_shop, '_shop', return_value=True):
            vine_shop.handle_shop(
                task4, native, NS(assert_valid=lambda: None), journal,
                lambda: (Frame('shop'), None), lambda: None, strategy=s4,
            )
        self.assertEqual(ops, [])
        self.assertFalse(s4.sold)
        self.assertEqual(len(s4.knowers), 5)

    def test_p1_03_default_play_and_shop_are_clock_independent_and_deterministic(self):
        # High-complexity 5-knower state: 4 plays, 3 discards, R12/14
        cards = 'AM KR QS JF 8M 8R 5S 3F'.split()
        st = dict(
            role=1, plays=4, disc=3, pile=44, cur_round='12/14', money=25, levels={},
            knowers=[
                _knower('同盟'), _knower('双射之冠'), _knower('稳定结构'),
                _knower('孤行之冠'), _knower('最后一战'),
            ],
        )

        # Even if perf_counter jumps wildly (+10s per call), default mode (deadline_ms=None) is 100% deterministic!
        tick = [0.0]

        def wild_clock():
            tick[0] += 10.0
            return tick[0]

        st_a, st_b = {}, {}
        res_real = precision_play.choose(cards, st, 20001, stats=st_a)
        with patch.object(precision_play.time, 'perf_counter', side_effect=wild_clock):
            res_wild = precision_play.choose(cards, st, 20001, stats=st_b)

        self.assertEqual(res_real[:2], res_wild[:2])
        self.assertFalse(st_a['deadline_hit'])
        self.assertFalse(st_b['deadline_hit'])
        self.assertEqual(st_a['sample_count'], st_b['sample_count'])
        self.assertEqual(st_a['validation_samples'], st_b['validation_samples'])
        self.assertGreater(st_a['validation_samples'], 0)

        # Explicit deadline interrupting Stage 0 at different points produces the exact same deterministic fallback
        c1, c2 = [0.0], [0.0]
        def cut_at_2():
            c1[0] += 0.005  # hits 10ms after 2 ticks
            return c1[0]
        def cut_at_5():
            c2[0] += 0.002  # hits 10ms after 5 ticks
            return c2[0]
        s_d1, s_d2 = {}, {}
        with patch.object(precision_play.time, 'perf_counter', side_effect=cut_at_2):
            r_d1 = precision_play.choose(cards, st, 20001, stats=s_d1, deadline_ms=10.0)
        with patch.object(precision_play.time, 'perf_counter', side_effect=cut_at_5):
            r_d2 = precision_play.choose(cards, st, 20001, stats=s_d2, deadline_ms=10.0)
        self.assertTrue(s_d1['deadline_hit'])
        self.assertTrue(s_d2['deadline_hit'])
        self.assertEqual(r_d1[:2], r_d2[:2])
        self.assertEqual(s_d1['sample_count'], 0)
        self.assertEqual(s_d2['sample_count'], 0)
        self.assertIsNone(s_d1['paired_pvalue'])

        # PrecisionShop default choose() is also 100% clock-independent
        shop_st = dict(knowers=[_knower('节俭', paid=6, fated=False)], levels={}, slots=5)
        items = [
            dict(name='双射之冠', desc='打出的传闻包含成对类型+8可信度', price=6),
            dict(name='血亲之冠', desc='打出的传闻包含同族类型+12可信度', price=6),
        ]
        shop1 = precision_shop.PrecisionShop(shop_st, 20, 4, 14, role=1)
        plan_real = shop1.choose(items)
        shop2 = precision_shop.PrecisionShop(shop_st, 20, 4, 14, role=1)
        with patch.object(precision_shop.time, 'perf_counter', side_effect=wild_clock):
            plan_wild = shop2.choose(items)
        self.assertEqual(plan_real, plan_wild)
        # Explicit deadline_ms=0 cleanly falls back to deterministic leave
        shop3 = precision_shop.PrecisionShop(shop_st, 20, 4, 14, role=1)
        self.assertEqual(shop3.choose(items, deadline_ms=0.0).reason, 'deadline_hit')

    def test_post_journal_begin_recheck_withdraws_unsent_and_blocks_click(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace as NS
        from src.daily_flow.journal import ActionJournal
        from src.daily_flow.modules import vine_sale

        held = [
            dict(id='named', name='饱和集', red=0, paid=6, fated=False, description='5张牌计分+4可信度'),
            dict(id='named', name='节俭', paid=6, fated=True, description='每有1次剩余弃牌次数+25传闻'),
            dict(id='named', name='奇数至上', paid=6, fated=True, description='奇数计分牌重新触发'),
            dict(id='named', name='偶数至上', paid=6, fated=True, description='偶数计分牌重新触发'),
            dict(id='named', name='双子之冠', paid=6, fated=True, description='包含成对+50传闻'),
        ]
        pos = NS(center=lambda: (320, 229), name='知情者5/5')

        class Frame(str):
            def __getitem__(self, item):
                return self if isinstance(item, tuple) else super().__getitem__(item)

        wanted_crown = Offer('加冕', (0, 0), 25, (0, 0), (894, 475), price=6, category='white',
                             name='加冕', owned=5, description='K和Q计分时可信度x2', capacity=5)
        wanted_priv = Offer('特权', (0, 0), 25, (0, 0), (894, 475), price=7, category='white',
                            name='特权', owned=5, effect='hand_limit', description='手牌上限+1', capacity=5)

        # 1) Policy flip / sale_off / hand_9 during journal.begin() must abort click & withdraw unsent record
        for mode, offer_obj in (('policy_flip', wanted_crown), ('sale_off', wanted_crown), ('hand_9', wanted_priv)):
            with TemporaryDirectory() as tmp:
                j = ActionJournal(Path(tmp) / 'pending.json').vine_shop()
                real_begin = j.begin
                task = NS(
                    config={
                        '使用秘密线索升级牌型': True,
                        vine_sale.SALE_OPTION: True,
                        vine_plan.POLICY_OPTION: vine_plan.PRECISION_POLICY,
                    },
                    vine_hand_count=8,
                    ocr=lambda *a, **k: [pos],
                    sleep=lambda _: None,
                )

                def begin_race(plan, _mode=mode, _real=real_begin, _task=task):
                    tok = _real(plan)
                    if _mode == 'policy_flip':
                        _task.config[vine_plan.POLICY_OPTION] = vine_plan.ES_POLICY
                    elif _mode == 'sale_off':
                        _task.config[vine_sale.SALE_OPTION] = False
                    elif _mode == 'hand_9':
                        _task.vine_hand_count = 9
                    return tok

                j.begin = begin_race
                s = vine_plan.Strategy()
                s.policy = vine_plan.PRECISION_POLICY
                s.last_sale_policy = vine_plan.PRECISION_POLICY
                ops = []
                stage = ['shop']
                native = NS(point=None)

                def click(label, pt, guard, _native=native, _ops=ops, _stage=stage):
                    _native.point = None
                    guard()
                    _native.point = pt
                    try:
                        guard()
                        _ops.append(label)
                        if label == 'vine_inspect_knower':
                            _stage[0] = 'popup'
                    finally:
                        _native.point = None

                native.click_client = click
                with patch.object(vine_sale, 'stock', return_value=(5, 5)), \
                        patch.object(vine_sale, 'read_sale', return_value=vine_sale.Sale((511, 280), 3)):
                    with self.assertRaisesRegex(RuntimeError, '自动卖卡已关闭'):
                        vine_sale.execute_sale(
                            task, native, NS(assert_valid=lambda: None), j,
                            lambda: (Frame(stage[0]), None), lambda: None,
                            offer=offer_obj, index=0, held=held, all_offers=lambda *a, **k: [offer_obj],
                            shop=lambda f, h: True, clues=lambda f, t: 25, refund=3,
                            strategy=s, plan_policy=vine_plan.PRECISION_POLICY,
                        )
                with self.subTest(race_mode=mode):
                    self.assertEqual(ops, ['vine_inspect_knower'])
                    self.assertFalse(j.has_pending())

        # 2) If withdraw_unsent returns False, record is safely marked uncertain with matching token
        #    (kills mutant that clears `token = None` unconditionally when withdraw returns False!)
        import json
        with TemporaryDirectory() as tmp:
            j = ActionJournal(Path(tmp) / 'pending.json').vine_shop()
            real_begin = j.begin
            captured = []
            task = NS(
                config={
                    '使用秘密线索升级牌型': True,
                    vine_sale.SALE_OPTION: True,
                    vine_plan.POLICY_OPTION: vine_plan.PRECISION_POLICY,
                },
                vine_hand_count=8,
                ocr=lambda *a, **k: [pos],
                sleep=lambda _: None,
            )

            def begin_race_keep(plan):
                tok = real_begin(plan)
                captured.append(tok)
                task.config[vine_plan.POLICY_OPTION] = vine_plan.ES_POLICY
                return tok

            j.begin = begin_race_keep
            j.withdraw_unsent = lambda tok: False
            with patch.object(j, 'mark_uncertain', wraps=j.mark_uncertain) as spy_uncertain:
                s = vine_plan.Strategy()
                s.policy = vine_plan.PRECISION_POLICY
                s.last_sale_policy = vine_plan.PRECISION_POLICY
                ops = []
                stage = ['shop']
                native = NS(point=None)

                def click_keep(label, pt, guard):
                    native.point = None
                    guard()
                    native.point = pt
                    try:
                        guard()
                        ops.append(label)
                        if label == 'vine_inspect_knower':
                            stage[0] = 'popup'
                    finally:
                        native.point = None

                native.click_client = click_keep
                with patch.object(vine_sale, 'stock', return_value=(5, 5)), \
                        patch.object(vine_sale, 'read_sale', return_value=vine_sale.Sale((511, 280), 3)):
                    with self.assertRaisesRegex(RuntimeError, '自动卖卡已关闭'):
                        vine_sale.execute_sale(
                            task, native, NS(assert_valid=lambda: None), j,
                            lambda: (Frame(stage[0]), None), lambda: None,
                            offer=wanted_crown, index=0, held=held, all_offers=lambda *a, **k: [wanted_crown],
                            shop=lambda f, h: True, clues=lambda f, t: 25, refund=3,
                            strategy=s, plan_policy=vine_plan.PRECISION_POLICY,
                        )
                self.assertEqual(ops, ['vine_inspect_knower'])
                self.assertTrue(j.has_pending())
                self.assertEqual(len(captured), 1)
                spy_uncertain.assert_called_once()
                self.assertEqual(spy_uncertain.call_args.args[0], captured[0])
                saved_pending = json.loads(j.path.read_text(encoding='utf8'))
                self.assertEqual(saved_pending['token'], captured[0])
                self.assertTrue(saved_pending['uncertain'])

    def test_privilege_same_shop_resume_preserves_base_hand_and_blocks_legacy_sale(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace as NS
        from src.daily_flow.modules import vine_resume

        # Red Rose 13/14: buy 特权 (price 7), then resume in the same shop with 亲与爱
        s = vine_plan.Strategy()
        s.policy = vine_plan.PRECISION_POLICY
        s.role = 1
        s.round = '13/14'
        s.target = 25000
        s.money = 25
        s.round_shape = (8, 4, 3)
        s.base_hand_obs = 8
        s.stock = (4, 5)
        s.latest_levels = {'成对': (90, 10)}
        s.knowers = [
            dict(id='named', name='白银生长', paid=6, fated=False, description='回合结束时获得4则秘密线索。'),
            dict(id='named', name='节俭', paid=6, fated=True, description='每有1次剩余弃牌次数+25传闻'),
            dict(id='named', name='奇数至上', paid=6, fated=True, description='奇数计分牌重新触发'),
            dict(id='named', name='孤行之冠', red=24, paid=6, fated=True, description='每有1张不计分的传闻+4可信度'),
        ]
        priv = Offer('特权', (0, 0), 25, (0, 0), (894, 475), price=7, category='white',
                     name='特权', owned=4, effect='hand_limit', description='手牌上限+1', capacity=5)
        qin = Offer('亲与爱', (0, 0), 18, (540, 0), (1434, 475), price=6, category='white',
                    name='亲与爱', owned=5, description='打出的传闻包含同族类型可信度x2', capacity=5)
        s.bought(priv)
        self.assertEqual(s._precision_base_hand(), 8)
        continuous_decision = s.sell_pair([qin])
        self.assertIsNone(continuous_decision)

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'vine-resume.json'
            rec = vine_resume.Record(path)
            rec.page = 'shop'
            rec.round = '13/14'
            rec.plays, rec.discards = 4, 3
            rec.save(s)

            # 1) Normal same-shop restore preserves base_hand_obs=8 -> exact same refusal as continuous run!
            s2 = vine_plan.Strategy()
            s2.policy = vine_plan.PRECISION_POLICY
            s2.stock = (5, 5)
            s2.money = 18
            rec2 = vine_resume.Record(path)
            rec2.page = 'shop'
            rec2.round = '13/14'
            rec2._restore(s2, NS(info_set=lambda *a: None))
            self.assertEqual(s2.base_hand_obs, 8)
            self.assertFalse(s2.base_hand_uncertain)
            self.assertEqual(s2._precision_base_hand(), 8)
            self.assertEqual(s2.sell_pair([qin]), continuous_decision)

            # 2) Bought() infers base_hand_obs=8 when base_hand_obs was None before buying 特权
            #    (kills mutant removing pre-purchase inference in Strategy.bought!)
            s_infer = vine_plan.Strategy()
            s_infer.policy = vine_plan.PRECISION_POLICY
            s_infer.role = 1
            s_infer.round = '13/14'
            s_infer.target = 25000
            s_infer.money = 25
            s_infer.round_shape = (8, 4, 3)
            self.assertIsNone(s_infer.base_hand_obs)
            s_infer.stock = (4, 5)
            s_infer.knowers = [
                dict(id='named', name='白银生长', paid=6, fated=False, description='回合结束时获得4则秘密线索。'),
                dict(id='named', name='长风之冠', paid=6, fated=True, description='羽毛花色传闻计分时+3可信度'),
                dict(id='named', name='霜雪之冠', paid=6, fated=True, description='雪花花色传闻计分时+3可信度'),
                dict(id='named', name='金月之冠', paid=6, fated=True, description='月牙花色传闻计分时+3可信度'),
            ]
            s_infer.bought(priv)
            self.assertEqual(s_infer.base_hand_obs, 8)
            path_swap = Path(tmp) / 'vine-resume-swap.json'
            rec_swap = vine_resume.Record(path_swap)
            rec_swap.page = 'shop'
            rec_swap.round = '13/14'
            rec_swap.plays, rec_swap.discards = 4, 3
            rec_swap.save(s_infer)
            saved_infer = json.loads(path_swap.read_text(encoding='utf8'))
            self.assertEqual(saved_infer['base_hand'], 8)

            # 3) Legacy record missing 'base_hand' while holding 特权:
            #    Positive control: when base_hand IS confirmed (8), ALL 3 sellable policies accept swapping 白银生长 -> 加冕!
            #    Legacy restore: missing 'base_hand' sets base_hand_uncertain=True and blocks ALL 3 sellable policies!
            #    Live 9-card hand in decide(): clears uncertainty and restores the swap!
            #    (Verifies `base_hand_uncertain` guard across all three sellable policies!)
            crown = Offer('加冕', (0, 0), 18, (540, 0), (1434, 475), price=6, category='white',
                          name='加冕', owned=5, description='K和Q计分时可信度x2', capacity=5)
            raw = json.loads(path_swap.read_text(encoding='utf8'))
            raw.pop('digest', None)
            raw.pop('base_hand', None)
            raw['digest'] = vine_resume._digest(raw)
            path_legacy = Path(tmp) / 'vine-resume-legacy.json'
            path_legacy.write_text(json.dumps(raw, ensure_ascii=False), encoding='utf8')

            for pol in (vine_plan.PRECISION_POLICY, vine_plan.ES_POLICY, vine_plan.HIGHSCORE_POLICY):
                with self.subTest(legacy_policy=pol):
                    # Confirmed base_hand=8 -> genuinely triggers swap!
                    s_ok = deepcopy(s_infer)
                    s_ok.policy = pol
                    swap_ok = s_ok.sell_pair([crown])
                    self.assertIsNotNone(swap_ok)
                    self.assertEqual(swap_ok[0], crown)

                    # Restored from legacy record missing 'base_hand' -> blocked across ALL 3 policies!
                    s_leg = vine_plan.Strategy()
                    s_leg.policy = pol
                    s_leg.stock = (5, 5)
                    s_leg.money = 18
                    rec_leg = vine_resume.Record(path_legacy)
                    rec_leg.page = 'shop'
                    rec_leg.round = '13/14'
                    rec_leg._restore(s_leg, NS(info_set=lambda *a: None))
                    self.assertIsNone(s_leg.base_hand_obs)
                    self.assertTrue(s_leg.base_hand_uncertain)
                    self.assertEqual(s_leg._precision_base_hand(), 8)
                    self.assertIsNone(s_leg.sell_pair([crown]))

                    # After observing a real 9-card hand in decide(), uncertainty clears and swap works again!
                    s_leg.decide('aY kY qY jY tR 9B 8G 5R 2B'.split(), 3, 4, 150, {})
                    self.assertEqual(s_leg.base_hand_obs, 8)
                    self.assertFalse(s_leg.base_hand_uncertain)
                    self.assertIsNotNone(s_leg.sell_pair([crown]))

    def test_explicit_deadline_expiring_during_final_step_is_caught(self):
        # 1) precision_play: clock stays < 100ms until the final deck of Stage 2, then jumps past 100ms
        cards = 'AM KR QS JF 8M 8R 5S 3F'.split()
        st = dict(
            role=1, plays=4, disc=3, pile=44, cur_round='12/14', money=25, levels={},
            knowers=[
                _knower('同盟'), _knower('双射之冠'), _knower('稳定结构'),
                _knower('孤行之冠'), _knower('最后一战'),
            ],
        )
        # For this state, stages = ((20, 4), (36, 2), (72, 1)) -> 128 total decks.
        # Calls to perf_counter: 1 (t_start) + 20 + 1 (stage0 end) + 36 + 1 (stage1 end) + 72 (stage2 loop) + 1 (stage2 end) = 132
        calls = [0]

        def clock_expire_last_rollout():
            calls[0] += 1
            # Expire right at the post-Stage-2 check (call 132)
            return 0.150 if calls[0] >= 132 else 0.0

        stats = {}
        with patch.object(precision_play.time, 'perf_counter', side_effect=clock_expire_last_rollout):
            precision_play.choose(cards, st, 20001, stats=stats, deadline_ms=100.0)
        self.assertTrue(stats['deadline_hit'])
        self.assertEqual(stats['sample_count'], 56)  # Rolled back to Stage 1 completed snapshot (20+36)
        self.assertEqual(stats['validation_samples'], 0)
        self.assertIsNone(stats['paired_pvalue'])

        # 2) precision_shop: clock jumps past deadline_ms during the final Stage-2 candidate evaluation
        shop_st = dict(knowers=[_knower('节俭', paid=6, fated=False)], levels={}, slots=5)
        items = [dict(name='双射之冠', desc='打出的传闻包含成对类型+8可信度', price=6)]
        shop = precision_shop.PrecisionShop(shop_st, 20, 4, 14, role=1)
        # Verify without deadline it actually buys
        self.assertEqual(shop.choose(items).kind, 'buy')
        shop_d = precision_shop.PrecisionShop(shop_st, 20, 4, 14, role=1)
        scalls = [0]

        def shop_expire_last():
            scalls[0] += 1
            # Call 1=t0, 2=pre-s1, 3=s1-cand1, 4=post-s1, 5=pre-s2, 6=s2-cand1, 7=post-s2 -> expire at 7
            return 0.150 if scalls[0] >= 7 else 0.0

        with patch.object(precision_shop.time, 'perf_counter', side_effect=shop_expire_last):
            plan = shop_d.choose(items, deadline_ms=100.0)
        self.assertEqual(plan.kind, 'leave')
        self.assertEqual(plan.reason, 'deadline_hit')


if __name__ == '__main__':
    unittest.main()
