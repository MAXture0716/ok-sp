"""历练战后奖励标记判断：仅消费帧和匹配回调，不发输入。"""
from src.daily_flow.modules.training_vision import Scene


def _right_chevron(mask):
    """确认朝右的白色尖括号，排除贴边亮块和反向箭头。"""
    import cv2
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask.astype('uint8'), connectivity=8)
    if count != 2:
        return False
    x, y, w, h, area = stats[1]
    if not (5 <= x <= 12 and 8 <= y <= 17 and 6 <= w <= 14 and 9 <= h <= 19
            and 24 <= area <= 70):
        return False
    rows, cols = mask[y:y+h, x:x+w].nonzero()
    # 尖端在中段右侧，上下两臂都要回到左侧；横线、竖线和左箭头不成立。
    upper = cols[rows < max(2, h//4)]
    lower = cols[rows >= h-max(2, h//4)]
    middle = cols[(rows >= h//3) & (rows < h-h//3)]
    return bool(upper.size and lower.size and middle.size
                and upper.mean() <= middle.mean()-2.5
                and lower.mean() <= middle.mean()-2.5)


def observe_reward_marker(frame, hit, edge_hit=None, evidence=None, *, near_hint=None,
                          masked_hit=None):
    def observed(source, point):
        if evidence is not None and point:
            evidence[source] = tuple(map(int, point))
        return point
    edge_hit = edge_hit or hit
    def world(find):
        return (find('hud_h',310,25,365,88,.84)
                and (find('hud_alt',1780,77,1895,135,.81) or find('hud_esc',1780,77,1895,135,.81)))

    original_world = world(hit)
    gray_world = original_world or world(edge_hit)
    # The fallback may only propose a bounded edge turn. It never supplies
    # the movement or claim UI state, and still needs both world HUD anchors.
    weak_edge_world = (edge_hit('hud_h',310,25,365,88,.75)
                       and edge_hit('hud_alt',1780,77,1895,135,.76))
    # A front-facing reward icon is distinct from the directional HUD.
    # Keep the fallback local to the center and require both shapes and HUD anchors.
    center = None
    if (gray_world or weak_edge_world
            or (edge_hit('hud_h',310,25,365,88,.70) and edge_hit('hud_alt',1780,77,1895,135,.75))):
        front = edge_hit('training_mark', 780,140,1140,330,.79)
        close = edge_hit('training_mark_close', 780,140,1140,330,.75) if front else None
        if front and close and max(abs(a-b) for a,b in zip(front,close)) <= 4:
            center = observed('in_frame_confirmed', front)
    if (not center and masked_hit is not None and (gray_world or weak_edge_world)):
        # 普通模板含深色背景，换到亮天空就成了低分。掩码只取模板里的亮色
        # 字形；仍需两个形态同时命中，且继续依赖主界面 HUD 锚点。
        front = masked_hit('training_mark', 780,140,1140,330,.84)
        close = masked_hit('training_mark_close', 780,140,1140,330,.79) if front else None
        if front and close and max(abs(a-b) for a,b in zip(front,close)) <= 4:
            center = observed('in_frame_confirmed', front)
    if not gray_world and not weak_edge_world:
        return Scene('reward_walk') if center else Scene()
    def edge(box):
        # Require both reward shapes on the very same icon. A quest diamond
        # can have a direction arrow as well; the arrow alone is not evidence.
        side = edge_hit('training_reward_side', *box, .82)
        marker = edge_hit('training_mark', *box, .88) if side else None
        return marker if marker and max(abs(a-b) for a,b in zip(side,marker)) <= 6 else None

    # Mirror the extra padding at the inward boundary so neither side clips the icon.
    left_box, right_box = (155,300,372,585), (1548,300,1765,585)

    def weak_edge(box):
        points = (edge_hit('training_reward_side', *box, .69),
                  edge_hit('training_mark', *box, .72),
                  edge_hit('training_mark_close', *box, .67))
        return points[1] if all(points) and all(
            max(abs(a-b) for a,b in zip(points[0], point)) <= 6 for point in points[1:]) else None

    left = observed('edge_left_strong', gray_world and edge(left_box))
    right = observed('edge_right_strong', gray_world and edge(right_box))
    if weak_edge_world:
        left = left or observed('edge_left_weak', weak_edge(left_box))
        right = right or observed('edge_right_weak', weak_edge(right_box))
    side = observed('side_candidate', hit('training_reward_side', 1510,305,1700,495,.82))

    def inner():
        point = observed('in_frame_mark', hit('training_mark', 360,140,1560,435,.88))
        if point:
            return point
        if masked_hit is not None:
            point = observed('in_frame_mark', masked_hit('training_mark', 360,140,1560,435,.84))
            if point:
                return point
        return observed('in_frame_close', hit('training_mark_close', 360,140,1560,435,.90))

    # Evidence only: a screen-edge vote can otherwise hide an in-frame match.
    # Do not use this extra observation to alter control decisions.
    marker = inner() if evidence is not None else None
    if left and (right or side):
        return Scene()
    if center:
        return Scene('reward_walk', reward_marker=center if original_world else None)
    if left:
        return Scene('reward_left_edge', reward_edge=left)
    if not original_world:
        return Scene('reward_right_edge', reward_edge=right) if right else Scene()
    if side:
        x, y = side
        box = x+18, y-24, x+48, y+15
        arrow = (hit('training_reward_right', *box, .70)
                 or hit('training_reward_arrow', *box, .70))
        white = frame[y-23:y+12,x+20:x+47,:3].min(axis=2) > 220
        if arrow and 18 <= white.sum() <= 86:
            return Scene('reward_right_edge', reward_edge=side)
        # 低对比背景仅放行高置信奖励图标旁的右箭头。沿用逐帧复核，
        # 只确认屏边右转，不据此前进、交互或领取。
        if (hit('training_reward_side', 1510,305,1700,495,.88) == side
                and _right_chevron(white)
                and hit('training_reward_right', *box, .63)):
            return Scene('reward_right_edge', reward_edge=side)
        if right:
            return Scene('reward_right_edge', reward_edge=right)
        # The original world HUD is confirmed, but the candidate is not.
        return Scene('reward_search_world')
    if right:
        return Scene('reward_right_edge', reward_edge=right)
    # 图标进视野后跟随其横向位置。只在正前方短按 W，绝不以等待时长推算移动。
    if evidence is None:
        marker = inner()
    if not marker and near_hint is not None and original_world:
        # 只复查同轮最近确认的近点。强光下两个不同形态模板必须落到同一局部位置。
        x, y = near_hint
        box = (max(665,x-180), max(135,y-140), min(1255,x+180), min(435,y+125))
        try:
            close = edge_hit('training_mark_close', *box, .64)
            side_mark = edge_hit('training_reward_side', *box, .72) if close else None
        except RuntimeError:
            close = side_mark = None  # 多个候选，不借机走动。
        if close and side_mark and max(abs(a-b) for a,b in zip(close,side_mark)) <= 6:
            observed('near_same_two_shapes', close)
            return Scene('reward_adjacent', reward_marker=close, reward_recovered=True)
    if not marker:
        return Scene('reward_world')
    dx = marker[0]-960
    if abs(dx) <= 180:
        return Scene('reward_walk', reward_marker=marker)
    if near_hint is not None and original_world and abs(dx) <= 295 and (
            abs(marker[0]-near_hint[0]) <= 180 and abs(marker[1]-near_hint[1]) <= 140):
        return Scene('reward_adjacent', reward_marker=marker)
    turn = 'right' if dx > 0 else 'left'
    return Scene('reward_'+turn+('_small' if abs(dx) < 340 else '_far'), reward_marker=marker)
