"""采集任务只发布轨迹快照。透明窗口的绘制与定位都在 Qt 主线程。"""
from collections import deque
from contextlib import contextmanager
from math import dist
from time import monotonic

from src.daily_flow.modules.gather_route import GENERIC

_widget = _live = None
recording_material = None
external_map = None
recording_session = None
map_request = None


def recording_snapshot():
    feed = _live
    data = feed.snapshot if feed else None
    return data if data and data[2] and data[2][0].get('recording') else None


class LiveTrail(deque):
    """已确认的底图点；None 是断笔，不把定位空档补成行走路线。"""
    def __init__(self):
        super().__init__(maxlen=500)
        self.previous = None

    def sample(self, stamp, pose):
        point = tuple(pose[:2]) if pose is not None else None
        if self and self.previous is not None:
            last_stamp, last = self.previous
            # 城市定位器连续两帧最多相差 18 个底图像素，超过 1 秒则重新定位。
            if point is None or stamp-last_stamp > 1. or dist(last,point) > 18.:
                if self[-1] != last:
                    self.append(last)
                self.append(None)
        self.previous = (stamp,point) if point is not None else None
        if point is not None and (not self or self[-1] is None or dist(self[-1],point) > 1.4):
            self.append(point)
        result = tuple(self)
        # 小幅移动也立即画到人物脚下，不让重复帧或原地转向堆满历史。
        return (result+(point,))[-self.maxlen:] if point is not None and self[-1]!=point else result


def paint_trail(p, project, trail):
    from PySide6.QtGui import QColor, QPainterPath, QPen
    if len(trail) < 2:
        return
    path = QPainterPath()
    start = True
    for point in trail:
        if point is None:
            start = True
        elif start:
            path.moveTo(project(point))
            start = False
        else:
            path.lineTo(project(point))
    for width,color in ((6,'#103137'),(3,'#52f2d1')):
        p.strokePath(path,QPen(QColor(color),width))


class Feed:
    def __init__(self, game, ground):
        self.game, self.ground = game, ground
        self.track = LiveTrail()
        self.snapshot = None

    def update(self, pose, goal, plan=()):
        stamp = monotonic()
        if pose is None:
            if goal is not None and self.snapshot is not None:
                last = self.snapshot[1]
                self.snapshot = stamp, last, (dict(goal[0], lost=True), *goal[1:]), plan, self.track.sample(stamp,None)
                return
            self.track.clear()
            self.snapshot = None
            return
        self.snapshot = stamp, pose, goal, plan, self.track.sample(stamp,pose)


def show(game, ground):
    global _live
    _live = Feed(game, ground)
    return _live.update


@contextmanager
def displaying(game, ground):
    try:
        yield show(game, ground)
    finally:
        hide()


class PatrolMap:
    """巡路定位来自本次落地拼图，和全局底图独立。"""
    def __init__(self, game, ground, route, spot):
        self.ground, self.route, self.spot = ground, route, spot
        self.publish = show(game, ground.ground)
        self.goal = self.plan = None
        self.recording = False

    def __call__(self, frame, t):
        from math import sin, cos, radians
        from src.daily_flow.modules.street_ground import SIDE, MAP_METRES
        at = self.ground(frame, t)
        if at is None:
            self.publish(None, self.goal, self.plan)
            return None

        def pixel(x, y):
            return SIDE/2+x/MAP_METRES, SIDE/2-y/MAP_METRES

        r = self.route
        x, y = r.origin
        angle = radians(r.axis)
        s, c = sin(angle), cos(angle)
        points = tuple(pixel(x+a*c+b*s, y-a*s+b*c) for a,b in r.path[r.index:])
        pose = (*pixel(*at[:2]), at[2])
        end = points[-1] if points else (pixel(x,y) if self.recording else pose[:2])
        item = dict(u=end[0], v=end[1], name=self.spot, planned=True,
                    patrol=True, capture=self.recording, keys='局部定位')
        self.goal = (item, r.offset+r.index, r.offset+len(r.path), MAP_METRES)
        self.plan = (points, points[0], False) if points else ()
        self.publish(pose, self.goal, self.plan)
        return at


def hide():
    global _live
    _live = None


def nearby_markers(item, here, unit):
    # 只参与浮窗绘制。距离为水平距离，不推断拾取状态或写入路线目标。
    reach = item.get('reach',50)
    return sorted((d,point) for point in item.get('markers',())
                  if (d := dist(here,point)*unit) <= reach)


def paint(p, image, snapshot):
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QColor, QPen, QPolygonF, QFont
    _, (x,y,angle), (item, index, total, unit), plan, trail = snapshot
    u, v = item['u'], item['v']
    meters = dist((x,y), (u,v))*unit
    zoom = min(2.25, 308/max(1,abs(u-x)), 166/max(1,abs(v-y)))
    cx, cy = (x+u)*.5, (y+v)*.5
    manual = item.get('manual')
    if item.get('planned') and plan:
        xs, ys = zip((x,y), (u,v), *plan[0], plan[1], *item.get('cluster_markers', ()))
        zoom = min(2.25,308/max(1,max(xs)-min(xs)),166/max(1,max(ys)-min(ys)))
        cx,cy = (min(xs)+max(xs))*.5,(min(ys)+max(ys))*.5
    if manual:
        markers = nearby_markers(item,(x,y),unit)
        points = [(x,y),*(pos for _,pos in markers)]
        if meters <= item.get('reach',50):
            points.append((u,v))
        xs,ys = zip(*points)
        zoom = min(2.25,314/max(1,max(xs)-min(xs)),172/max(1,max(ys)-min(ys)))
        cx,cy = (min(xs)+max(xs))*.5,(min(ys)+max(ys))*.5

    def xy(a,b):
        return QPointF(180+(a-cx)*zoom,137+(b-cy)*zoom)

    p.setRenderHint(p.RenderHint.Antialiasing)
    p.setRenderHint(p.RenderHint.SmoothPixmapTransform)
    p.fillRect(0,0,360,270,QColor('#10232b'))
    p.save()
    p.setClipRect(0,32,360,210)
    p.drawImage(QRectF(0,32,360,210),image,QRectF(cx-180/zoom,cy-105/zoom,360/zoom,210/zoom))
    p.fillRect(0,32,360,210,QColor(5,25,32,73))
    a,b = xy(x,y),xy(u,v)
    cluster = item.get('cluster_markers') or ()
    for marker in cluster:
        point = xy(*marker)
        p.setPen(QPen(QColor('#8fe9ff'),1.6))
        p.setBrush(QColor('#2b6674'))
        p.drawEllipse(point,4,4)
    paint_trail(p, lambda point:xy(*point), trail)
    p.setPen(QPen(QColor('#ffcf68'),2,Qt.PenStyle.DashLine))
    label = '等待下一段' if item.get('patrol') else '目标方向'
    end = a
    if plan:
        route, aim, escaping = plan
        if item.get('planned'):
            line = [a]+[xy(*point) for point in route]
            left = sum(dist(m,n) for m,n in zip(((x,y),*route),route))*unit
            label = f'绕行 {left:.1f} 米' if escaping else f'剩余 {left:.1f} 米'
        elif len(route) > 1:
            # 从距离人物最近的路径点开始绘制，避免显示已走过的计划段。
            i = min(range(len(route)), key=lambda k: dist((x,y), route[k]))
            line = [a]+[xy(*point) for point in route[i+1:]]
            label = '局部规划'
        else:
            line = [a, xy(*aim)]
            if escaping or dist(aim,(u,v)) > 1:
                label = '绕行方向'
        end = line[-1]
        if len(line) > 1:
            p.setPen(QPen(QColor('#ffcf68'),2.6,Qt.PenStyle.DashLine))
            p.drawPolyline(QPolygonF(line))
        p.setPen(QPen(QColor('#ffe6ac'),1.5,Qt.PenStyle.DotLine))
    if manual:
        if item.get('departure'):
            port = item['departure'].split(' · ')
            text = '起点  '+(' · '.join(port[1:-1]) or port[0])
            p.setPen(QColor('#e0f0ff'))
            p.fillRect(7,38,min(345, p.fontMetrics().horizontalAdvance(text)+18),24,QColor(9,29,42,225))
            p.drawText(14,55,text[:25])
        p.setPen(QPen(QColor('#d3ebff'),1.5))
        p.setBrush(QColor('#3d86eb'))
        p.drawRect(QRectF(b.x()-4,b.y()-4,8,8))
        if markers:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor('#ffde82'),1.6))
            p.drawEllipse(xy(*markers[0][1]),10,10)
            p.setPen(QPen(QColor('#422b12'),1.5))
            p.setBrush(QColor('#ffd457'))
            for _,point in markers:
                p.drawEllipse(xy(*point),4,4)
    else:
        if not item.get('planned'):
            p.drawLine(end,b)
        elif plan:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor('#ffffff'),1.6))
            p.drawEllipse(xy(*plan[1]),4,4)
        p.setPen(QPen(QColor('#ffcf68'),2))
        p.setBrush(QColor('#3e3323'))
        p.drawEllipse(b,8,8)
        p.setBrush(QColor('#ffcf68'))
        p.drawEllipse(b,3,3)
    if not item.get('lost'):
        p.translate(a)
        p.rotate(angle)
        p.setBrush(QColor('#59ffe2'))
        p.setPen(QPen(QColor('#092a31'),2))
        p.drawPolygon(QPolygonF([QPointF(0,-13),QPointF(9,9),QPointF(0,5),QPointF(-9,9)]))
    p.restore()
    font = QFont('Microsoft YaHei')
    font.setPixelSize(14)
    font.setBold(True)
    p.setFont(font)
    p.setPen(QColor('#effffb'))
    if item.get('lost'):
        p.setPen(QColor('#ffcf68'))
        p.drawText(12,22,'定位中断 · 等待重新确认')
        return
    if item.get('patrol'):
        title = '录制 · 距起点' if item['capture'] else '巡路 · 距段末'
        p.drawText(12,22,f'{title}   {str(item["name"])[:8]}')
    elif item.get('replay'):
        p.drawText(12,22,f'回放 {item["name"]} · 第{item["replay"]}号线  {index}/{total}')
    elif item.get('recording'):
        p.drawText(12,22,f'录制 {item["name"]} · 第{item["recording"]}号线')
    else:
        name = item['name'][:13]
        if item.get('id'):
            name += f' #{item["id"]}'
        p.drawText(12,22,f'{name}   {index}/{total}')
    p.setPen(QColor('#ffcf68'))
    if manual and item['name'] == GENERIC:
        p.drawText(224,22,'手动录制')
    elif manual:
        p.drawText(224,22, f'{len(markers)} 点 · 最近 {markers[0][0]:.1f} 米' if markers
                   else f"{item.get('reach',50)} 米内无点位")
    else:
        p.drawText(280,22,f'{meters:.1f} 米')
    font.setPixelSize(12)
    p.setFont(font)
    p.setPen(QColor('#73efdb'))
    if item.get('capture'):
        p.drawText(12,261,'实线  已走轨迹       F10 保存             局部定位')
        return
    if item.get('replay'):
        p.drawText(12,261,'定位估算   F10 停止')
        label = '录制路线'
    elif item.get('recording'):
        p.drawText(12,261,'F7 保存  F10 停止' if item.get('manual') else 'F7 下一点  F10 停止')
        label = '参考路线' if plan and plan[0] else '目标方向'
    else:
        p.drawText(12,261,'实线  已走轨迹')
    p.setPen(QColor('#ffcf68'))
    if manual:
        if item['name'] != GENERIC:
            p.drawText(126,261,'● 采集物')
        p.setPen(QColor('#91c1ff'))
        p.drawText(187,261,'■ 起点')
    else:
        p.drawText(130,261,'虚线  '+label)
    p.setPen(QColor('#edffff'))
    keys = item.get('keys','↑ 北').replace('SHIFT','⇧').replace('SPACE','空格')
    p.drawText(244,261,keys[:15])


def install(open_map):
    global _widget
    if _widget is not None:
        return
    import win32gui as gui
    import win32con
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QImage,QPainter
    from PySide6.QtWidgets import QWidget

    class Map(QWidget):
        def __init__(self):
            super().__init__(None, Qt.Tool|Qt.FramelessWindowHint|Qt.WindowStaysOnTopHint|
                             Qt.WindowTransparentForInput|Qt.WindowDoesNotAcceptFocus)
            self.setAttribute(Qt.WA_ShowWithoutActivating)
            self.setAttribute(Qt.WA_TransparentForMouseEvents)
            self.setWindowTitle('ok-sp 采集地图')
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.refresh)
            self.timer.start(120)
            self.source = self.image = self.data = None

        def refresh(self):
            global map_request
            if map_request is not None:
                task,material,reach = map_request
                map_request = None
                if material == recording_material:
                    try:
                        open_map(task,material,reach,automatic=True)
                    except Exception as error:
                        task.log_warning(f'独立地图打开失败，仍保留录制浮窗 · {error}')
            try:
                feed = _live
                data = feed.snapshot if feed else None
                separate = (external_map is not None and external_map.isVisible()
                            and not external_map.isMinimized() and data and data[2]
                            and data[2][0].get('recording')
                            and data[2][0].get('name') == external_map.material)
                if separate or not data or monotonic()-data[0]>1 or gui.GetForegroundWindow()!=feed.game:
                    self.hide()
                    self.source = self.image = self.data = None
                    return
                if self.source is not feed:
                    self.source = feed
                    g = feed.ground
                    self.image = QImage(g.data,g.shape[1],g.shape[0],g.strides[0],QImage.Format_Grayscale8)
                self.data = data
                _,_,w,h = gui.GetClientRect(feed.game)
                x,y = gui.ClientToScreen(feed.game,(0,0))
                width = round(w*.205)
                if not self.isVisible():
                    self.show()
                gui.SetWindowPos(int(self.winId()),win32con.HWND_TOPMOST,x+w-width-round(w*.02),
                                 y+round(h*.21),width,round(width*.75),win32con.SWP_NOACTIVATE)
                self.update()
            except Exception:
                self.hide()

        def paintEvent(self, event):
            if self.data:
                p = QPainter(self)
                try:
                    p.scale(self.width()/360,self.height()/270)
                    paint(p,self.image,self.data)
                finally:
                    p.end()
    _widget = Map()
