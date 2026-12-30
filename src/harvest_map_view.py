"""助手内的只读材料地图。浏览与定位均不发送游戏输入。"""
import csv
from math import dist
from threading import Event, Thread
from time import sleep, monotonic
from src import harvest_overlay
from PySide6.QtCore import Qt, QPointF, QRectF, QTimer, QSignalBlocker
from PySide6.QtGui import QImage, QPainter, QPen, QColor, QPolygonF
from PySide6.QtWidgets import (QDialog, QApplication, QVBoxLayout, QHBoxLayout, QLabel,
                               QPushButton, QListWidget, QListWidgetItem, QWidget, QMessageBox,
                               QFileDialog, QLineEdit, QComboBox, QCheckBox)
from src.daily_flow.modules import harvest_run as h


def _markers(material):
    if material == harvest_overlay.GENERIC:
        return []
    pool = h.harvest_materials.breakthrough_materials().get(material, ())
    return [h.uv(t) for t in h.visible_materials(material, pool)]


class Canvas(QWidget):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.drag = None
        self.setMinimumSize(310,240)
        self.setCursor(Qt.OpenHandCursor)

    def xy(self, point):
        return QPointF(self.width()/2+(point[0]-self.owner.center[0])*self.owner.zoom,
                       self.height()/2+(point[1]-self.owner.center[1])*self.owner.zoom)

    def paintEvent(self, _):
        m = self.owner
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        w,hgt = self.width(),self.height()
        x,y = m.center
        p.fillRect(self.rect(),QColor('#15252e'))
        p.drawImage(QRectF(self.rect()),m.image,QRectF(x-w/2/m.zoom,y-hgt/2/m.zoom,w/m.zoom,hgt/m.zoom))
        p.fillRect(self.rect(),QColor(10,32,45,108))
        center = self.xy(m.focus)
        radius = m.reach/m.unit*m.zoom
        p.setPen(QPen(QColor('#6ddbcc'),1.4,Qt.DashLine))
        p.setBrush(QColor(43,215,186,22))
        p.drawEllipse(center,radius,radius)
        harvest_overlay.paint_trail(p,self.xy,m.track)
        self.paint_points(p)
        if m.pose:
            p.save()
            p.translate(self.xy(m.pose))
            p.rotate(m.pose[2])
            p.setBrush(QColor('#59ffe2'))
            p.setPen(QPen(QColor('#092a31'),2))
            p.drawPolygon(QPolygonF([QPointF(0,-14),QPointF(10,10),QPointF(0,5),QPointF(-10,10)]))
            p.restore()
        p.setPen(QColor('#efffff'))
        p.setBrush(Qt.NoBrush)
        p.drawText(14,24,'↑ 北')
        text = m.caption or '滚轮缩放  ·  拖动浏览  ·  点选传送点'
        text = p.fontMetrics().elidedText(text,Qt.ElideRight,w-45)
        p.fillRect(12,hgt-36,p.fontMetrics().horizontalAdvance(text)+18,26,QColor(10,24,34,225))
        p.drawText(21,hgt-18,text)
        p.end()

    def paint_points(self, p):
        m = self.owner
        for key,point in m.ports:
            at = self.xy(point)
            size = 9 if key==m.selected else 6
            p.setBrush(QColor('#67b9ff'))
            p.setPen(QPen(QColor('#10243e'),2))
            p.drawPolygon(QPolygonF([at+QPointF(a*size,b*size) for a,b in [(0,-1),(1,0),(0,1),(-1,0)]]))
        for point in m.points:
            at = self.xy(point)
            near = dist(point,m.focus)*m.unit <= m.reach
            p.setPen(QPen(QColor('#4d3514'),1.6))
            p.setBrush(QColor('#ffce60' if near else '#bda575'))
            r = 5 if near else 3
            p.drawEllipse(at,r,r)

    def wheelEvent(self,event):
        m=self.owner
        old=m.zoom
        m.follow=False
        m.zoom=max(.12,min(6.,old*1.25**(event.angleDelta().y()/120)))
        delta=event.position()-QPointF(self.width()/2,self.height()/2)
        m.center=tuple(c+d*(1/old-1/m.zoom) for c,d in zip(m.center,(delta.x(),delta.y())))
        self.update()

    def mousePressEvent(self,e):
        self.drag=self.press=e.position()

    def mouseMoveEvent(self,e):
        if self.drag is not None:
            delta=e.position()-self.drag
            m=self.owner
            m.follow=False
            m.center=tuple(c-d/m.zoom for c,d in zip(m.center,(delta.x(),delta.y())))
            self.drag=e.position()
            self.update()

    def mouseReleaseEvent(self,e):
        self.drag=None
        if (e.position()-self.press).manhattanLength()<5:
            for i,(_,pos) in enumerate(self.owner.ports):
                if (self.xy(pos)-e.position()).manhattanLength()<16:
                    self.owner.list.setCurrentRow(i)
                    self.owner.select(i)
                    break


class MaterialMap(QDialog):
    def __init__(self, task, material, reach, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.Window | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus |
                            Qt.WindowMinimizeButtonHint | Qt.WindowMaximizeButtonHint | Qt.WindowCloseButtonHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_QuitOnClose,False)
        self.task,self.reach = task,reach
        self.material=material
        self.track=()
        self.caption=''
        self.follow=False
        self.active=False
        self.from_recording=False
        self.compact=False
        self.setWindowTitle('OK-SP · 采集地图')
        self.resize(960,640)
        self.setStyleSheet("""
        QDialog,QWidget#rail{background:#101c26}
        QLabel,QPushButton,QListWidget{font:14px 'Microsoft YaHei';color:#dfedf3;background:transparent}
        QPushButton{background:#234052;border:1px solid #385765;padding:8px 14px;border-radius:6px}
        QPushButton:hover{background:#2d596e} QPushButton:disabled{color:#8faab8}
        QListWidget{border:0;outline:none} QListWidget::item{padding:10px 7px;border-radius:5px}
        QListWidget::item:selected{background:#1d494d;color:#85f4de}
        QListWidget::item:hover{background:#223a49}
        """)
        self.map_pack = data = h.pack.load_pack(h.atlas_points.ROOT)
        self.unit=data.grid.units_per_px/100
        g=self.ground=h.pack.load_ground(data)
        self.image=QImage(g.data,g.shape[1],g.shape[0],g.strides[0],QImage.Format_Grayscale8)
        self.points=_markers(material)
        self.ports=[(key,data.grid.world_to_map(t['x'],t['y'])) for key,t in h.atlas_points.selectable().items()]
        self.pose=None
        self.job=None
        outer=QVBoxLayout(self)
        outer.setContentsMargins(20,16,20,16)
        outer.setSpacing(12)
        row=QHBoxLayout()
        title=QLabel('采集地图   /   '+material)
        self.title=title
        title.setStyleSheet('font-size:20px;font-weight:bold')
        row.addWidget(title)
        row.addStretch()
        self.status=QLabel('未定位 · 可按传送点浏览')
        self.status.setStyleSheet('color:#9fb8c6')
        self.status.setMinimumWidth(156)
        row.addWidget(self.status)
        clues = QPushButton('机关与宝箱')
        clues.clicked.connect(self.open_clues)
        row.addWidget(clues)
        self.locate=QPushButton('定位到我')
        self.locate.clicked.connect(self.refresh)
        row.addWidget(self.locate)
        self.toggle=QPushButton('小窗')
        self.toggle.clicked.connect(self.switch_size)
        row.addWidget(self.toggle)
        outer.addLayout(row)
        split=QHBoxLayout()
        outer.addLayout(split,1)
        self.canvas=Canvas(self)
        split.addWidget(self.canvas,1)
        self.sidebar=QWidget()
        rail=QVBoxLayout(self.sidebar)
        rail.setContentsMargins(0,0,0,0)
        split.addWidget(self.sidebar)
        self.summary=QLabel()
        self.summary.setFixedWidth(253)
        self.summary.setStyleSheet('font-size:16px;font-weight:bold;color:#ffda80;padding:5px')
        rail.addWidget(self.summary)
        self.place=QLabel()
        self.place.setFixedWidth(253)
        self.place.setWordWrap(True)
        self.place.setStyleSheet('padding:5px;color:#abc2d1')
        rail.addWidget(self.place)
        self.port_heading=QLabel()
        rail.addWidget(self.port_heading)
        self.list=QListWidget()
        self.list.setFixedWidth(253)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.fill_ports()
        rail.addWidget(self.list,1)
        self.list.currentRowChanged.connect(self.select)
        self.list.setCurrentRow(0)
        legend=QLabel('<font color="#ffce60">●  所选材料</font>　　 <font color="#67b9ff">◆  传送点</font>　　 <font color="#59ffe2">▲  人物　━  已走轨迹</font>　　 虚线圈为查看范围，距离按平面估算')
        outer.addWidget(legend)
        tip=QLabel('录制必须从传送点开始。点击开始后，请亲手打开游戏地图并点击快速移动。落地站定，看到「录制中」再走。走完站定后按住 F7 约半秒保存，F10 停止。')
        tip.setWordWrap(True)
        tip.setStyleSheet('background:#1a3541;color:#bfe7ec;border-radius:6px;padding:10px;font-size:13px')
        self.details=(self.sidebar,legend,tip,self.title,clues)
        outer.addWidget(tip)
        self.live_timer=QTimer(self)
        self.live_timer.timeout.connect(self.live)
        self.live_timer.start(120)
        self.follow=True
        self.stop=Event()
        self.latest=None
        self.job=Thread(target=self.observe,daemon=True)
        self.job.start()
        self.locate.setText('跟随人物')

    def open_clues(self):
        from src.daily_flow.modules import atlas_clues
        source, _ = QFileDialog.getOpenFileName(
            self, '选择本机点位文件（同目录需有 LICENSE）', '', '点位文件 (markers_merged.csv)')
        if not source:
            return
        try:
            catalog = atlas_clues.load(self.map_pack, self.ground.data, source)
        except atlas_clues.ClueError as exc:
            QMessageBox.warning(self, '点位不可用', str(exc))
            return
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, csv.Error):
            QMessageBox.warning(self, '点位不可用', '请核对地图版本、地标、点位文件和同目录 LICENSE。'
                                '如已有个人标记，请检查文件完整性。')
            return
        ClueMap(self, catalog).open()

    def fill_ports(self):
        self.list.clear()
        generic = self.material == harvest_overlay.GENERIC
        self.port_heading.setText('  传送点' if generic else '  传送点  ·  按距材料远近排序')
        self.ports.sort(key=lambda item:min((dist(item[1],p) for p in self.points),default=0))
        reach=self.reach
        for key,pos in self.ports:
            label=' · '.join(key.split(' · ')[1:-1])
            count=sum(dist(pos,p)*self.unit<=reach for p in self.points)
            item=QListWidgetItem(label[:15] if generic else f'{label[:15]}   {count} 点')
            item.setToolTip(key)
            self.list.addItem(item)

    def switch_size(self):
        if not self.compact:
            self.large_size=self.size()
        self.compact=not self.compact
        for widget in self.details:
            widget.setVisible(not self.compact)
        self.toggle.setText('展开' if self.compact else '小窗')
        self.layout().setContentsMargins(*([8]*4 if self.compact else [20,16,20,16]))
        self.layout().activate()
        if self.compact:
            self.resize(406,380)
        else:
            self.resize(self.large_size)
        self.zoom=min(3,(122 if self.compact else 180)*self.unit/self.reach)
        self.canvas.update()

    def live(self):
        if not self.isVisible():
            return
        material=harvest_overlay.recording_material
        if not material:
            if self.active:
                self.active=False
                self.from_recording=False
                self.follow=True
            self.show_location()
            return
        if not self.active or material!=self.material:
            self.active=True
            self.follow=True
            self.from_recording=False
            self.pose=None
            self.locate.setText('跟随人物')
            if self.material!=material:
                self.points=_markers(material)
                self.material=material
                self.title.setText('采集地图   /   '+material)
                self.fill_ports()
            self.list.setCurrentRow(-1)
        data=harvest_overlay.recording_snapshot()
        if not data or data[2][0]['name']!=material:
            if self.from_recording:
                self.from_recording=False
                self.follow=True
                self.list.setCurrentRow(-1)
            self.show_location(waiting=True)
            return
        stamp,pose,goal,_,track=data
        item=goal[0]
        self.from_recording=True
        self.track=track
        if item.get('lost') or monotonic()-stamp>1.:
            self.pose=None
            self.locate.setEnabled(False)
            self.status.setText('等待重新定位')
            self.caption='请站定，等待小地图定位恢复'
        else:
            self.pose=pose
            self.locate.setEnabled(True)
            if self.follow:
                self.focus_on(None,pose,reset=False)
            nearby=sum(dist(p,pose[:2])*self.unit <= self.reach for p in self.points)
            self.status.setText("录制中  ·  F7 保存" if material == harvest_overlay.GENERIC
                                else f"录制中  ·  {nearby} 点  ·  F7 保存")
            port=item.get('departure','').split(' · ')
            label=' · '.join(port[1:-1]) or port[0]
            self.caption=f"{material} · 第{item['recording']}号线    起点  {label}"
        self.canvas.update()

    def reject(self):
        # Escape 与标题栏关闭都要解除对独立窗口的引用。
        if harvest_overlay.external_map is self:
            harvest_overlay.external_map=None
        self.stop.set()
        super().reject()

    def closeEvent(self,event):
        self.live_timer.stop()
        self.stop.set()
        if harvest_overlay.external_map is self:
            harvest_overlay.external_map=None
        super().closeEvent(event)

    def select(self,index):
        if index>=0:
            self.follow=False
            key,pos=self.ports[index]
            self.focus_on(key,pos)

    def focus_on(self,key,pos,reset=True):
        self.center=self.focus=pos[:2]
        if reset:
            self.zoom=min(3,(122 if self.compact else 180)*self.unit/self.reach)
        self.selected=key
        nearby=sorted(dist(pos[:2],p)*self.unit for p in self.points if dist(pos[:2],p)*self.unit<=self.reach)
        if self.material == harvest_overlay.GENERIC:
            self.summary.setText(self.material)
            self.place.setText(key or '我的位置')
        else:
            self.summary.setText(f'{self.reach} 米内  ·  {len(nearby)} 个材料点')
            self.place.setText((key or '我的位置')+('\n最近材料  %.1f 米'%nearby[0] if nearby else '\n范围内没有该材料'))
        self.canvas.update()

    def refresh(self):
        self.follow=True
        self.list.setCurrentRow(-1)
        self.live()

    def observe(self):
        """录制任务运行时使用它的帧，不另抢截图。"""
        from src.resolution import normalize_frame
        previous=source=locator=None
        trail=harvest_overlay.LiveTrail()
        while not self.stop.wait(.14):
            session=harvest_overlay.recording_session
            if session is not source:
                source=session
                previous=locator=None
                trail.clear()
                self.latest=None
            if session is not None and harvest_overlay.recording_snapshot():
                # 录制使用自己的轨迹；不把录制前后两次预览串在一起。
                locator=None
                trail.clear()
                self.latest=None
                continue
            try:
                if session is not None:
                    pair=session.map_frame
                    if not pair or pair[0]==previous or monotonic()-pair[0]>1:
                        continue
                    previous,frame=pair
                else:
                    executor=self.task.executor
                    if not executor.can_capture():
                        continue
                    frame=executor.method.get_frame(busy_wait=.055)
                    if frame is None:
                        continue
                    frame=normalize_frame(frame)
                if locator is None:
                    locator=h.harvest_locate.Locator(self.ground)
                pose=locator.sample(frame)
                stamp=monotonic()
                self.latest=(stamp,pose,locator.reason,trail.sample(stamp,pose),session)
                if not pose and locator.reason!='等待第二帧确认':
                    # 跨区传送后旧定位器只在上次位置附近寻找，须重新做全图匹配。
                    locator=None
                    self.stop.wait(.35)
            except (AttributeError,RuntimeError,TypeError,ValueError,OSError):
                stamp=monotonic()
                self.latest=(stamp,None,'等待游戏画面',trail.sample(stamp,None),session)
                self.stop.wait(.55)

    def show_location(self,waiting=False):
        last=self.latest
        if last and last[4] is not harvest_overlay.recording_session:
            last=None
        self.track=last[3] if last else ()
        self.pose=last[1] if last and monotonic()-last[0]<1.2 else None
        self.locate.setEnabled(True)
        if self.pose and self.follow:
            self.list.setCurrentRow(-1)
            self.focus_on(None,self.pose,reset=False)
        if self.pose:
            text='实时跟随' if self.follow else '浏览地图'
        else:
            text='定位中' if last and monotonic()-last[0]<1.2 else '等待游戏画面'
        self.status.setText(text+'  ·  '+str(sum(dist(p,self.pose[:2])*self.unit<=self.reach for p in self.points))+' 点' if self.pose else text)
        if waiting:
            self.caption=getattr(harvest_overlay.recording_session,'map_status','等待手动传送')
        else:
            self.caption=self.material+' · '+('实时定位' if self.pose else '请保持大世界小地图可见')
        self.canvas.update()


class ClueCanvas(Canvas):
    """沿用地图投影、拖动缩放和人物绘制。仅改变点位样式与点选目标。"""

    def paint_points(self, painter):
        m = self.owner
        for point in m.matches:
            pos = self.xy(point.uv)
            selected = m.current == point
            color = '#89a0a7' if point.key in m.catalog.completed else '#ffd164'
            painter.setBrush(QColor('#63ecd3' if selected else color))
            painter.setPen(QPen(QColor('#062833'), 2 if selected else 1))
            radius = 8 if selected else 4
            painter.drawEllipse(pos, radius, radius)

    def mouseReleaseEvent(self, event):
        if self.drag is None:
            return
        self.drag = None
        if (event.position()-self.press).manhattanLength() >= 5:
            return
        choices = [((self.xy(p.uv)-event.position()).manhattanLength(), i)
                   for i, p in enumerate(self.owner.matches)]
        distance, index = min(choices, default=(float('inf'), -1))
        if distance < 14:
            if self.owner.results.currentRow() == index:
                self.owner.select(index)
            else:
                self.owner.results.setCurrentRow(index)


class ClueMap(QDialog):
    """浏览窗口只使用采集地图的图像及现有定位，不创建取帧线程。"""
    def __init__(self, owner, catalog):
        from src.daily_flow.modules.atlas_clues import NEARBY, WITH_CONDITION
        super().__init__(owner)
        self.setWindowTitle('OK-SP · 机关与宝箱')
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.resize(1020, 670)
        self.owner, self.catalog = owner, catalog
        self.image, self.unit = owner.image, owner.unit
        self.center, self.zoom = owner.center, owner.zoom
        self.focus, self.reach = (-10000, -10000), NEARBY*self.unit
        self.follow, self.pose, self.track = False, owner.pose, owner.track
        self.caption = '虚线圈内为平面邻近点，可能分属不同楼层'
        self.matches, self.current = [], None
        self.setStyleSheet(owner.styleSheet() + """
            QLineEdit,QComboBox {background:#213746; color:#edf6fa; border:1px solid #486273;
                                 border-radius:5px; padding:7px; font:14px 'Microsoft YaHei'}
            QCheckBox {color:#edf6fa; font:14px 'Microsoft YaHei'}
            QComboBox QAbstractItemView {color:#edf6fa; background:#213746}
        """)
        outer = QVBoxLayout(self)
        top = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText('搜编号、区域、机关、楼层或四位线索')
        self.kind = QComboBox()
        self.kind.addItems(['全部类型', '有四位线索', WITH_CONDITION,
                            *sorted({p.name for p in catalog.items.values()})])
        self.unfinished = QCheckBox('隐藏已完成')
        self.nearest = QPushButton('按距我远近排序')
        top.addWidget(self.search, 1)
        for widget in (self.kind, self.unfinished, self.nearest):
            top.addWidget(widget)
        outer.addLayout(top)
        body = QHBoxLayout()
        self.canvas = ClueCanvas(self)
        body.addWidget(self.canvas, 1)
        rail = QVBoxLayout()
        self.count, self.results = QLabel(), QListWidget()
        self.results.setFixedWidth(326)
        rail.addWidget(self.count)
        rail.addWidget(self.results, 1)
        self.description = QLabel()
        self.description.setFixedWidth(326)
        self.description.setWordWrap(True)
        self.description.setTextFormat(Qt.PlainText)
        self.description.setStyleSheet('color:#ffe09b; padding:6px')
        self.distance = QLabel()
        self.links = QComboBox()
        self.links.setFixedWidth(326)
        for widget in (self.description, self.distance, self.links, QLabel('本机手动标记')):
            rail.addWidget(widget)
        flags = QHBoxLayout()
        self.arrived = QCheckBox('已到达')
        self.finished_flag = QCheckBox('已解谜')
        flags.addWidget(self.arrived)
        flags.addWidget(self.finished_flag)
        rail.addLayout(flags)
        body.addLayout(rail)
        outer.addLayout(body, 1)
        outer.addWidget(QLabel('青色为选中点，金色为未完成，灰色为已完成。点选只定位地图，不会移动角色或输入答案。'))
        self.results.currentRowChanged.connect(self.select)
        self.search.textChanged.connect(self.refresh)
        self.kind.currentIndexChanged.connect(self.refresh)
        self.unfinished.clicked.connect(self.refresh)
        self.nearest.clicked.connect(self.refresh)
        self.links.activated.connect(self.related)
        self.arrived.clicked.connect(self.mark)
        self.finished_flag.clicked.connect(self.mark)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(250)
        self.refresh()

    def refresh(self, *_args, prefer=None):
        from src.daily_flow.modules.atlas_clues import WITH_CONDITION

        kind = self.kind.currentText() if self.kind.currentIndex() else ''
        self.matches = self.catalog.search(self.search.text(), kind, self.unfinished.isChecked(), self.owner.pose)
        if kind == WITH_CONDITION:
            covered, total = self.catalog.matched_boxes, self.catalog.box_count
            self.count.setText(f'匹配 {len(self.matches)} 个  ·  全图条件资料覆盖 {covered}/{total} 箱'
                               if covered else '暂无可核对的宝箱条件资料')
        else:
            self.count.setText(f'{len(self.matches)} 个地面点位  ·  区域名为参考译名')
        self.results.clear()
        index = 0
        for i, p in enumerate(self.matches):
            flag = '✓ ' if p.key in self.catalog.completed else '• ' if p.key in self.catalog.arrived else ''
            self.results.addItem(f'{flag}{p.name}  ·  {p.zone}  ·  {p.key}')
            if p.key == prefer:
                index = i
        self.results.setCurrentRow(index if self.matches else -1)
        if not self.matches:
            self.select(-1)

    def select(self, index):
        self.current = p = self.matches[index] if 0 <= index < len(self.matches) else None
        self.links.clear()
        self.links.addItem('查看邻近点（关联待核对）')
        self.arrived.setChecked(bool(p and p.key in self.catalog.arrived))
        self.finished_flag.setChecked(bool(p and p.key in self.catalog.completed))
        self.arrived.setEnabled(bool(p))
        self.finished_flag.setEnabled(bool(p))
        self.finished_flag.setText(p.completion if p else '已解谜')
        if p:
            self.center = self.focus = p.uv
            self.zoom = max(1., self.zoom)
            text = f'{p.name}  ·  {p.key}  ·  {p.access}\n{p.hint}'
            if p.kind == 5:
                text += '\n四位线索  ' + (p.code + '（请现场确认）' if p.code else '未确定')
            self.description.setText(text)
            for near in self.catalog.related(p):
                detail = near.access
                if p.world_z is not None and near.world_z is not None:
                    detail += f' · 高差 {near.world_z-p.world_z:+g}'
                self.links.addItem(f'{near.name}  ·  {near.key}  ·  {detail}', near.key)
        else:
            self.focus = (-10000, -10000)
            self.description.setText('没有匹配点位')
        self.links.setEnabled(self.links.count() > 1)
        self.tick()

    def tick(self):
        self.pose, self.track = self.owner.pose, self.owner.track
        self.nearest.setEnabled(self.pose is not None)
        if self.pose and self.current:
            metres = dist(self.pose[:2], self.current.uv)*self.unit
            self.distance.setText(f'距当前定位约 {metres:.1f} 米（平面估算）')
        else:
            self.distance.setText('定位不可用，仍可浏览' if not self.pose else '等待选择点位')
        self.canvas.update()

    def related(self, index):
        key = self.links.itemData(index)
        if key:
            self.unfinished.setChecked(False)
            with QSignalBlocker(self.kind), QSignalBlocker(self.search):
                self.kind.setCurrentIndex(0)
                self.search.clear()
            self.refresh(prefer=key)

    def mark(self):
        if not self.current:
            return
        key = self.current.key
        try:
            self.catalog.mark(key, self.arrived.isChecked(), self.finished_flag.isChecked())
        except (OSError, ValueError):
            QMessageBox.warning(self, '标记未保存', '本机记录有变化或无法写入。原记录已保留，请重新打开核对。')
        self.refresh(prefer=key)


def open_map(task, material, reach, automatic=False):
    parent=QApplication.activeWindow()
    if not material or material=='请选择材料':
        QMessageBox.information(parent,'采集地图','请先选择一种采集材料。')
        return
    try:
        old=harvest_overlay.external_map
        if old is not None and old.material==material and old.reach==reach:
            old.showNormal()
            old.raise_()
            return old
        dialog=MaterialMap(task,material,reach)
        if old is not None:
            old.close()
    except (OSError,RuntimeError,KeyError,ValueError,IndexError,StopIteration) as exc:
        if automatic:
            raise
        QMessageBox.warning(parent,'地图资料不可用',str(exc))
        return
    dialog.setAttribute(Qt.WA_DeleteOnClose)
    harvest_overlay.external_map=dialog
    if automatic:
        dialog.switch_size()
        area=QApplication.primaryScreen().availableGeometry()
        dialog.move(area.right()-dialog.width()-20,area.top()+60)
    dialog.show()
    return dialog
