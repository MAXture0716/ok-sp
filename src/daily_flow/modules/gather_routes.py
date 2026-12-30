"""只保存自己走过的采集路线。面向巡逻点，以传送落点为原点，单位米。"""
from datetime import datetime
import json
from math import dist, floor, isfinite
import re

from src.atomic_io import atomic_write_bytes
from src.daily_flow.modules.street_ui import SPOTS

FILE = 'gather-routes.json'
SPOT = {str(spot): spot for spot in SPOTS}
BUILTIN = {}  # 只收自己在游戏里走过、录下并核对的路线。
DATE = '%Y-%m-%d %H:%M:%S'
ITEM = r'[\u3400-\u9fff·]+'


def now():
    return datetime.now().strftime(DATE)


def clean(points):
    """走回一米内就剪掉中间那一圈。拾取和空格前后的路分开剪，保留两端。"""
    # 按 1 米网格建索引：保留下来的点两两相距超过 1 米，同一格及周围 3×3 格里
    # 至多十几个候选。仍取满足距离<=1 的最小下标，与逐点回扫的剪法完全一致。
    kept, start = [], 0
    cells = None

    def key_of(pos):
        return floor(pos[0]), floor(pos[1])

    for point in points:
        pos = point['位置']
        best = None
        last = len(kept) - 1  # 只查 [start, len(kept)-2]，末点不参与剪枝
        if last - start <= 64:  # 短段直接回扫，比查网格常数更小；网格到长段才建
            for i in range(start, last):
                if dist(kept[i]['位置'], pos) <= 1:
                    best = i
                    break
        else:
            if cells is None:
                cells = {}
                for i in range(start, len(kept)):  # 含末点，截断时要能从索引里删掉它
                    cells.setdefault(key_of(kept[i]['位置']), []).append(i)
            x, y = key_of(pos)
            # 浮点舍入会让 dist<=1 的点落在相距 2 的格子里（如 -1e-17 与 1.0），
            # 邻域取 5×5 覆盖到 ±2 格，既不移动网格边界也不放宽 1 米判定。
            for dx in (-2, -1, 0, 1, 2):
                for dy in (-2, -1, 0, 1, 2):
                    for i in cells.get((x + dx, y + dy), ()):
                        if start <= i < last and (best is None or i < best) and dist(kept[i]['位置'], pos) <= 1:
                            best = i
        if best is not None:
            if cells is not None:
                for i in range(best + 1, len(kept)):
                    cell = key_of(kept[i]['位置'])
                    bucket = cells[cell]
                    if bucket[-1] == i:
                        bucket.pop()
                    else:
                        bucket.remove(i)
                    if not bucket:
                        del cells[cell]
            del kept[best + 1:]
        if point.get('拾取') or '空格' in point:
            start = len(kept)
            cells = None  # 新的一段从空索引开始重建，旧段下标不再参与扫描
        if cells is not None:
            cells.setdefault(key_of(pos), []).append(len(kept))
        kept.append(point)
    return kept


def position(xy):
    return isinstance(xy, list) and len(xy) == 2 and all(type(v) in (float, int) and -1000 < v < 1000 for v in xy)


def valid_track(points):
    if not isinstance(points, list) or len(points) < 2:
        return False
    for i, point in enumerate(points):
        xy = point['位置']
        if not position(xy):
            return False
        if (i == 0 and xy != [0, 0]) or (i and dist(xy, points[i-1]['位置']) > 5):
            return False
        if not isinstance(point.get('拾取', []), list):
            return False
        for name, count in point.get('拾取', []):
            if not re.fullmatch(ITEM, name) or type(count) is not int or count <= 0:
                return False
        if '空格' in point:
            mark = point['空格']
            if (not position(mark['位置']) or dist(xy, mark['位置']) > 1
                    or type(mark['朝向']) not in (int, float) or not -180 <= mark['朝向'] <= 180
                    or type(mark.get('翻越', False)) is not bool):
                return False
    return True


def valid(road):
    if road['巡逻点'] not in SPOT:
        return False
    datetime.strptime(road['日期'], DATE)
    seconds = road.get('录制秒数', 0)
    return (type(seconds) in (int, float) and 0 <= seconds and isfinite(seconds)
            and valid_track(road['轨迹']) and ('原始轨迹' not in road or valid_track(road['原始轨迹'])))


class Routes:
    def __init__(self, path):
        self.path = path
        try:
            self.raw = path.read_bytes()
        except FileNotFoundError:
            self.raw = None
            self.saved, self.last = {}, {}
            return
        except OSError as error:
            raise RuntimeError('无法读取采集路线，已保留原文件') from error
        try:
            data = json.loads(self.raw.decode('utf-8'))
            self.saved, self.last = data['路线'], data['上次走完']
            if (type(data['版本']) is not int or data['版本'] != 1 or not isinstance(self.saved, dict)
                    or not isinstance(self.last, dict)):
                raise ValueError
            for name, road in self.saved.items():
                if not name.strip() or re.search(r'[<>\r\n]', name) or name in BUILTIN or not valid(road):
                    raise ValueError
            for stamp in self.last.values():
                datetime.strptime(stamp, DATE)
        except (KeyError, ValueError, TypeError, OverflowError, RecursionError) as error:
            raise RuntimeError('采集路线文件损坏，已保留原文件') from error

    @property
    def all(self):
        return {**BUILTIN, **self.saved}

    def description(self, name):
        return f'{name}，上次走完时间为{self.last[name]}' if name in self.last else f'{name}，还没走过'

    def save(self):
        data = dict(版本=1, 位置说明='从落点面向巡逻点，依次为向右、向前的米数', 路线=self.saved, 上次走完=self.last)
        try:
            if (self.path.read_bytes() if self.path.exists() else None) != self.raw:
                raise RuntimeError('采集路线文件已变动，已保留原文件')
            raw = json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8')
            atomic_write_bytes(self.path, raw)
            self.raw = raw
        except OSError as error:
            raise RuntimeError('无法保存采集路线，已保留原文件') from error


def import_patrol(source, destination):
    """合并玩家选中的巡逻路线包，不导入他人的运行记录，不覆盖同名路线。"""
    if not source.is_file() or source.stat().st_size > 32*1024*1024:
        raise ValueError('请选用不超过 32 MB 的巡逻点路线文件')
    incoming = Routes(source)
    current = Routes(destination)
    added = []
    for name, road in incoming.saved.items():
        if road in current.saved.values():
            continue
        label = name
        n = 2
        while label in current.all or label in current.last:
            label = f'{name}（{n}）'
            n += 1
        current.saved[label] = road
        added.append(label)
    if added:
        current.save()
    return added


def export_patrol(source, names, destination):
    if not names:
        raise ValueError('请先勾选要导出的巡逻点路线')
    if destination.exists():
        raise ValueError('请使用新文件名，避免覆盖已有文件')
    original = Routes(source)
    if any(name not in original.saved for name in names):
        raise ValueError('请只勾选已保存的巡逻点路线')
    package = Routes(destination)
    package.saved = {name:original.saved[name] for name in names}
    package.save()
