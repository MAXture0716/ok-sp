"""按玩家确认的练度推荐一到两队，不推断已拥有角色，不写入任何阵容。"""
from dataclasses import dataclass
from itertools import product

from src.daily_flow.char_catalog import BY_SLUG, CHARACTERS

ROLES = {'striker': '主攻', 'breaker': '击破', 'support': '辅助', 'healer': '生存'}
MODES = ('日常', '首领破势', '战技输出', '谐振输出')


@dataclass(frozen=True)
class Party:
    members: tuple[str, ...]
    levels: tuple[int, ...]
    score: int

    @property
    def lineup(self):
        return ','.join(BY_SLUG[s].zh_name for s in self.members)


def _score(members, ranks, mode):
    # 日常偏向主攻，首领偏向击破。同等练度看输出方向，通用支援不受风格限制。
    lead, breaker, support, _ = (BY_SLUG[s] for s in members)
    focus = ranks[1] if mode == '首领破势' else ranks[0]
    matches = sum(c.combat_style[:2] in (lead.combat_style[:2], '战场') for c in (breaker, support))
    return (sum(ranks) + focus) * 3 + matches


def recommend(levels, *, mode=MODES[0], core=None, teams=1):
    """levels 的键为角色库 slug，值为已核对的等级，0 表示排除。核心必须在一队。

    双队优先提高较弱一队的得分，再比较总分。统一用角色库的侦探档案去重。
    """
    if (not isinstance(levels, dict) or mode not in MODES or type(teams) is not int
            or teams not in (1, 2) or any(slug not in BY_SLUG or type(n) is not int
                                       or not 0 <= n <= 99 for slug, n in levels.items())):
        raise ValueError('请核对用途、队数与角色等级')
    if core is not None and (not isinstance(core, str) or not levels.get(core)):
        raise ValueError('请先填写指定核心的等级')
    groups = []
    for role, name in ROLES.items():
        group = [p.slug for p in CHARACTERS if p.role == role and levels.get(p.slug)
                 and (role != 'striker' or mode not in MODES[2:] or p.combat_style == mode)]
        if len(group) < teams:
            kind = mode if role == 'striker' and mode in MODES[2:] else name
            raise ValueError(f'还需要 {teams - len(group)} 名{kind}，请补充等级或调整用途')
        groups.append(group)
    options = []
    for members in product(*groups):
        ranks = tuple(levels[s] for s in members)
        options.append(Party(members, ranks, _score(members, ranks, mode)))
    options.sort(key=lambda p: (-p.score, p.members))
    best = None
    result = None
    for first in options:
        if core is not None and core not in first.members:
            continue
        if teams == 1:
            return (first,)
        if best and first.score < best[0]:
            break
        # 对固定的一队，得分最高且不重人的二队一定最优。无需枚举两队的所有排列。
        used = set(first.members)
        second = next((p for p in options if used.isdisjoint(p.members)), None)
        if second is None:
            continue
        rank = min(first.score, second.score), first.score + second.score
        if best is None or rank > best:
            result, best = (first, second), rank
    if result is None:
        raise ValueError('指定核心与输出方向不兼容，请更换核心或用途')
    return result
