"""采集地图的只读机关、箱子索引与独立的个人标记。无游戏动作和联网依赖。"""
import csv
from dataclasses import dataclass
import hashlib
import io
import json
from math import dist
from pathlib import Path
import re

from src.atomic_io import atomic_write_json
from src.daily_flow.modules import atlas_points


# SvinoPonos 69f7adee，用户在本机主动选择。资料、原始提示和答案均不随程序分发。
CSV_SHA = '120709a798bceda49927c24d7e6fc55f1f41cd6799e1b190162f49e79e5186a4'
LICENSE_SHA = '61cfbbf4deb18325160679c45ba72322e766824f5a0f64422f0f5bb0bd41fc19'
BOXES = {2: '基础宝箱', 3: '精工宝箱', 4: '珍藏宝箱', 16: '节庆宝箱'}
PUZZLES = {
    5: ('锁箱', '核对箱旁的数字线索，保留开头的零。'),
    7: ('墙壁迷宫', '寻找可操控的墙面部件，核对入口和出口。'),
    8: ('灯光校准', '查找目标灯具并对照现场提示。'),
    9: ('街景复现', '找街景中的参照物，核对观察位置和视角。'),
    10: ('电网', '找电激核心和对应底座，检查电网是否关闭。'),
    19: ('失控电胞', '先观察移动方向，再对准目标尝试抓取。'),
    48: ('极锥重启', '核对极锥附近的交互装置和重启状态。'),
    53: ('古迹修复', '核对古迹缺口和待复原的部件。'),
    59: ('电门', '找电激核心和底座，液银搬运后核对门是否打开。'),
}
ZONES = {
    'Центральный тороид': '中央环区', 'Северный церковный квартал': '北教堂区',
    'Феликс': '菲利克斯区', 'Южный церковный квартал': '南教堂区', 'Луг': '丰草区',
    'Первая корона': '第一冠区', 'Набережная': '临河区', 'Мостовой форпост': '桥头岗区',
    'Страж': '守卫区', 'Финансовый квартал': '金融区', 'Бутик': '精品店区',
    'Квартал филиала UMI': 'UMI 分部区',
}
NEARBY = 36  # 地图像素。邻近仅供参考，不构成因果、楼层或到达证据。


class ClueError(ValueError):
    """可直接向用户显示的诊断，不含路径或资料内容。"""


@dataclass(frozen=True)
class Marker:
    key: str
    kind: int
    zone: str
    uv: tuple[float, float]
    code: str
    access: str

    @property
    def name(self):
        return BOXES[self.kind] if self.kind in BOXES else PUZZLES[self.kind][0]

    @property
    def hint(self):
        return '现场核对箱子和开启条件。' if self.kind in BOXES else PUZZLES[self.kind][1]

    @property
    def completion(self):
        return '已开启' if self.kind in BOXES else '已解谜'


def _access(text):
    for pattern, label in ((r'roof', '屋顶'), (r'window|inside of the house', '窗边或室内'),
                           (r'balcony|climb tower|ascent device|grapple point|upstairs', '高处或楼上'),
                           (r'stairs', '楼梯附近')):
        if re.search(pattern, text, re.I):
            return label
    return '楼层未知'


def _verified_bytes(path, limit, expected):
    if str(path.drive).startswith('\\\\'):
        raise ClueError('请选择本机文件。')
    source = atlas_points.checked_file(path.parent, path, limit)
    with source.open('rb') as stream:
        data = stream.read(limit + 1)
    if len(data) > limit or hashlib.sha256(data).hexdigest() != expected:
        raise ClueError('点位或许可文件与核对版本不符。')
    return data


def _read(raw, grid):
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig'), newline=''), strict=True)
    header = reader.fieldnames or []
    required = {'id', 'x', 'y', 'type_id', 'zone', 'status', 'layer', 'sources', 'hint'}
    if len(set(header)) != len(header) or not required.issubset(header):
        raise ClueError('点位表头缺失或重复。')
    markers, anchors, seen = {}, [], set()
    for row in reader:
        if None in row or None in row.values():
            raise ClueError('点位行不完整。')
        key = row['id']
        if not re.fullmatch('[1-9][0-9]{0,12}', key) or key in seen:
            raise ClueError('点位编号无效或重复。')
        seen.add(key)
        sources = row['sources'].split(';')
        if len(sources) != len(set(sources)) or not set(sources) <= {'tracker', 'silverpalace.gg', 'wiki'}:
            raise ClueError('点位来源不符。')
        if row['layer'] != 'surface' or row['status'] == 'removed_on_tracker':
            continue
        kind = int(row['type_id'])
        uv = float(row['x']), float(row['y'])
        if not grid.contains(*uv):
            raise ClueError('点位超出地图范围。')
        if kind == 124:
            anchors.append(uv)
        elif (kind in PUZZLES or kind in BOXES) and row['status'] == 'verified' and 'tracker' in sources:
            # 只提取唯一四位候选，不展示、复制或执行来源提示文本。
            hint = row['hint']
            codes = re.findall(r'(?<![0-9])[0-9]{4}(?![0-9])', hint) if kind == 5 else []
            code = codes[0] if len(codes) == 1 else ''
            marker = Marker('SP' + key, kind, ZONES.get(row['zone'], '未分类'), uv, code, _access(hint))
            markers[marker.key] = marker
    return markers, anchors


def _check_alignment(pack, anchors):
    path = atlas_points.table_path(pack.root, '10', 'c_maplandmark')
    local = [pack.grid.world_to_map(*atlas_points.pos(row['Position'])[:2])
             for row in atlas_points.rows(path, required=('Position',))]
    if len(local) != 19 or len(anchors) != len(local):
        raise ClueError('无法核对完整的地标。')
    matched = set()
    for point in anchors:
        nearby = [n for n, pos in enumerate(local) if dist(pos, point) < .1]
        if len(nearby) != 1 or nearby[0] in matched:
            raise ClueError('地标与本机底图不匹配。')
        matched.add(nearby[0])


def load(pack, ground, source):
    """复用采集窗口已加载的地图。只认可指定版本的本地 CSV 和同目录许可。"""
    source = Path(source).absolute()
    if source.name != 'markers_merged.csv' or pack.grid.size != (6144, 4096) or len(pack.grid.tiles) != 24:
        raise ClueError('需要地面地图及对应的 markers_merged.csv。')
    _verified_bytes(source.with_name('LICENSE'), 8192, LICENSE_SHA)
    items, anchors = _read(_verified_bytes(source, 1024 * 1024, CSV_SHA), pack.grid)
    _check_alignment(pack, anchors)
    digest = hashlib.sha256(CSV_SHA.encode('ascii'))
    digest.update(ground)
    digest.update(repr((pack.grid.center_world, pack.grid.center_px, pack.grid.units_per_px)).encode('ascii'))
    return Catalog(items, pack.root.parent / ('clue_progress_' + digest.hexdigest() + '.json'))


class Catalog:
    """手动进度仅用于浏览，既不读取也不写入游戏任务的待核验记录。"""
    def __init__(self, items, path):
        self.items = items
        self.path = path
        self.arrived, self.completed = self._load()

    def _load(self):
        if not self.path.exists():
            return set(), set()
        path = atlas_points.checked_file(self.path.parent, self.path, 256 * 1024)
        try:
            data = json.loads(path.read_text('utf-8'))
        except (ValueError, RecursionError):
            raise ClueError('本机标记异常，已保留原文件。') from None
        if (not isinstance(data, dict) or set(data) != {'arrived', 'completed'} or
                any(not isinstance(keys, list) or not all(isinstance(k, str) and k in self.items for k in keys)
                    for keys in data.values())):
            raise ClueError('本机标记异常，已保留原文件。')
        return set(data['arrived']), set(data['completed'])

    def mark(self, key, arrived, completed):
        if key not in self.items or type(arrived) is not bool or type(completed) is not bool:
            raise ClueError('未知点位或标记无效。')
        if self._load() != (self.arrived, self.completed):
            raise ClueError('其他窗口已修改标记，请重新打开。')
        visited, done = self.arrived - {key}, self.completed - {key}
        if arrived:
            visited.add(key)
        if completed:
            done.add(key)
        atomic_write_json(self.path, dict(arrived=sorted(visited), completed=sorted(done)))
        self.arrived, self.completed = visited, done

    def search(self, text='', kind='', unfinished=False, pose=None):
        text = text.strip().casefold()
        rows = [p for p in self.items.values()
                if (not kind or kind == p.name or (kind == '有四位线索' and p.code))
                and (not unfinished or p.key not in self.completed)
                and text in ' '.join((p.key, p.name, p.zone, p.access, p.code)).casefold()]
        return sorted(rows, key=lambda p: dist(p.uv, pose[:2])) if pose is not None else rows

    def related(self, marker):
        candidates = [p for p in self.items.values() if p.key != marker.key
                      and dist(p.uv, marker.uv) <= NEARBY]
        return sorted(candidates, key=lambda p: dist(p.uv, marker.uv))
