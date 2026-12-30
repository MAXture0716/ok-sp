"""AGY V5 离线路线。只读坐标和编号，入口与材料以当前本地表为准。"""
import json
from math import dist, isfinite
from pathlib import Path

from src.daily_flow.modules.harvest_cluster import ClusterCandidate, ClusterLeg, ClusterPlan
from src.daily_flow.modules.harvest_nav import ROOT, UNIT
from src.daily_flow.modules.harvest_tour import checked_path


DEFAULT_SOURCE = ROOT / 'v5' / 'harvest_v5.json'


def plans(material, pending, ports, reach, *, source=None):
    source = DEFAULT_SOURCE if source is None else Path(source)
    rows = json.loads(source.read_text('utf8')).get(str(reach), {}).get(material, ())
    targets = {str(p['id']): p for p in pending}
    entrances = {str(p['id']): (p, pos) for p,pos in ports}
    result = []
    used = set()
    for title, code, segments in rows:
        if code not in entrances:
            continue
        entry, origin = entrances[code]
        legs = []
        for main, passing, raw in segments:
            path = tuple(map(tuple,raw))
            if not path or any(len(p)!=2 or not all(map(isfinite,p)) for p in path):
                continue
            # 顺路点拆成独立到达判断，不能仅凭经过规划线记为已采集。
            stops = []
            for key in passing:
                if key in targets:
                    target = targets[key]
                    i = min(range(len(path)), key=lambda i: dist(path[i],(target['u'],target['v'])))
                    stops.append((i,key))
            start = 0
            for end,key in sorted(stops)+[(len(path)-1,main)]:
                if key in used or key not in targets:
                    continue
                target = targets[key]
                if dist([entry[k] for k in 'xyz'], [target[k] for k in 'xyz']) > reach*100:
                    continue
                part = path[start:end+1]
                steps = [dist(a,b)*UNIT for a,b in zip(part,part[1:])]
                if max(steps,default=0)>2:
                    continue
                legs.append(ClusterLeg(target,part[0],part,part[-1],sum(steps)))
                used.add(key)
                start = end
        if legs:
            candidate = ClusterCandidate(entry,origin,tuple(legs),(),sum(l.distance_m for l in legs),0.)
            result.append(ClusterPlan('V5 '+title,tuple(l.target for l in legs),candidate,()))
    return result


def path_from(leg, here, radius, planner=None):
    # 落点漂移、上一段未走完时交回实时规划。
    if dist(here,leg.start_uv)*UNIT > 2:
        return None
    target = leg.target
    center = (target['u'],target['v'])
    path = (here, *leg.path_uv)
    if dist(leg.approach_uv,center)*UNIT <= radius:
        return path
    # 保留 V5 绕行，只允许按实际靠近半径补一小段有地图依据的路。
    if planner is None:
        return None
    result = planner(leg.approach_uv,target,target['z'],radius)
    tail, _ = checked_path(result, leg.approach_uv, target, UNIT, radius, 5)
    if not tail:
        return None
    return (*path, *tail[1:])
