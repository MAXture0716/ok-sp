"""从已核实的室外图钉出发，试走并录下一段。只操作移动键，不交互、不上传。"""
from math import dist
from time import monotonic, sleep

from . import gather_motion, gather_route, gather_track, harvest_materials, harvest_walk
from .harvest_run import uv, visible_materials

APPROACH_M = 2.


def nearby(session, material):
    """按本次落地位置选同层近点，不把整张地图里的目标串成自动路线。"""
    title = session.current_landing()
    entry = next((p for p, _ in session.ports if p['title'] == title and p['kind'] == 'pin'), None)
    if not entry:
        raise RuntimeError('请在已解锁的室外图钉落地后站定，未能确认起点')
    origin = session.pose[:2]
    pool = harvest_materials.breakthrough_materials().get(material, ())
    def metres(p):
        return dist(uv(p), origin)*session.unit
    choices = [p for p in visible_materials(material, pool)
               if abs(p['z']-entry['z']) <= 200 and 5 <= metres(p) <= 22]
    if not choices:
        raise RuntimeError('附近没有高度相近且相距 5 至 22 米的该材料，未移动')
    return entry, min(choices, key=metres)


def record_nearby(session, material, line_number):
    """记录真实轨迹。目标最多一个，脱离起点或短时无法接近便停止，不保留半条路线。"""
    slot = session.free_slot(1)
    entry, target = nearby(session, material)
    tracker = gather_track.GuidedTracker()
    record = gather_route.Recorder(tracker)
    unit = session.unit
    origin = session.pose[:2]
    goal = target['u']*unit, -target['v']*unit
    deadline = monotonic()+20
    session.note(f'试录 {material} · {entry["landmark"]} · 距目标 {dist(origin, uv(target))*unit:.1f} 米')
    with gather_motion.Capture(session.native, slot, entry['title'], target) as motion:
        def read(*, final=False):
            session.check()
            local = tracker.read(session)
            if monotonic() >= deadline:
                raise RuntimeError('短程录制超时，未保存')
            if local is None or tracker.atlas is None:
                motion.feed(None, len(record.points)-1)
                return None
            u, v, yaw = tracker.atlas
            if dist((u, v), origin)*unit > 26:
                raise RuntimeError('已超出短程录制范围，未保存')
            if not motion.world and dist((u, v), origin)*unit > .85:
                raise RuntimeError('已离开传送落点，未开始录制')
            record.add(local, final=final)
            if record.metres > 36:
                raise RuntimeError('已超出短程录制范围，未保存')
            motion.feed_guided(session, tracker, local, len(record.points)-1)
            return u*unit, -v*unit, yaw

        walker = harvest_walk.Walker(session.task, session.native, session.lease, read, session.note)
        if not walker.go(goal, APPROACH_M):
            raise RuntimeError('无法接近短程目标，未保存')
        # 松键后的惯性和回弹不能当成到达。用连续两次定位核对终点。
        sleep(.35)
        last = read()
        sleep(.16)
        end = read(final=True)
        if (not last or not end or dist(last[:2], end[:2]) > .45
                or any(dist(p[:2], goal) > APPROACH_M for p in (last, end))):
            raise RuntimeError('未能确认短程终点，未保存')
        data = record.finish()
        data.update(material=material, line_number=line_number, destination=entry['title'])
        data = motion.finish(data)
        if any(e['action'] in ('jump', 'sprint') for e in data['events']):
            raise RuntimeError('短程试录检测到额外跳跃或冲刺，未保存')
    gather_route.validate(data)
    session.check()
    if session.free_slot(slot) != slot:
        raise RuntimeError('录制编号已占用，未覆盖')
    gather_route.store(slot, '轨迹', data)
    session.note(f'已保存第 {line_number} 号线 · {record.metres:.1f} 米 · {len(record.points)} 点，未核验拾取')
    return slot
