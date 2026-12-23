# silverpalace-auto/advise.py @ cb9afc49b2a3a82a46810cbf821d21b014a68244
# Copyright (c) 2026 Gloaming02 · MIT · licenses/silverpalace-auto-MIT.txt
"""Hand scoring in knower slot order. No persistent state."""
from itertools import combinations
from collections import Counter
from .score import parse, classify, BASE, RANKS

def val(c): return 11 if c[0] == 'A' else min(10, RANKS.index(c[0]) + 2)

suit_bonus={'金月之冠':'M','霜雪之冠':'S','血蔷之冠':'R','长风之冠':'F'}

def five_alike(cards):
    """五张同点数只有出现重复牌时才可能凑出，游戏如何计分没有证据，一律不作为候选。"""
    return len(cards) == 5 and all(c[0] == cards[0][0] for c in cards)

def without(hand, gone):
    """按张数从手牌去掉 gone，保持顺序。同牌面的另一张留下，不按牌面一并去掉。"""
    left = list(hand)
    for c in gone: left.remove(c)
    return left

def scoring_slots(choice):
    """计分牌在手牌中的 1 起位置，逐张对应，两张相同的牌给出两个位置。"""
    left = Counter(choice['计分牌']); slots = []
    for i, c in zip(choice['位置'], choice['出牌']):
        if left[c] > 0:
            left[c] -= 1; slots.append(i)
    return slots

def evaluate(cards, st, joy=(), discards=4):
    offline = st.get('enhanced') or st.get('offline_eval', False)
    ks = [k['id'] for k in st['knowers']]
    if 'alliance' in ks:  # 同盟: 月牙=蔷薇, 雪花=羽毛 for suit checks
        name = classify([c[0] + {'R': 'M', 'F': 'S'}.get(c[1], c[1]) for c in cards])
    else:
        name = classify(cards)
    names = [k.get('name') for k in st['knowers']]
    if '跳跃' in names and name in ('三方', '双发', '成对', '散证', '同族') and len(cards) == 5:
        v = sorted(RANKS.index(c[0]) for c in cards)  # 跳跃: straight may skip one rank between cards
        if len(set(v)) == 5 and all(1 <= b - a <= 2 for a, b in zip(v, v[1:])):
            name = '族中秘闻' if name == '同族' else '连环'
    blue, red = st['levels'].get(name, BASE[name])
    cnt = Counter(c[0] for c in cards)
    if 'radiate' in ks: used = list(cards)  # 辐射: every played card scores
    elif name == '散证': used = [max(cards, key=lambda c: RANKS.index(c[0]))]
    elif name in ('四家族', '三方', '双发', '成对'): used = [c for c in cards if cnt[c[0]] > 1]
    else: used = list(cards)
    pair=name in ('成对','双发','三方','三二互证','四家族')
    flush=name in ('同族','族中秘闻')
    straight=name in ('连环','族中秘闻')
    for c in used:
        face=c[0] in 'JQK'
        even=c[0] in 'T8642'
        triggers=1+int('奇数至上' in names and c[0] in 'A9753')+int('偶数至上' in names and even)+int('安可' in names and face)
        for _ in range(triggers):
            blue+=val(c)
            # Per-card modifiers resolve in slot order. An earlier multiplier
            # must not double a later flat bonus.
            for effect in names:
                if effect=='储君之冠':blue+=3;red+=2
                elif effect=='偶合之冠' and even:red+=4
                elif effect=='首秀' and face:red+=6
                elif effect=='上流阶层' and face:blue+=30
                elif effect=='加冕' and c[0] in 'KQ':red*=2
                elif effect in suit_bonus and suit_bonus[effect]==c[1]:red+=3
            if c in joy:red*=1.5
    for k in st['knowers']:
        n=k.get('name','')
        if n=='穷途之冠' and discards>=2:red+=15
        if n=='节俭':blue+=25*discards
        if n=='同谋':red+=3*len(names)
        if n=='双子之冠' and pair:red+=8
        if n=='双射之冠' and pair:red+=8
        # 同盟同族也可能含对子，孪生之冠只加一次。
        if n=='孪生之冠' and (pair or (offline and flush and len(cnt)<len(used))):blue+=50
        if n=='默契之冠' and name in ('双发','三二互证'):blue+=60
        if n=='二进之冠' and len(used)==2:red+=15
        if offline and n=='同乐之冠' and flush:red+=10
        if offline and n=='镜中之冠' and name in ('双发','三二互证'):red+=10
        if n=='血亲之冠' and flush:blue+=60
        if n=='亲与爱' and flush:red*=2
        if n=='顺与从' and straight:red*=3
        if n=='流淌之冠' and straight:red+=12
        if n=='承继之冠' and straight:blue+=60
        if n=='最后一战' and st.get('last_play'):red*=3
        if n=='饱和集' and len(used)==5:red+=4
        if n=='弃子之冠':blue+=20*(len(cards)-len(used))
        if n=='互斥集' and len(used)>=2 and len(cnt)==len(cards):blue+=60
        blue+=k.get('blue',0);red+=k.get('red',0)
        red*=k.get('mult',1)
        red*=k.get('joy',1)
    return dict(牌型=name, 计分牌=used, 传闻=blue, 可信度=round(red, 2), 分数=int(blue * red) if offline else round(blue * red))

def solve(hand, st=None, joy=(), discards=4):
    st = st or dict(levels={}, knowers=[]); cards = parse(hand) if isinstance(hand, str) else hand; out = []
    for n in range(1, min(5, len(cards)) + 1):
        for ix in combinations(range(len(cards)), n):
            play = [cards[i] for i in ix]
            if five_alike(play): continue
            out.append(dict(位置=[i + 1 for i in ix], 出牌=play, **evaluate(play, st, joy, discards)))
    return sorted(out, key=lambda r: (-r['分数'], len(r['位置'])))
