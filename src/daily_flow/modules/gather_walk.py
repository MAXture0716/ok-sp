"""采集路点相隔约一米。每次只看通往下一次拾取或空格的这一段。"""
from math import atan2, degrees, dist

from src.daily_flow.modules.marker_walk import wrap
from src.daily_flow.modules.street_routes import Route, _foot
from src.daily_flow.modules.street_way import Way

AHEAD = 6       # 直段上最多看前面多少米


class Trail(Route):
    def __init__(self, say):
        super().__init__(None, None, say)
        self.blocked = []
        self.offset = 0

    def join(self, here):
        """被挤开后沿路往前找十五米。走回路上才改进度，避免每帧又往前跳十五米。返回路上离得最近的是第几段和那一点。"""
        best = self.index
        foot = _foot(self.path[best-1], self.path[best], here)
        if dist(here, foot) > .9:
            left = 15-dist(foot, self.path[best])
            for i in range(best+1, len(self.path)):
                a, b = self.path[i-1], self.path[i]
                left -= dist(a, b)
                if left < 0:
                    break
                near = _foot(a, b, here)
                if dist(near, here) < dist(foot, here):
                    best, foot = i, near
            if dist(here, foot) <= .9:
                self.index = best
        return best, foot

    def ahead(self, i, foot, here, reach):
        """从路上离人最近的那一点往前看几步，朝那里斜着并回路上。直着走回最近的一点会冲过头，一路左右来回摆。

        只看过去大致直的一段：中间的点偏了 .65 米以上就停在拐角，不抄近路。"""
        goal, walked, passed = foot, 0., []
        for step, before in zip(self.path[i:], [foot, *self.path[i:]]):
            if reach is not None and dist(here, step) > reach:
                break
            walked += dist(before, step)
            if walked > AHEAD and passed or any(dist(p, _foot(foot, step, p)) > .65 for p in passed):
                break
            goal = step
            passed.append(step)
        return goal

    def turn(self, at, blocked=False, nearby=True):
        here = self.local(at)
        goal = self.next_goal(here)
        if goal is None:
            return None
        return wrap(degrees(atan2(goal[0]-here[0], goal[1]-here[1]))+self.axis-at[2])

    def next_goal(self, here, *, reach=None):
        """与录制巡逻共用投影、进度和拐角约束，使用调用方坐标系。"""
        i, foot = self.join(here)
        if dist(here, foot) <= .9:
            while dist(here, self.path[self.index]) <= .9:
                self.index += 1
                if self.index == len(self.path):
                    self.path = []
                    return None
            i, foot = self.index, here
        # 规划采集按玩家位置限制按键目标距离，不能把六米路程误当六米斜线。
        if reach is not None and dist(here, foot) > reach:
            return foot  # 让调用方按原限距松键退出。
        return self.ahead(i, foot, here, reach)


class TrailWay(Way):
    def __init__(self, route):
        super().__init__()
        self.route = route

    def _slow_side(self, t, at):
        return 0        # 录的路要贴着走，撞上先试跳，不往旁边斜着绕

    def blocked(self, t, at):
        if super().blocked(t, at):
            self.route.blocked.append(self.route.offset+self.route.index)
            # 采集要贴着原路走，撞上后沿墙滑出去也要先试跳。
            self.stalled = True
            return True
        return False
