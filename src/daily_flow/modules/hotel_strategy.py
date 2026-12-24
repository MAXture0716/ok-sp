"""希尔伯特旅馆角色驱动三选一策略引擎（催化剂 / 礼宾卡 / 纪念品）。

根据当前识别到的 `TeamState`（主控角色 + 协战编队）、用户流派偏好及本局已选构建，
结合 `hotel_catalog.py` 全量词库对三张候选卡打分并给出最优槽位索引 (0 / 1 / 2)。
优先在策略允许的槽位比较已识别的牌；不让未识别槽位当作 0 分的已知牌参与排序。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from src.daily_flow.char_catalog import BY_SLUG, zh_name
from src.daily_flow.char_recog import TeamState
from src.daily_flow.modules.hotel_catalog import (
    CatalystInfo,
    CurioInfo,
    PrivilegeCardInfo,
    exact_item as _exact_item,
)

CFG_SMART_CARDS = '旅馆智能选卡'
_PICKED_BONUSES = (2.0, 1.0, 0.5)


@dataclass(frozen=True)
class BuildProfile:
    active: str | None
    members: frozenset[str]
    active_element: str | None
    team_elements: frozenset[str]
    tag_weights: dict[str, float]
    has_healer: bool
    has_support: bool
    active_style: str
    complete: bool                 # 队伍里的人都认出来了


@dataclass(frozen=True)
class CardChoice:
    index: int                     # 0=左卡, 1=中卡, 2=右卡
    matched_name: str | None
    scores: tuple[float, float, float]
    used_strategy: bool
    reason: str


def build_profile(
    team: TeamState | None,
    *,
    preferred_tags: Iterable[str] = (),
    picked_tags: Iterable[str] = (),
) -> BuildProfile:
    """将当前队伍身份与已选构建汇总为统一流派权重画像。"""
    active = team.active if team and team.active in BY_SLUG else None
    members = frozenset(m for m in (team.members if team else ()) if m and m in BY_SLUG)
    if active and active not in members:
        members = members | {active}

    tag_weights: dict[str, float] = {}
    team_elements: set[str] = set()
    has_healer = False
    has_support = False
    active_element = None
    active_style = ''

    for slug in members:
        info = BY_SLUG[slug]
        team_elements.add(info.element)
        if info.role == 'healer':
            has_healer = True
        if info.role in ('support', 'breaker'):
            has_support = True
        w = 3.0 if slug == active else 1.0
        for tag in info.hotel_tags:
            tag_weights[tag] = tag_weights.get(tag, 0.0) + w
        if slug == active:
            active_element = info.element
            active_style = info.combat_style

    for tag in dict.fromkeys(preferred_tags):
        if tag and tag != '自动':
            tag_weights[tag] = tag_weights.get(tag, 0.0) + 3.5

    counts: dict[str, int] = {}
    for tag in picked_tags:
        if not tag:
            continue
        used = counts.get(tag, 0)
        if used < len(_PICKED_BONUSES):
            tag_weights[tag] = tag_weights.get(tag, 0.0) + _PICKED_BONUSES[used]
            counts[tag] = used + 1

    return BuildProfile(
        active=active,
        members=members,
        active_element=active_element,
        team_elements=frozenset(team_elements),
        tag_weights=tag_weights,
        has_healer=has_healer,
        has_support=has_support,
        active_style=active_style,
        complete=bool(members) and team.complete,
    )


def score_catalyst(info: CatalystInfo, profile: BuildProfile) -> float:
    pts = 22.0 if info.tier >= 2 else 8.0
    if info.element is None:
        pts += 16.0  # 真伤/泛用催化剂不挑属性
    elif profile.active_element and info.element == profile.active_element:
        pts += 34.0
    elif info.element in profile.team_elements:
        pts += 14.0
    elif profile.complete:
        pts -= 12.0

    for tag in info.tags:
        pts += profile.tag_weights.get(tag, 0.0) * 7.5

    if info.trigger == 'side' and profile.has_support:
        pts += 6.0
    elif info.trigger == 'skill' and '战技' in profile.active_style:
        pts += 6.0
    elif info.trigger == 'normal' and ('输出' in profile.active_style or not profile.active_style):
        pts += 4.0
    return round(pts, 2)


def score_privilege_card(info: PrivilegeCardInfo, profile: BuildProfile) -> float:
    pts = {4: 24.0, 3: 12.0, 2: 4.0}.get(info.rarity, 4.0)

    if info.exclusive_char:
        if profile.active and info.exclusive_char == profile.active:
            pts += 90.0
        elif info.exclusive_char in profile.members:
            pts += 52.0
        elif profile.complete:
            pts -= 40.0
        else:
            # 队伍没认全时不盲赌未知角色专属卡
            pts -= 5.0

    if info.element:
        if profile.active_element and info.element == profile.active_element:
            pts += 22.0
        elif info.element in profile.team_elements:
            pts += 8.0
        elif profile.complete:
            pts -= 10.0

    for tag in info.tags:
        pts += profile.tag_weights.get(tag, 0.0) * 6.5

    if info.universal:
        pts += 14.0
    return round(pts, 2)


def score_curio(info: CurioInfo, profile: BuildProfile) -> float:
    pts = info.base_score + info.rarity * 2.5
    for tag in info.synergy_tags:
        pts += profile.tag_weights.get(tag, 0.0) * 5.0
    for tag in info.avoid_tags:
        pts -= profile.tag_weights.get(tag, 0.0) * 10.0
    if info.name in ('金枝之剪', '藏匿的尖刺'):
        pts += 10.0 if profile.has_healer else -10.0
    return round(pts, 2)


def extract_item_tags(kind: str, name: str | None) -> tuple[str, ...]:
    """根据已确认选中的卡名提取流派标签，用于本局后续选卡滚雪球协同。"""
    info = _exact_item(kind, name)
    if isinstance(info, CurioInfo):
        return info.synergy_tags
    return info.tags if info else ()


def remember_selection(task, kind: str, x: int, names, index: int) -> None:
    """保存可核实的选中牌；下一次确认必须对应同种类、同横坐标。"""
    items = tuple(_exact_item(kind, name) for name in (names or ()))
    distinct = {item.name for item in items if item}
    choice = (kind, x, items[index].name) if len(items) == len(distinct) == 3 else None
    try:
        task._hotel_last_choice = choice
    except AttributeError:
        pass


def consume_selection_tags(task, pending_card) -> tuple[str, ...]:
    """只在现有确认流程完成后消费一次，绝不将旧牌记到其他卡位。"""
    choice = getattr(task, '_hotel_last_choice', None)
    task._hotel_last_choice = None
    if choice and choice[:2] == pending_card:
        return extract_item_tags(choice[0], choice[2])
    return ()


def choose_card_index(
    kind: str,
    names: tuple[str, str, str] | list[str],
    team: TeamState | None = None,
    *,
    preferred_tags: Iterable[str] = (),
    picked_tags: Iterable[str] = (),
    fallback_index: int | None = None,
    eligible_indices: Iterable[int] = (0, 1, 2),
) -> CardChoice:
    """在允许的候选槽位内打分，平手时保留策略原来的首选。"""
    default_idx = fallback_index if fallback_index in (0, 1, 2) else (0 if kind == '纪念品' else 1)
    eligible = tuple(dict.fromkeys(i for i in eligible_indices if i in (0, 1, 2)))
    if eligible and default_idx not in eligible:
        default_idx = eligible[0]
    zero = (0.0, 0.0, 0.0)
    if len(names) != 3 or not eligible:
        return CardChoice(default_idx, None, zero, False, '无可比较的三选一候选，沿用原策略')

    score_fn = {'催化剂': score_catalyst, '礼宾卡': score_privilege_card, '纪念品': score_curio}.get(kind)
    if score_fn is None:
        return CardChoice(default_idx, None, zero, False, f'未知卡片类型 {kind}')

    resolved = tuple(_exact_item(kind, name) for name in names)
    known = tuple(item.name for item in resolved if item)
    valid = [i for i in eligible if resolved[i] is not None]
    if not valid or len(set(known)) != len(known):
        return CardChoice(default_idx, None, zero, False, f'{kind}牌名未识别或重复，沿用原策略')

    profile = build_profile(team, preferred_tags=preferred_tags, picked_tags=picked_tags)
    scores = tuple(score_fn(item, profile) if item is not None else 0.0 for item in resolved)
    best_idx = max(valid, key=lambda i: (scores[i], i == default_idx, -i))
    if resolved[default_idx] is None and scores[best_idx] < 0:
        # 其他已知牌均为负收益时，不为一个确定的负收益离开原位。
        return CardChoice(default_idx, None, scores, False, '已知候选均为负收益，沿用原策略')

    picked_name = resolved[best_idx].name
    lead_desc = zh_name(profile.active) if profile.active else '未识别主控'
    pos_zh = ('左', '中', '右')[best_idx]
    summary = '/'.join(
        f'{item.name if item else "未识别"}({scores[i]:+.1f})' for i, item in enumerate(resolved)
        if i in eligible
    )
    return CardChoice(
        index=best_idx,
        matched_name=picked_name,
        scores=scores,
        used_strategy=True,
        reason=f'[{lead_desc}] 在优先候选中选{pos_zh}卡「{picked_name}」| {summary}',
    )
