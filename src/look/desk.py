"""任务页。左边是任务列表，右边是当前任务：一键日常是一页可以勾选、拖动的清单，其余任务是设置卡片。

启动、停止、读写设置都用框架原来的函数，这里只管样子和操作。框架自带的列表和详情仍在，只是藏起来。
"""
from collections.abc import Callable
from itertools import groupby
from typing import NamedTuple

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QLinearGradient, QPainter, QPixmap, QRegion
from PySide6.QtWidgets import QApplication, QFrame, QScrollArea, QTextBrowser, QWidget

from ok import og
from ok.ui.qt.kit import theme
from ok.ui.qt.tasks import tasks_page as base
from src import task_registry as registry
from src.daily_flow import daily_order, roam_topup
from src.look import glass, weekly
from src.look.controls import tile as tile_mark, LEFT, Chips, Field, Menu, Pill, Roll, Segments, Toggle, blend, font, ramp, short as elide, wide
from src.look.desk_meta import FIGHT as FIGHT_NAMES, SYMBOL, after_items, setting_keys, common, daily_items, groups, short, shown
from src.look.melt import FOLD, seen
from src.look.motion import CLOSE, OUT, PAGE, POP, WINDOW, Spring, clock, cut, mix
from src.look.popups import Help, Twin
from src.look.tasklist import TaskList
from src.task_settings import ADVANCED, assist_hint, resume_label

from src.look.board import LIST, GAP, Tile, Panel, Sliding, Board, More, summary, snapped, picture
from src.look.today import Today, Line, PlanRow, ClearButton
from src.look.shelf import PAGES, SAY, Veil, deep


def deal(owner, parent, keys, kind):
    for _ in deal_rows(owner, parent, keys, kind):
        pass


def deal_rows(owner, parent, keys, kind):
    """小窗和任务卡片共用。保留原来的控件和焦点，收起一半又点开就让同一行往回走。"""
    keys = weekly.grouped(keys, owner.task.config)
    old = {f.key: f for f in owner.fields}
    live = seen(parent)
    fields = []
    for key in keys:
        field = old.pop(key, None)
        if field is None:
            if key == weekly.PANEL:
                field = weekly.Allocation(owner.task, kind, parent)
            else:
                field = Field(owner.task, key, kind, SYMBOL.get(short(key), 'gear'), parent=parent)
            field.changed.connect(owner.edited)
            field.reveal = Spring(0, FOLD, .002)
            if kind == 'card':
                field.lit.heard.append(owner.update)
            yield
        elif key == weekly.PANEL:
            field.refresh()
        fields.append(field)
    for i, field in enumerate(owner.fields):
        if field.key in old:
            fields.insert(i, field)
    owner.fields = fields
    for field in fields:
        on = field.key not in old
        field.setEnabled(on)
        spring = field.reveal
        spring.heard = []
        spring.aim(on) if live else spring.jump(on)
        spring.heard = [owner.arrange]
    owner.arrange()


def place_fields(fields, x, y, wide, gap):
    """从上方那一项下面露出来。下方的行和按钮跟着挪，露出的部分就能点。"""
    # 一起展开的几行从上往下依次露出来。
    for progress, group in groupby(fields, key=lambda f: f.reveal.x):
        rows = list(group)
        for i, field in enumerate(rows):
            field.portion = cut(len(rows) * progress - i)
    for field in fields[:]:
        k = field.portion
        if not field.reveal.x and not field.reveal.to:
            fields.remove(field)
            field.hide()
            field.deleteLater()
            continue
        high = max(field.minimumHeight(), field.preferred_height(wide))
        height = round(high * k)
        field.setGeometry(x, y + height - high, wide, high)
        if height < high:
            field.setMask(QRegion(0, high - height, wide, height))
        elif not field.mask().isEmpty():
            field.clearMask()
        field.setVisible(height > 0)
        y += height + round(gap * k)
    return y


class AdvancedRow(Field):
    """常驻任务最后一张卡：同一件事只做一次。运行和设置都用执行器里的同一个实例。"""

    def __init__(self, body, task):
        super().__init__(task, task.entry_title, symbol='play', text=task.entry_text, parent=body)
        self.go.clicked.connect(lambda: body.desk.play(task))
        self.settings.clicked.connect(lambda: body.desk.page.select_task(task))
        self.refresh()

    def _make(self):
        buttons = QWidget()
        self.go = Pill('soft', '运行', 'play', buttons)
        self.settings = Pill('soft', symbol='gear', parent=buttons)
        self.settings.setToolTip(self.name + '的设置')
        self.settings.setAccessibleName(self.settings.toolTip())
        self.settings.move(self.go.width() + 4, 0)
        buttons.setFixedSize(self.settings.x() + self.settings.width(), max(self.go.height(), self.settings.height()))
        return buttons

    def refresh(self):
        active = base.task_active(self.task)
        self.go.set('停止' if active else '继续' if self.task.enabled and self.task.paused else '运行',
                    'stop' if active else 'play')


def limit_weekly_counts(owner, key):
    """新任务页里两个周本次数是原生 Stepper：一项改大后，自动把另一项压到合计不超过 3。"""
    from src.daily_flow import consumption_plan as cp
    keys = tuple(cp.WEEK_COUNT_KEYS.values())
    if key not in keys:
        return
    other = next((k for k in keys if k != key), None)
    fields = getattr(owner, 'fields', ())
    panel = next((f for f in fields if isinstance(f, weekly.Allocation)), None)
    if panel is not None:
        fields = panel.fields
    field = next((f for f in fields if getattr(f, 'key', None) == other), None)
    control = getattr(field, 'control', None)
    if other is None or not hasattr(control, 'turn'):
        return
    value = owner.task.config.get(key, 0)
    allowed = max(0, cp.WEEKLY_MAX_COUNT - value) if type(value) is int else 0
    if control.value > allowed:
        control.turn(allowed - control.value, 1)


def whole_pixels(rect):
    """范围取 4 的倍数，放大 125%～200% 都落在整像素上，拍下的底图贴回去才不会在边上留一条线。"""
    x, y = rect.x() // 4 * 4, rect.y() // 4 * 4
    return QRect(x, y, -(-(rect.right() + 1 - x) // 4) * 4, -(-(rect.bottom() + 1 - y) // 4) * 4)


def update_plan_fields(owner):
    """内嵌清单不在 fields 里。仅结构或模式切换需要重建，改预留时保留输入焦点。"""
    from src import daily_extended_ui as extended
    from src.daily_flow import consumption_plan as cp
    keys = owner.wanted() if isinstance(owner, Sheet) else extended.sheet_field_keys(owner.task, shown(owner.task, owner.keys))
    keys = weekly.grouped(keys, owner.task.config)
    for field in owner.fields:
        if isinstance(field, weekly.Allocation):
            field.refresh_plan()
    current = [f.key for f in owner.fields if f.reveal.to]
    if owner.plan is not None:
        current.insert(owner.plan_after, cp.EDIT_TRAIN_PLAN_KEY)
    if current != keys or (owner.plan is not None and owner.plan.mode != owner.task.config.get(cp.TRAIN_MODE_KEY)):
        owner.build()
    elif owner.plan is not None:
        owner.plan.refresh_summary()
        owner.arrange()


class Sheet(QWidget):
    """点箭头：这一块自己展开成设置，改完收回去。最上面一行就是它本身，小结跟着设置变；半路再点会原路折返。"""
    PAD, WIDE = 60, 316

    def __init__(self, desk, owner, tile, count):
        self.host = desk.window()
        super().__init__(self.host)
        self.desk, self.owner, self.tile, self.count = desk, owner, tile, count
        self.task, self.on, self.ready, self.images, self.fields = tile.task, False, False, [], []
        self.plan, self.plain_keys, self.plan_after = None, [], None
        from src import daily_extended_ui as extended
        self.WIDE = max(extended.sheet_width(self.task, tile), round(tile.least))
        if isinstance(owner, Today):
            self.WIDE = round(tile.least)
        self.head, self.ask = round(tile.high), None
        self.back = None
        if isinstance(owner, Sliding):
            owner.sheets.add(self)
        self.grow = Spring(0, WINDOW, .002, [self.follow])
        self.rows = QWidget(self)
        self.plan_scroll = None
        self.rows.hide()
        self.keys = tile.settings() if isinstance(owner, Today) else tile.keys
        self.all = self.once = None
        if isinstance(owner, Today):
            self.once = Pill('go', '单次运行', 'play', self.rows)
            self.rows.removeEventFilter(self.once)  # 小窗已有投影，按钮的外阴影会被行边缘截断
            self.once.clicked.connect(lambda: self.desk.run_one(tile))
            self.once.setEnabled(not desk.locked())
        elif not getattr(tile, 'flat', False) and (tile.task is not owner.task
                or extended.has_full_settings(self.task, tile)
                or len(shown(self.task, tile.every)) > len(shown(self.task, tile.keys))):
            self.all = More(self.rows)
            self.all.clicked.connect(self.whole)
        self.build()
        self.setMouseTracking(True)
        QApplication.instance().installEventFilter(self)
        self.turn(True)
        self.ready = True
        self.follow()
        self.shoot()
        self.show()
        self.raise_()

    def build(self):
        from src.daily_flow import consumption_plan as cp
        if self.plan is not None:
            self.plan.hide()
            self.plan.setParent(None)
            self.plan.deleteLater()
            self.plan = None
        keys = self.wanted()
        self.ask = self.ask or self.tile.question(self)     # 换行时留着它，滑块才不会跳
        self.plan_after = None
        if type(self.task).__name__ == 'DailyUnifiedTask' and cp.EDIT_TRAIN_PLAN_KEY in keys:
            # 清单在小窗及全部设置中都紧跟消耗方式。
            from src.consumption_ui import InlineTrainingPlanEditor
            self.plan_after = keys.index(cp.EDIT_TRAIN_PLAN_KEY)
            keys = [k for k in keys if k != cp.EDIT_TRAIN_PLAN_KEY]
            self.plan = InlineTrainingPlanEditor(self.task)
            self.plan.setParent(self.rows)
            self.plan.value_changed.connect(self.plan_edited)
            self.plan.show()
        self.plain_keys = list(keys)
        deal(self, self.rows, keys, 'card' if roam_topup.ENABLED_KEY in keys else 'line')

    def wanted(self):
        """小窗里按顺序放哪几样。"""
        from src import daily_extended_ui as extended
        return self.tile.wanted() or extended.sheet_field_keys(self.task, shown(self.task, self.keys))

    def whole(self):
        """「全部设置」：日常的卡片就地展开；别处没有这块清单，进那一项自己的设置页。"""
        if isinstance(self.owner, Today):
            return self.desk.unfold(self.tile)
        self.desk.close_sheet(True)
        self.desk.page.select_task(self.tile.task)

    def arrange(self):
        top = 0
        if self.ask:
            self.ask.setGeometry(0, 0, self.WIDE - 16, self.ask.height())
            self.ask.show()
            top = self.ask.height()
        y = top
        if self.plan is not None:
            # 空清单首次加行也要重新量宽。让两侧各保留 14 像素，过窄时预算另起一行。
            self.WIDE = max(316, min(500, self.host.width() - 28, self.plan.preferred_width() + 16))
            before, after = self.fields[:self.plan_after], self.fields[self.plan_after:]
            y = place_fields(before, 0, y, self.WIDE - 16, 0)
            high = max(44, self.plan.fit_height(self.WIDE - 16))
            self.plan.setGeometry(0, y, self.WIDE - 16, high)
            self.plan.show()
            y = place_fields(after, 0, y + high, self.WIDE - 16, 0)
            self.fields = [*before, *after]
        else:
            y = place_fields(self.fields, 0, y, self.WIDE - 16, 0)
        if self.all:
            self.all.setGeometry(0, y, self.WIDE - 16, 38)
            self.all.show()
            y += 38
        if self.once:
            if y:
                y += 6
            self.once.setGeometry(6, y, self.WIDE - 28, 36)
            y += self.once.height()
        self.rows.setFixedSize(self.WIDE - 16, y + 12)
        self.high = self.head + y + (8 if self.all else 12)
        # 多行清单可能把授权开关和「全部设置」推到屏幕外。只给超高的历练弹层加滚动。
        limit = max(self.head + 60, self.host.height() - 30)
        if self.plan is not None and self.high > limit and self.plan_scroll is None:
            area = self.plan_scroll = QScrollArea(self)
            area.setFrameShape(QFrame.NoFrame)
            area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            area.setStyleSheet('QScrollArea {background:transparent} QScrollBar:vertical {width:6px}')
            area.viewport().setAutoFillBackground(False)
            area.setWidget(self.rows)
            self.rows.setAutoFillBackground(False)
            area.hide()
        if self.plan_scroll is not None:
            self.high = min(limit, self.head + self.rows.height())
            self.plan_scroll.resize(self.rows.width() + 6, self.high - self.head)
        self.follow()

    def edited(self, key):
        limit_weekly_counts(self, key)
        self.tile.edited(key)
        update_plan_fields(self)
        if self.plan is not None:
            QTimer.singleShot(0, self, lambda: (self.arrange(), self.follow()))
        self.tile.say.put(self.tile.words())
        self.desk.edited(self)

    def plan_edited(self, *_):
        """清单行变化后立即更新小结，并在本轮事件结束后重新量高度。"""
        self.tile.say.put(self.tile.words())
        self.desk.edited(self)
        QTimer.singleShot(0, self, lambda: update_plan_fields(self))
        QTimer.singleShot(0, self, lambda: (self.arrange(), self.follow()))

    def turn(self, on=None):
        on = not self.on if on is None else on
        if on == self.on:
            return
        self.on = on
        if self.rows.isVisible() or not self.images:
            rows = sorted(filter(None, [self.ask, *self.fields, self.plan, self.all, self.once]), key=lambda f: f.y())
            self.images = [(f.pos(), picture(f)) for f in rows]
        (self.plan_scroll or self.rows).hide()
        self.shoot()
        self.grow.aim(float(on), WINDOW if on else CLOSE)

    def drop_background(self):
        self.back = None
        self.setAttribute(Qt.WA_OpaquePaintEvent, False)

    def shoot(self):
        """开合的时候底下是静止的：拍下来垫着，不用每帧重画。底下正在动就不拍，照实画。"""
        self.drop_background()
        if not self.ready or getattr(self.owner, 'scroll', None) in clock.moving:
            return
        if any(s in clock.moving for t in self.owner.tiles for s in (t.x, t.y, t.on, t.o)):
            return
        if any(twin.moving for twin in self.host.findChildren(Twin, options=Qt.FindDirectChildrenOnly)):
            return  # 说明或面板正在收回去，拍下来会停在半路
        area, d = self.geometry(), self.devicePixelRatioF()
        shown, self.tile.hide = self.isVisible(), 1.
        self.hide()
        back = self.host.grab(area)
        self.setVisible(shown)
        self.tile.hide = cut(self.grow.x * 3.5)

        def under(q):
            q.drawPixmap(area.topLeft(), back)

        self.back = back, area, glass.frost(under, QRectF(area), d, 24)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)

    def close_now(self):
        self.ready, self.tile.hide = False, 0.
        self.owner.update()
        QApplication.instance().removeEventFilter(self)
        if self.desk.sheet is self:
            self.desk.sheet = None
        self.hide()
        self.deleteLater()
        if isinstance(self.owner, Sliding):
            self.owner.sheet_closed(self)

    def small(self):
        corner = self.owner.mapTo(self.host, self.tile.rect().topLeft())
        return QRectF(corner.x(), corner.y(), self.tile.w, self.head)

    def big(self):
        a, w, h = self.small(), self.host.width(), self.host.height()
        return QRectF(cut(a.x(), 14, w - self.WIDE - 14), cut(a.y(), 14, max(14, h - self.high - 16)), self.WIDE, self.high)

    def follow(self):
        x = self.grow.x
        if not self.ready:
            return None
        if not self.on and x < .012:
            return self.close_now()
        a, b = self.small(), self.big()
        self.plate = QRectF(mix(a.x(), b.x(), x), mix(a.y(), b.y(), x), mix(a.width(), b.width(), x), mix(a.height(), b.height(), x))
        # 弹过头再回来时玻璃会比最后大几个像素。范围跟着变，先拍好的底图就对不上，影子会一层层叠黑。
        area = whole_pixels(a.united(b).toAlignedRect().adjusted(-self.PAD, -self.PAD, self.PAD, self.PAD))
        if self.geometry() != area:
            self.drop_background()
            self.setGeometry(area)
        hide = cut(x * 3.5)
        if self.tile.hide != hide:
            self.tile.hide = hide
            if self.back is None:
                self.owner.update()
        still = self.on and x == 1 and not self.grow.v
        if still:
            corner = self.plate.topLeft() - QPointF(self.pos())
            content = self.plan_scroll or self.rows
            content.move(round(corner.x() + 8), round(corner.y() + self.head))
            if not self.rows.isVisible():
                self.drop_background()
                self.owner.update()
            content.show()
            self.rows.show()
        self.update()

    def under(self, q):
        self.desk.host_sky(q)
        corner = self.owner.mapTo(self.host, QPointF(0, 0))
        q.save()
        q.translate(corner)
        if isinstance(self.owner, Board):
            q.setClipRect(self.owner.rect(), Qt.IntersectClip)
        self.owner.scene(q, 1., skip=self.tile)
        q.restore()

    def paintEvent(self, _):
        d, x = self.devicePixelRatioF(), self.grow.x
        with QPainter(self) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
            p.translate(-self.pos())
            rect = QRectF(snapped(self.plate.x(), d), snapped(self.plate.y(), d), self.plate.width(), self.plate.height())

            if self.back and self.back[1] == self.geometry():
                shot, area, (image, whole) = self.back
                p.drawPixmap(area.topLeft(), shot)
                k = whole.width() / area.width()
                source = QRectF(whole.x() + (rect.x() - area.x()) * k, whole.y() + (rect.y() - area.y()) * k, rect.width() * k, rect.height() * k)
            else:
                image, source = glass.frost(self.under, rect, d, 24)
            p.save()
            p.setClipPath(glass.shape(rect, 25))
            p.drawImage(rect, image, source)
            p.restore()
            glass.plate(p, rect, 'window', d)
            head = QRectF(rect.x(), rect.y(), rect.width(), self.head)
            self.tile.face(p, head, d, self.count, 90 * cut(x))
            if self.rows.isVisible():
                return
            p.setClipPath(glass.shape(rect, 25))
            y = rect.y() + self.head
            for i, (pos, image) in enumerate(self.images):
                seen = cut((x - .26 - i * .05) * 2.4)
                if seen > 0:
                    p.setOpacity(seen)
                    p.drawPixmap(QPointF(rect.x() + 8, y - (1 - cut(x)) * (12 + 7 * i)) + pos, image)

    def mousePressEvent(self, event):
        pos = event.position() + QPointF(self.pos())
        if not self.plate.contains(pos):
            return self.turn(False)
        if pos.y() < self.plate.y() + self.head:
            self.turn()
        elif not self.rows.isVisible() and self.on:
            self.grow.jump(1)  # 还没展开完就点：直接到位，这一下照样算数
            child = self.rows.childAt(self.rows.mapFrom(self, event.position().toPoint()))
            if child:
                again = event.__class__(event.type(), QPointF(child.mapFrom(self, event.position().toPoint())), event.globalPosition(),
                                        event.button(), event.buttons(), event.modifiers())
                QApplication.sendEvent(child, again)

    def eventFilter(self, obj, event):
        kind = event.type()
        if obj is self.host and kind == QEvent.Resize and self.ready and self.plan is not None:
            self.arrange()
        if kind == QEvent.MouseButtonPress and isinstance(obj, QWidget) and obj is not self:
            if obj.window() is self.host and not self.isAncestorOf(obj) and not inside(obj, Menu):
                self.turn(False)
        elif kind == QEvent.KeyPress and event.key() == Qt.Key_Escape and isinstance(obj, QWidget) and self.on:
            if not any(m.isVisible() for m in self.host.findChildren(Menu)):
                self.turn(False)
                return True
        return False


def inside(widget, kind):
    while widget is not None:
        if isinstance(widget, kind):
            return True
        widget = widget.parentWidget()
    return False


FIGHT = 74      # 「战斗时」那一行多高，和别的设置一样


class Cards(QScrollArea):
    """设置卡片。一项的设置都在这一页里，不再分出去。"""
    LEFT, MOST, TOP, DEEP = 30, 1100, 14, 34
    fade_edge, _fade = Sliding.fade_edge, Sliding._fade

    def __init__(self, desk, task, keys, more, parent):
        super().__init__(parent)
        self.desk, self.fade = desk, {}
        self.setFrameShape(QFrame.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setStyleSheet('QScrollArea, QWidget#cards {background: transparent; border: none}')
        self.viewport().setAutoFillBackground(False)
        self.setViewportMargins(0, 0, -9, 0)  # 滚动条盖在上面，不占位置，卡片右边的影子才不会被切掉一条
        self.body = CardsBody(desk, task, keys, more, self)
        self.body.setObjectName('cards')
        self.setWidget(self.body)
        self.veils = Veil(self), Veil(self, True)
        self.bar.valueChanged.connect(self.veil)
        self.bar.rangeChanged.connect(self.veil)

    @property
    def bar(self):
        return self.verticalScrollBar()

    @property
    def offset(self):
        return self.bar.value()

    def veil(self, *_):
        for veil in self.veils:
            veil.cover()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.veil()

    @classmethod
    def room(cls, width):
        """卡片多宽：右边和标题那排按钮对齐，窗口再宽就停住，免得名字和开关离太远。"""
        return min(max(width - cls.LEFT - 14, 280), cls.MOST)


class CardsBody(Panel):
    def __init__(self, desk, task, keys, more, area):
        super().__init__(desk, task, None)
        self.area, self.keys, self.fields = area, keys, []
        self.config_type = task.config_type
        self.plan, self.plain_keys = None, []
        self.tiles, self.title = [], 0
        self.fight = self.energy_key = None
        once = registry.advanced_task(task) if more else None
        self.action = AdvancedRow(self, once) if once else None
        # 原来收在「更多设置」里的几组：战斗开关合成一行，其余接在常用的后面
        extra = [k for _, _, own, _ in more for k in own]
        chips = {k: FIGHT_NAMES[short(k)] for k in extra if short(k) in FIGHT_NAMES and type(task.config.get(k)) is bool}
        self.rest = [k for k in extra if k not in chips]
        if chips:
            self.fighting(chips, '勾上的由助手来按，没勾的交给游戏。')
        if isinstance(getattr(desk, 'came', None), Today.make):
            from src.daily_flow import consumption_plan as cp
            if desk.came.key in (cp.AUTO, '自动重案回顾'):
                self.energy_key = self.keys[0]
                # 两样共用日常里的战斗开关，所以两页都放，看得到什么就按什么来
                from src.daily_flow.modules import combat
                self.fighting({combat.LOCK_ONCE: '开场锁敌', '大招 Q': '大招 Q', '技能 E': '技能 E'},
                              '平时交给游戏，勾上才由助手来按。')
        self.build()

    def fighting(self, keys, text):
        self.combat_keys, self.fight_text = keys, text
        chosen = [v for k, v in keys.items() if self.task.config.get(k) is True]
        self.fight = Chips(keys.values(), chosen, self, 36, True)
        self.fight.setAccessibleName('战斗时')
        self.fight.changed.connect(self.combat_changed)

    def place_fight(self, x, y, wide):
        """放不下就把开关挪到字的下面，再不够自己换行。"""
        size = self.fight.sizeHint()
        low = wide - size.width() - 18 < 330
        if low:
            size.setWidth(min(size.width(), round(wide - 72 - 18)))
            size.setHeight(self.fight.heightForWidth(size.width()))
        self.fight.setFixedSize(size)
        self.fight_top, self.fight_high = y, FIGHT + (size.height() + 12 if low else 0)
        self.fight.move(round(x + 72 if low else x + wide - size.width() - 18),
                        round(y + FIGHT - 4 if low else y + (FIGHT - size.height()) / 2))
        return y + self.fight_high + 10

    def combat_changed(self, chosen):
        for k, label in self.combat_keys.items():
            self.task.config[k] = label in chosen
        self.desk.edited(self)
        self.update()

    def build(self):
        from src import daily_extended_ui as extended
        from src.daily_flow import consumption_plan as cp
        if self.plan is not None:
            self.plan.hide()
            self.plan.setParent(None)
            self.plan.deleteLater()
            self.plan = None
        keys = extended.sheet_field_keys(self.task, shown(self.task, self.keys))
        self.plan_after = None
        if type(self.task).__name__ == 'DailyUnifiedTask' and cp.EDIT_TRAIN_PLAN_KEY in keys:
            from src.consumption_ui import InlineTrainingPlanEditor
            self.plan_after = keys.index(cp.EDIT_TRAIN_PLAN_KEY)
            keys = [k for k in keys if k != cp.EDIT_TRAIN_PLAN_KEY]
            self.plan = InlineTrainingPlanEditor(self.task)
            self.plan.setParent(self)
            self.plan.value_changed.connect(self.plan_edited)
            self.plan.show()
        self.plain_keys = list(keys)
        deal(self, self, keys, 'card')
        if self.energy_key and self.fields:
            field = self.fields[0]
            field.name = '花多少精力'
            field.control.setAccessibleName(field.name)
            if self.energy_key == cp.TRAIN_MODE_KEY and not self.task.config.get(cp.ALLOW):
                field.control.set_index(-1)
        self.arrange()

    def edited(self, key):
        from src.daily_flow import consumption_plan as cp, plain
        if key == cp.TRAIN_MODE_KEY and self.task.config[key] in (cp.MODE_ALL, cp.MODE_COUNT):
            plain.answer(self.task, cp.AUTO, 'all' if self.task.config[key] == cp.MODE_ALL else 'own')
        if self.energy_key == cp.WEEK_MODE_KEY and key in cp.WEEK_COUNT_KEYS.values():
            plain.answer(self.task, '自动重案回顾', None)
        limit_weekly_counts(self, key)
        update_plan_fields(self)
        if self.energy_key:
            for field in self.fields:
                if field.key == cp.ALLOW:
                    field.refresh()
        self.dims()
        self.desk.edited(self)

    def plan_edited(self, *_):
        """整页里改清单后也立即重新排卡，避免下面的原生字段被遮挡。"""
        QTimer.singleShot(0, self, lambda: update_plan_fields(self))
        self.arrange()
        self.desk.edited(self)

    def dims(self):
        """前一项没开时，跟着它才有用的那几项先变淡。"""
        config = self.task.config
        allow = next((config.get(f.key) for f in self.fields if short(f.key) == '允许消耗精力领奖'), None)
        for field in self.fields:
            if short(field.key) in ('领取倍率', '体力药上限', '本轮精力预算', '预留精力'):
                field.set_dim(allow is False)
        if self.fight:
            self.fight.set_chosen([v for k, v in self.combat_keys.items() if config.get(k) is True])

    def arrange(self):
        x, wide = Cards.LEFT, Cards.room(self.area.width())     # 滚动条出没时宽度不变
        self.wide = wide
        if self.plan is not None and self.plan_after is not None:
            # 「全部设置」和卡片小窗同序：消耗方式下面紧接着清单，不再藏在整页最后。
            before, after = self.fields[:self.plan_after], self.fields[self.plan_after:]
            y = place_fields(before, x, Cards.TOP, wide, 10)
            high = max(44, self.plan.fit_height(wide))
            self.plan.setGeometry(x, y, wide, high)
            self.plan.show()
            y += high + 10
            y = place_fields(after, x, y, wide, 10)
            self.fields = [*before, *after]
        else:
            last = next((i for i, f in enumerate(self.fields) if f.key in self.rest), len(self.fields))
            before, after = self.fields[:last], self.fields[last:]
            y = place_fields(before, x, Cards.TOP, wide, 10)
            if self.fight:
                y = self.place_fight(x, y, wide)
            y = place_fields(after, x, y, wide, 10)
            self.fields = [*before, *after]
        if self.action:
            self.action.setGeometry(x, y, wide, self.action.minimumHeight())
            self.action.show()
            y += self.action.height() + 10
        self.title, reset = y + 10, self.desk.reset
        if reset.parent() is self:
            reset.move(int(x + wide - reset.width()), y + 4)
            y += 36
        if self.fight and self.plan is not None and self.plan_after is not None:
            y = self.place_fight(x, y, wide)
        self.setMinimumHeight(int(y + 24))
        self.dims()
        self.update()

    def resizeEvent(self, _):
        self.arrange()

    def scene(self, p, d, skip=None, frost=None):
        clip = p.clipBoundingRect() if p.hasClipping() else None
        if clip is not None:
            m = glass.MARGIN
            clip.adjust(-m, -m, m, m)
        if self.plan is not None:
            glass.plate(p, QRectF(self.plan.geometry()), 'card', d)
        for field in self.fields:
            box = QRectF(field.geometry())
            k = field.portion
            box.setTop(box.bottom() - round(box.height() * k))
            if box.height() > 1 and (clip is None or clip.intersects(box)):
                p.save()
                p.setOpacity(p.opacity() * k)
                glass.plate(p, box, 'card', d, lit=.8 * cut(field.lit.x))
                if self.energy_key and field.key == self.energy_key:
                    from src.daily_flow import plain
                    if self.desk.came and plain.missing(self.task, self.desk.came.key):
                        p.setPen(theme.color('warning'))
                        p.setBrush(Qt.NoBrush)
                        p.drawRoundedRect(box.adjusted(1, 1, -1, -1), 24, 24)
                p.restore()
        if self.action:
            glass.plate(p, QRectF(self.action.geometry()), 'card', d)

    def paintEvent(self, event):
        d = self.devicePixelRatioF()
        with QPainter(self) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
            p.setClipRect(event.rect())
            if self.fight:
                x, y, lit = Cards.LEFT, self.fight_top, any(self.task.config.get(k) is True for k in self.combat_keys)
                glass.plate(p, QRectF(x, y, self.wide, self.fight_high), 'card', d, lit=.8 * lit)
                tile_mark(p, QRectF(x + 16, y + (FIGHT - 42) / 2, 42, 42), 15, 'sword', 21, float(lit), d)
                p.setPen(theme.color('text'))
                p.setFont(font(14.5, 600))
                p.drawText(QRectF(x + 72, y + FIGHT / 2 - 21, 260, 22), LEFT, '战斗时')
                p.setPen(theme.color('text_secondary'))
                p.setFont(font(12.5))
                p.drawText(QRectF(x + 72, y + FIGHT / 2 + 1, 320, 18), LEFT, self.fight_text)
            self.scene(p, d)
            self.desk.soften(p, self)

    def mousePressEvent(self, event):
        tile = self.hit(event.position())
        if tile and event.button() in (Qt.LeftButton, Qt.RightButton):
            tile.press.aim(.97, OUT)
            self.down = tile

    mouseDoubleClickEvent = mousePressEvent

    def mouseMoveEvent(self, event):
        self.hover(event.position())

    def mouseReleaseEvent(self, event):
        tile, self.down = self.down, None
        if tile:
            tile.press.aim(1, POP)
            if self.hit(event.position()) is tile:
                self.desk.open_sheet(self, tile, 0)


class Stage(QWidget):
    """过渡只盖住要换的部分。拍新内容时挡住它，拍完才开始滑入。"""

    def __init__(self, desk):
        super().__init__(desk.right)
        self.desk, self.movers, self.springs = desk, [], []
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.ground = self.old = self.out = self.job = self.after = self.last = None
        self.cover = 1.
        self.hide()

    def base(self, top):
        right, d = self.desk.right, self.devicePixelRatioF()
        self.setGeometry(right.rect().adjusted(0, top, 0, 0))
        self.ground = QPixmap(self.size() * d)
        self.ground.setDevicePixelRatio(d)
        with QPainter(self.ground) as p:
            p.translate(0, -top)
            self.desk.sky(p, right)
        if top:
            # 页签和按钮的影子有一截落在内容区，跟底一起留在原处。
            right.render(self.ground, QPoint(), QRegion(self.geometry()), QWidget.RenderFlag(0))

    def play(self, movers, springs):
        self.stop()
        self.base(0)
        self.start(movers, springs)

    def start(self, movers, springs):
        self.movers, self.springs = movers, springs
        for spring in springs:
            spring.heard.append(self.follow)
        self.show()
        self.lift()

    def lift(self):
        self.raise_()
        if self.y():        # 只换内容区时，方案那一排压在它的上沿：盖住了会先剩几个空框，过渡完才突然冒出来
            for name in ('plan_row', 'clear_button'):
                if widget := getattr(self.desk, name, None):
                    widget.raise_()

    def leave(self, top, view=None, before=None, *, cards=False):
        """卡片之间切换直接保留旧页，打开设置表单时在原内容上逐渐淡入底色。"""
        self.stop()
        if cards and isinstance(view, Board):
            # 卡片之间切换会在本次事件里铺好新底。旧页只取一次，也不用重画旧标题和阴影。
            self.setGeometry(self.desk.right.rect().adjusted(0, top, 0, 0))
            before = picture(view, self.geometry().translated(-view.pos()))
            view = None
        else:
            self.base(top)
        self.old, self.before, self.before_y = view, before, top
        if view:
            if view.focusWidget():
                view.focusWidget().clearFocus()
            self.setAttribute(Qt.WA_OpaquePaintEvent, False)
            self.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        self.out = Spring(1, OUT, .01, [self.update])
        self.start([], [])
        self.out.aim(0)

    def clear_old(self):
        if self.old:
            self.old.hide()
            if self.old not in self.desk.cache.values():
                self.old.deleteLater()
            self.old = None
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def take(self, view, first=0):
        """只拍内容。按行滑入时，行间露出的渐变底色和页签阴影不跟着动。"""
        image = QPixmap(self.ground.size())
        image.setDevicePixelRatio(self.ground.devicePixelRatio())
        image.fill(Qt.transparent)
        area = view.geometry()
        # 卡片页每分一段都要重新遍历卡片。沿用整页切换的分段大小，设置表单仍按小段画。
        pixels = 600_000 if isinstance(view, Board) else 100_000
        tall = max(4, int(pixels / max(1, area.width()) / image.devicePixelRatio() ** 2) // 4 * 4)
        y = area.y()
        while y <= area.bottom():
            if self.isHidden() or view is self.old and self.out.x < .02:
                return
            height = max(tall, (first - y + 3) // 4 * 4)
            part = QRect(area.x(), y, area.width(), min(height, area.bottom() + 1 - y))
            view.render(image, part.topLeft() - self.pos(), QRegion(part.translated(-view.pos())), QWidget.DrawChildren)
            y += height
            yield image
        return image

    def enter(self, view, way):
        self.lift()
        self.job = self.fill(view, way)
        if isinstance(view, Board):
            next(self.job, None)
        clock.work(self.job)

    def fill(self, view, way):
        # 滚动条要等排版完成才会出现，出现后卡片会变窄。
        QApplication.sendPostedEvents(view, QEvent.MetaCall)
        bands = self.desk.bands()
        cards = isinstance(view, Board) and bool(bands)
        if cards:
            # 第一行先画完、先露出来，下面几行趁首行动画进行时再画。
            remaining = self.take(view, self.y() + round(bands[0].bottom()))
            self.after = next(remaining, None)
            if self.after is None:
                return
            self.out.x = min(self.out.x, .35)
        else:
            self.after = yield from self.take(view)
        springs, movers = [], []
        for i, band in enumerate(bands):
            spring = Spring(.4 if cards and not i else 0, PAGE, .004)
            springs.append(spring)
            movers.append(self.desk.slide(self.after, band, spring, way * (16 + 4 * i)))
        self.start(movers, springs)
        for i, spring in enumerate(springs):
            if i:
                clock.after(i * .024, lambda s=spring: s in self.springs and s.aim(1))
            else:
                spring.aim(1)
        if cards:
            yield
            yield from remaining

    def follow(self):
        if not any(s in clock.moving for s in self.springs):
            # 只留当前设置页的一张，离开时直接用。改值、滚动、换色和缩放都会清掉它。
            last = self.after if self.y() == 88 else None
            self.stop()
            self.last = last
            return
        if self.after:
            # 快停稳时把最后一点交给真的控件。分数缩放下，照片和窗口的像素起点可能差半格。
            cover = cut((.99 - self.springs[-1].x) * 40)
            if cover < 1 and self.cover == 1:
                with QPainter(self.ground) as p:
                    p.drawPixmap(0, 0, self.after)
                self.setAttribute(Qt.WA_OpaquePaintEvent, False)
            self.cover = cover
        self.update()

    def stop(self):
        clock.drop(self.job)
        self.clear_old()
        for spring in self.springs:
            clock.moving.pop(spring, None)
        clock.moving.pop(self.out, None)
        self.cover = 1.
        self.ground = self.before = self.after = self.last = self.job = None
        self.movers, self.springs = [], []
        self.hide()

    def paintEvent(self, _):
        d = self.devicePixelRatioF()
        with QPainter(self) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
            if self.cover < 1:
                p.setOpacity(self.cover)
                p.drawPixmap(0, 0, self.ground)
                return
            if self.old:
                p.setOpacity(1 - cut(self.out.x))
            p.drawPixmap(0, 0, self.ground)
            if self.before and self.out.x > .01:
                p.setOpacity(cut(self.out.x))
                p.drawPixmap(0, self.before_y - self.y(), self.before)
            p.setOpacity(1)
            for mover in self.movers:
                p.save()
                mover(p, d)
                p.restore()


class SingleRun(NamedTuple):
    tile: Tile
    picked: frozenset[str]
    restore: Callable | None


class Desk(QWidget):
    """整个任务页。"""

    def __init__(self, page):
        super().__init__(page)
        self.page, self.task, self.trigger, self.only = page, None, False, True
        self.shelf = self.origin = None
        self.daily = False
        self.cache, self.job, self.making = {}, None, None
        self.board = self.cards = self.info = self.sheet = self.came = self.note = None
        self.list = TaskList(page)
        self.list.setParent(self)
        self.list.hide()
        self.list.picked.connect(page.select_task)
        self.list.play.connect(self.play)
        self.list.switched.connect(self.switch)
        self.list.resumed.connect(self.resume)
        self.right = QWidget(self)
        self.right.installEventFilter(self)

        def head():
            self.right.update(0, 0, self.right.width(), 118)

        self.title = Roll(head, shift=26, eps=.004)
        self.sub = Roll(head, shift=12, eps=.004)
        self.tip = Roll(self.right.update, shift=9, eps=.004)
        self.plans, self.loading_plan, self.temporary = None, False, None
        self.plan_row, self.clear_button = PlanRow(self), ClearButton(self)
        self.line = Line(head)      # 一键日常标题下面那一句
        self.tabs = Segments(['全部', '已选', '本次进度'], 0, 42, parent=self.right)
        self.tabs.picked.connect(self.tab)
        self.back = Pill('back', '一键日常', 'back', self.right)
        self.help = Pill('round', symbol='info', parent=self.right)
        self.presets = Pill('glass', '日常方案', parent=self.right)
        self.presets.setToolTip('保存当前清单，或预览并切换日常方案')
        self.presets.hide()
        self.presets.clicked.connect(self.open_presets)
        self.resume_preview = Pill('glass', '恢复预览', parent=self.right)
        self.resume_preview.setToolTip('只读预览上轮中断进度与可继续项目（不自动开跑）')
        self.resume_preview.hide()
        self.resume_preview.clicked.connect(self.open_resume_preview)
        self.hold = Pill('round', symbol='pause', parent=self.right)
        self.go = Pill('go', '运行', 'play', self.right)
        self.once = Pill('go', '单次运行', 'play', self.right)
        self.once.hide()
        self.once.clicked.connect(lambda: self.run_one(self.came))
        self.power = Toggle(parent=self.right)
        self.undo = Pill('soft', '撤销', parent=self.right)
        self.reset = Pill('soft', '恢复默认', 'reset', self.right)
        self.schedule = Pill('glass', '定时任务', 'clock', self.right)
        self.schedule.setToolTip('每天到点自己跑一键日常')
        self.schedule.width_.heard.append(self.arrange)     # 换字时宽度在变，旁边的跟着让
        self.schedule.hide()
        self.schedule.clicked.connect(self.open_schedule)
        for widget in (self.back, self.hold, self.power, self.undo):
            widget.hide()
        self.help.setToolTip('使用说明')
        self.hold.setToolTip('暂停')
        self.back.clicked.connect(self.fold)
        self.help.clicked.connect(self.explain)
        self.hold.clicked.connect(lambda: self.task and self.task.pause())
        self.go.clicked.connect(self.press)
        self.power.toggled.connect(lambda on: self.task and self.switch(self.task, on))
        self.undo.clicked.connect(self.take_back)
        self.reset.clicked.connect(self.restore)
        self.kept = QWidget(self)       # 收进「…」的几个按钮
        self.kept.hide()
        for widget in (self.help, self.presets, self.resume_preview, self.reset):
            widget.setParent(self.kept)
        self.dots = Pill('round', symbol='dots', parent=self.right)
        self.dots.setToolTip('更多操作')
        self.dots.clicked.connect(self.open_menu)
        self.stage = Stage(self)
        self.first_show = True
        self.said, self.undone, self.strip, self.busy, self.moved = 0, None, None, False, []
        self.timer = QTimer(self, interval=1000)
        self.timer.timeout.connect(self.refresh)
        self.wait_single = QTimer(self, interval=200, singleShot=True)
        self.wait_single.timeout.connect(self.refresh)
        self.setMinimumSize(0, 0)
        theme.changed.connect(self.repaint_all)
        QTimer.singleShot(1500, self, self.ask_time)

    # ---- 排版 ----
    def resizeEvent(self, _):
        self.list.setGeometry(0, 0, LIST, self.height())
        self.right.setGeometry(LIST, 0, max(self.width() - LIST, 0), self.height())
        self.stage.stop()
        self.arrange()

    def arrange(self):
        w = self.right.width()
        x = w - 14
        if not self.power.isHidden():
            self.power.move(w - 14 - self.power.width(), 24)
            x = w - 24 - self.power.width()
        end = (self.back, self.dots) if self.came else (self.dots, self.back)
        for widget in (self.go, self.once, self.hold, self.schedule, *end):
            if not widget.isHidden():
                x -= widget.width()
                widget.move(int(x), 14 + (44 - widget.height()) // 2)
                x -= 10
        self.room = x - GAP
        self.clear_button.setGeometry(w - 14 - self.go.width(), 86, self.go.width(), 44)
        top = 90
        self.tabs.move(GAP, top)
        head = self.tabs.isVisibleTo(self.right)
        if self.shelf:
            self.shelf.setGeometry(GAP - self.shelf.LEFT, 88, w - GAP + self.shelf.LEFT, self.height() - 88)
        if self.board:
            y = 149 - Board.TOP     # 和「路线」第一排一样高，切过去不跳
            self.board.setGeometry(GAP - Board.LEFT, y, w - GAP + Board.LEFT, self.height() - y)
        for view in (self.cards, self.info):
            if view:
                y = 138 if head else 88
                view.setGeometry(GAP - Cards.LEFT, y, w - GAP + Cards.LEFT, self.height() - y)
        self.place_undo()

    def place_undo(self):
        """日常页的「撤销」和方案、「清空」排在一行，别的页在标题按钮下面。"""
        end, on = self.clear_button.x() - 12, not self.undo.isHidden()
        if on and self.board and self.came is None:
            end -= self.undo.width()
            self.undo.move(end, 94)
            end -= 12
        elif on:
            self.undo.move(self.right.width() - self.undo.width() - 14, 56)
        self.plan_row.setGeometry(GAP, 86, max(1, end - GAP), 44)

    def eventFilter(self, obj, event):
        if obj is self.right and event.type() == QEvent.Paint:
            self.paint_head()
        return False

    def paint_head(self):
        with QPainter(self.right) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
            w = max(getattr(self, 'room', 300), 80)
            self.title.draw(p, QRectF(GAP, 10, w, 44), LEFT, theme.color('text'), face=font(32, 900, True), elide=True)
            self.sub.draw(p, QRectF(GAP + 1, 55, self.right.width() - GAP - 82, 20), LEFT, theme.color('text_secondary'), face=font(13), elide=True)
            if self.board and not self.board.isHidden():
                self.line.draw(p, GAP + 4, 92)
            self.soften(p, self.right)

    # ---- 底图 ----
    def host_sky(self, p):
        paint = getattr(self.window(), 'look_paint', None)
        if paint:
            paint(p)
        else:
            p.fillRect(self.window().rect(), theme.color('window'))

    def sky(self, p, widget):
        corner = widget.mapTo(self.window(), QPointF(0, 0))
        p.save()
        p.translate(-corner)
        self.host_sky(p)
        p.restore()

    def casting(self):
        """影子会落到清单上边的：标题那排玻璃按钮、方案那排和「清空」。"""
        return [one for one in (self.plan_row, self.clear_button, self.back, self.schedule, self.hold, self.go, self.once, self.dots)
                if not one.isHidden()]

    def thrown(self):
        """它们现在投下什么样的影子。"""
        return tuple((one.geometry().getRect(), one.mood()) for one in self.casting())

    def throw(self, p, widget):
        """它们的影子也是底图的一部分：清单从底下滚过去、贴着上边淡出时，影子不能被齐齐盖掉。"""
        p.translate(-QPointF(widget.mapTo(self.right, QPoint())))
        for one in self.casting():
            area = one.reach(QRegion(self.right.rect()))
            if area:
                p.drawPixmap(area.topLeft(), one._shadow(area))

    def soften(self, p, widget):
        """影子和光晕到右边缘时淡出，看不出被切断。"""
        side, d, size = 14, self.devicePixelRatioF(), self.right.size()
        key = size, d, glass.look(), glass.dark(), self.window().size()
        if self.strip is None or self.strip[0] != key:
            image = QPixmap(round(side * d), max(1, round(size.height() * d)))
            image.setDevicePixelRatio(d)
            image.fill(Qt.transparent)
            with QPainter(image) as q:
                q.translate(side - size.width(), 0)
                self.sky(q, self.right)
                q.resetTransform()
                q.setCompositionMode(QPainter.CompositionMode_DestinationIn)
                brush = ramp(QLinearGradient(0, 0, side, 0))
                q.fillRect(QRectF(0, 0, side, size.height()), brush)
            self.strip = key, image
        corner = widget.mapTo(self.right, QPointF(0, 0)) if widget is not self.right else QPointF(0, 0)
        p.drawPixmap(QPointF(size.width() - side, 0) - corner, self.strip[1])

    def repaint_all(self):
        self.strip = None
        self.stage.stop()
        for widget in (self.right, self.board, self.cards and self.cards.body, self.list):
            if widget:
                widget.update()
        if self.info:
            self.info.refresh()

    # ---- 选任务 ----
    def rebuild(self):
        self.list.rebuild(self.page.onetime_tasks, self.page.trigger_tasks)
        self.list.select(self.page.selected_task)
        for view in self.cache.values():
            if view is not self.stage.old:
                view.deleteLater()
        self.cache.clear()

    # ---- 「路线」「辅助」 ----
    def open_page(self, name):
        """跟着某张卡片走的页面，比如打轴。"""
        dock = self.window().dock
        if name in dock.pages:
            dock.go(dock.place(name), dock.pages[name])

    def timed(self, state):
        """「运行」旁边的定时：开没开一眼看得出，几点放在停留提示里。"""
        self.schedule.set('定时要重设' if state.repair else '定时已开' if state.at else '定时任务')
        self.schedule.setToolTip(f'每天 {state.at} 自己跑一键日常' if state.at else '每天到点自己跑一键日常')
        self.arrange()

    def ask_time(self):
        from src import daily_timer
        daily_timer.run_request(self, 'read', '', self.timed)

    @property
    def daily_task(self):
        return next((t for t in self.page.onetime_tasks if getattr(t, 'manual_daily', False)
                     and not getattr(t, 'weekly_only', False)), None)

    def visit(self, name):
        """专项入口没有日常，回到第一项可用任务。"""
        if name in ('日常', '任务'):
            self.origin = None
            daily = self.daily_task
            if daily is None:
                tasks = self.page.onetime_tasks or self.page.trigger_tasks
                return self.page.select_task(tasks[0] if tasks else None)
            return self.page.select_task(daily) if self.task is not daily or self.came is None else self.fold()
        self.show_shelf(name)

    def show_shelf(self, name):
        if self.shelf and self.shelf.name == name:
            return
        way = -1 if self.origin == name and self.task else 1
        self.origin = name
        animate, stage = seen(self.right), self.stage
        if not animate:
            stage.stop()
        elif not stage.isHidden() and not stage.old:
            top = stage.y()
            stage.leave(88, before=stage.after if stage.cover < 1 else stage.grab())
            stage.before_y = top
        elif stage.isHidden():
            old = self.info if self.info and not self.info.isHidden() else self.cards or self.board or self.shelf
            stage.leave(88, old, cards=True)
        self.put_away(None)
        self.task, self.trigger, self.daily = None, False, False
        self.title.put({'辅助': '边玩边帮忙'}.get(name, name), animate=animate, start=.6)
        self.sub.put(SAY[name], animate=animate, start=.6)
        for widget in (self.go, self.hold, self.power, self.schedule, self.dots, self.back):
            widget.hide()
        self.dots.setVisible(name == '路线')
        self.shelf = PAGES[name](self, name, self.right)
        self.arrange()

        def enter():
            if stage.old:
                stage.before = yield from stage.take(stage.old)
                stage.clear_old()
            self.job = None
            self.shelf.show()
            if not stage.isHidden():
                stage.base(88)
                stage.enter(self.shelf, way)
        if animate and stage.old:
            self.job = enter()
            clock.work(self.job)
        elif animate:
            next(enter(), None)
        else:
            self.shelf.show()
        self.right.update()

    def open_menu(self):
        """「…」：不常用的几样，从按钮里长出来。"""
        if self.shelf and self.shelf.name == '路线':
            return self.shelf.more()
        rows = [('使用说明', self.explain)] if getattr(self.task, 'instructions', None) else []
        if self.daily and self.came is None and not base.task_active(self.task):
            rows += [('恢复预览', self.open_resume_preview), ('时间上限和报告', self.open_limits)]
            if getattr(og.my_app, 'last', None):
                rows += [('详细结果', og.my_app.show_last)]
        if self.task and self.task.default_config:
            rows += [('恢复默认', self.restore)]
        self.menu = Menu(self.dots, [name for name, _ in rows], -1, lambda i: rows[i][1]())
        self.menu.popup()

    def cancel_build(self):
        clock.drop(self.job)
        self.job = None
        if self.making:
            self.making.deleteLater()
            self.making = None

    def put_away(self, target):
        """只留最近三页。进度、展开的子页和带定时器的控件不留。"""
        self.plan_row.hide()
        self.clear_button.hide()
        self.close_sheet(True)
        self.cancel_build()
        self.reset.setParent(self.kept)
        if self.shelf:
            self.shelf.hide()
            if self.shelf is not self.stage.old:
                self.shelf.deleteLater()
            self.shelf = None
        main = self.board or self.cards
        if self.board and self.board.running:
            for tile in self.board.tiles:
                tile.flow.jump(0)
                tile.glow.jump(0)
        if main and not any(timer.isActive() for timer in main.findChildren(QTimer)):
            self.cache[self.task] = main
            if len(self.cache) > 3:
                oldest = next(t for t in self.cache if t is not target)
                self.cache.pop(oldest).deleteLater()
        for view in (self.board, self.cards, self.info):
            if view and view is not self.stage.old:
                view.hide()
                if view not in self.cache.values():
                    view.deleteLater()
        self.board = self.cards = self.info = self.came = None
        self.said += 1
        self.undone = None
        for button in (self.tabs, self.back, self.once, self.undo):
            button.hide()

    def show_task(self, task, trigger):
        if trigger and task is not None and not deep(task):     # 「辅助」那一行里就调完了，没有单独的一页
            return self.show_shelf('辅助')
        detail = self.page.detail
        detail.task, detail.is_trigger = task, trigger
        if task is self.task and self.came is None:
            self.trigger = trigger
            return self.refresh()
        self.list.select(task)
        # 从「路线」「辅助」进来时 self.task 是空的，那一页本身就是要换下去的画面。
        animate = (self.task is not None or self.shelf is not None) and task is not None and seen(self.right)
        stage = self.stage
        if not animate:
            stage.stop()
        elif not stage.isHidden() and not stage.old:
            top = stage.y()
            stage.leave(88, before=stage.after if stage.cover < 1 else stage.grab())
            stage.before_y = top
        elif stage.isHidden():
            old = self.info if self.info and not self.info.isHidden() else self.cards or self.board or self.shelf
            stage.leave(88, None if stage.last else old, stage.last, cards=task is self.daily_task)
        self.put_away(task)
        self.task, self.trigger = task, trigger
        if task is None:
            return
        self.title.put(base.display_name(task).replace('（实验）', ''), animate=animate, start=.6)
        self.sub.put(summary(task), animate=animate, start=.6)
        self.help.setVisible(bool(getattr(task, 'instructions', None)))
        self.busy = bool(base.task_active(task))
        # 单独的重案回顾借用一键日常的执行和收尾，没有日常那张清单，按普通任务显示自己的设置。
        self.daily = bool(getattr(task, 'manual_daily', False)) and not getattr(task, 'weekly_only', False)
        self.words = ['全部', '已选', '本次进度'] if self.daily else ['设置', '本次进度']
        self.dots.setEnabled(True)
        self.dots.show()
        # 不是从哪一格点进来的（命令行或别处直接打开这一项），也要退得回去
        if not self.daily and (home := self.origin or self.daily_task and '一键日常'):
            self.back.set(home, 'back', 'back')
            self.back.show()
        self.refresh()
        cached = self.cache.get(task)
        ready = (cached or self.daily) and not stage.old
        if ready and not self.daily:
            ready = weekly.grouped(shown(task, cached.body.keys), task.config) == [f.key for f in cached.body.fields]
        if animate and not ready:
            self.job = self.build()
            clock.work(self.job)
        else:
            for _ in self.build():
                pass

    def build(self):
        stage, task = self.stage, self.task
        if stage.old:
            stage.before = yield from stage.take(stage.old)
            stage.clear_old()
        view = self.cache.pop(task, None)
        if self.daily:
            from src.daily_flow.daily_plans import open_plans
            if not self.plans or self.plans.task is not task:
                try:
                    self.plans, self.plan_notice = open_plans(task)
                except ValueError as error:
                    self.plans = None
                    self.plan_notice = str(error)
                if self.plans and not self.plans.cleared:
                    from src.look.desk_meta import adopt_training
                    training = next((t for t in self.page.onetime_tasks if type(t).__name__ == 'TrainingTask'), None)
                    if training:
                        try:
                            adopt_training(task, training, self.plans.touched)
                        except ValueError as error:
                            self.plan_notice = str(error)
            if self.plans:
                self.plan_row.sync()
            self.board = view or Today(self, task, self.right)
            if view:
                view.resume()
            self.board.show()
        else:
            if view:
                self.making = view
                for field in view.body.fields:
                    field.refresh()
                view.body.words(still=True)
            else:
                view = self.making = Cards(self, task, [], groups(task), self.right)
                view.verticalScrollBar().valueChanged.connect(self.stage.stop)
                yield
            body = view.body
            body.resize(self.right.width() - GAP + Cards.LEFT, body.height())
            body.keys = [*common(task), *body.rest]
            yield from deal_rows(body, body, shown(task, body.keys), 'card')
            self.making = None
            self.cards = view
            self.reset.setParent(body)
        self.job = None
        self.counted()
        if not self.daily:
            self.tabs.set_current(0, False)
        self.hint()
        self.refresh()
        if self.board and getattr(self, 'plan_notice', None):
            self.hint(self.plan_notice)
            self.plan_notice = None
        if self.info and not self.info.isHidden():
            return
        if self.cards:
            self.cards.show()
            self.cards.body.arrange()
        if not stage.isHidden():
            top = 88 if self.tabs.isHidden() else 132
            stage.base(top)
            stage.enter(self.board or self.cards, 1)

    def swap(self, change, way=1):
        """只换页签下方。连点时从眼前这一帧接着走。"""
        stage = self.stage
        top = 88 if self.tabs.isHidden() else 132
        if not seen(self.right):
            stage.stop()
            return change()
        area = self.right.rect().adjusted(0, top, 0, 0)
        win = self.right.window()
        area.translate(self.right.mapTo(win, QPoint()))
        before = win.grab(area) if stage.isHidden() or stage.cover < 1 else stage.grab()
        stage.stop()
        view = change()
        stage.leave(top, before=before)
        stage.enter(view, way)

    @staticmethod
    def slide(image, band, spring, far):
        def draw(p, d):
            if spring.x > .01:
                p.setOpacity(cut(spring.x * 1.5 - .22))
                y = round(band.y() * d)
                p.drawPixmap(QPointF(0, y / d + snapped(far * (1 - spring.x), d)), image,
                             QRectF(0, y, image.width(), round(band.bottom() * d) - y))
        return draw

    def bands(self):
        """按卡片的行把画面切成几条，进场时依次晚一点点。"""
        w, h, start = self.stage.width(), self.stage.height(), self.stage.y()
        cuts = [start]
        if self.shelf and not self.shelf.isHidden():
            cuts += [self.shelf.y() - self.shelf.offset + t for t in sorted({s.y.to - 5 for s in self.shelf.tiles})[1:]]
        elif self.board and not self.board.isHidden():
            cuts += [self.board.y() - self.board.offset + t for t in sorted({s.y.to - 5 for s in self.board.tiles if s.o.to})[1:]]
        elif self.cards and not self.cards.isHidden():
            body = self.cards.body
            top = self.cards.y() - self.cards.verticalScrollBar().value()
            cuts += [top + f.y() - 5 for f in body.fields[1:]] + ([top + body.title - 4] if body.tiles else [])
        cuts = sorted({round(c - start) for c in cuts if start <= c < h + start}) + [h]
        return [QRectF(0, a, w, b - a) for a, b in zip(cuts, cuts[1:]) if b > a]

    # ---- 页签 ----
    def tab(self, index):
        name = self.words[index]
        if not self.board or name == '本次进度':
            self.close_sheet(now=self.board is not None)
        if name == '本次进度':
            return self.swap(lambda: self.show_info(True))
        if self.info and not self.info.isHidden():
            return self.swap(lambda: self.show_info(False, name == '已选'), -1)
        if self.board:
            self.stage.stop()
            self.board.show_only(name == '已选')

    def choose(self, index):
        self.tabs.set_current(index)
        self.tab(index)

    def show_info(self, on, only=False):
        if on and not self.info:
            self.info = Info(self, self.right)
        view = self.board or self.cards
        if self.info:
            self.info.setVisible(on)
            if on:
                self.info.refresh()
        if not on and self.board:
            self.board.show_only(only, still=True)
        view.setVisible(not on)
        self.arrange()
        self.right.update()
        return self.info if on else view

    def counted(self):
        """页签上的数目；有进度可看时才有第三个页签。一键日常只有一页，不用页签。"""
        if self.daily:
            return False
        info = bool(self.task.info) or base.task_active(self.task) and not self.trigger
        names = self.words if info else self.words[:-1]
        if self.board:
            names = ['全部', f'已选 {sum(self.board.picked(t) for t in self.board.tiles)}', *names[2:]]
        if self.tabs.options != names:
            if (self.stage.job or self.stage.last) and len(self.tabs.options) != len(names):
                self.stage.stop()
            self.tabs.set_options(names)
        return info

    # ---- 一句话提示 ----
    def locked(self):
        from src.daily_preset_dialog import busy
        return bool(self.board and (self.board.running or busy(self.task)
                                    or self.task.executor.onetime_task_queue))

    def plan_controls(self):
        visible = bool(self.board and self.came is None and self.plans and not self.board.running)
        for widget in (self.plan_row, self.clear_button):
            widget.setVisible(visible)
            widget.setEnabled(visible and not self.locked())
        if visible:
            self.clear_button.sync(self.plans.cleared)

    def save_plan(self):
        if self.plans and self.board and not self.loading_plan and not self.temporary:
            try:
                self.plans.touched()
                self.plan_row.sync()
            except ValueError as error:
                self.hint(str(error))

    def change_plan(self, method, *args):
        if not self.board or self.locked() or self.came:
            return
        self.close_sheet(True)
        self.board.cancel()
        self.loading_plan = True
        try:
            method(*args)
            self.reload()
            self.board.scroll_to(0)
            self.plan_row.sync()
            self.hint()
            self.refresh()
        except ValueError as error:
            self.hint(str(error))
        finally:
            self.loading_plan = False

    def clear_plan(self):
        self.change_plan(self.plans.restore if self.plans.cleared else self.plans.clear)

    def choose_plan(self, button):
        if self.locked():
            return
        name, plans = button.name, self.plans
        if not name:
            return self.name_plan()
        if name != plans.active or plans.cleared:
            return self.change_plan(plans.switch, name)
        rows = [('改名', lambda: self.name_plan(name))]
        if name != plans.base:
            rows.append(('删除', lambda: self.change_plan(plans.delete, name)))
        rows.append(('分享到工坊', self.share_plan))
        self.menu = Menu(button, [label for label, _ in rows], -1, lambda i: rows[i][1]())
        self.menu.popup()

    def name_plan(self, old=None):
        from PySide6.QtWidgets import QLineEdit
        from ok.ui.qt.kit import Dialog
        dialog = Dialog(self, '方案改名' if old else '存为新方案', ok_text='保存', cancel_text='取消', width=360)
        field = QLineEdit(old or '')
        field.setAccessibleName('方案名字')
        field.setPlaceholderText('方案名字')
        dialog.body.addWidget(field)
        plans = self.plans
        dialog.accepted.connect(lambda: self.change_plan(plans.rename, old, field.text().strip()) if old
                                else self.change_plan(plans.add, field.text().strip()))
        dialog.accepted.connect(dialog.deleteLater)
        dialog.rejected.connect(dialog.deleteLater)
        dialog.open()
        field.selectAll()
        field.setFocus()

    def share_plan(self):
        from src.daily_flow import daily_presets
        from src.workshop_cloud import workshop_origin
        from ok.ui.qt.kit import Dialog
        from PySide6.QtWidgets import QFileDialog
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        if self.locked():
            return
        try:
            data = daily_presets.capture(self.task.config)
            preview = daily_presets.preview(data)
            url = workshop_origin()
            dialog = Dialog(self, '分享到工坊', preview, ok_text='保存方案并打开工坊',
                            cancel_text='取消', width=540, scroll_message=True)
            if dialog.exec():
                path, _ = QFileDialog.getSaveFileName(self, '保存日常方案', '日常方案.json', 'JSON (*.json)')
                if path:
                    from pathlib import Path
                    daily_presets.write_json(Path(path), data)
                    QDesktopServices.openUrl(QUrl(url))
            dialog.deleteLater()
        except (ValueError, OSError) as error:
            self.hint(str(error))

    def told(self):
        from src.daily_flow import plain
        if not self.board.running:
            return []
        if self.temporary:
            return [(f'单次运行 · {self.temporary.tile.name}', 'now')]
        return plain.headline(self.task) or [('正在准备日常', '')]

    def headline(self):
        if self.board and self.came is None:
            self.plan_controls()
            if self.undone is None:
                self.line.put(self.told(), seen(self.right))
            if self.locked():
                text = '任务正在运行或排队，结束后才能换方案或清空。' + registry.STOP_TIP
            elif self.plans and self.plans.cleared:
                text = '点 ▶ 就只跑这一件；点卡片可以多选几件，再按「运行」'
            else:
                text = f'按编号的顺序做，按住可以拖动。{registry.STOP_TIP}'
            self.sub.put(text)

    def hint(self, text=None, back=None):
        if not self.board:
            self.undo.hide()
            return
        self.said += 1
        mine, self.undone = self.said, back
        self.line.put(self.told())
        if text and not back:
            self.sub.put(text)
        self.undo.setVisible(back is not None)
        self.place_undo()
        if back:
            self.headline()
        if text:
            clock.after(4.6, lambda: self.said == mine and self.hint())
        else:
            self.headline()

    def take_back(self):
        if self.undone and not self.locked():
            self.undone()
        self.hint()

    def open_schedule(self):
        from src.daily_timer_ui import show_settings
        show_settings(self, self.timed)

    def open_presets(self):
        if self.daily and self.came is None:
            from src.daily_preset_dialog import show_presets
            show_presets(self)

    def open_resume_preview(self):
        if self.board and self.came is None and self.task is self.board.task:
            from src.daily_resume_dialog import show_resume_preview
            show_resume_preview(self)

    def open_limits(self):
        """跑多久算超时、存不存报告、共享预算：很少改，收在「…」里。"""
        _, _, symbol, text, _, every = daily_items(self.task)[-1][1][0]
        tile = Tile(self.board, 'limits', '时间上限和报告', symbol, text, (), every)
        tile.w = 60
        tile.x.jump(self.board.width() - 260)
        tile.y.jump(-70)

        def change():
            self.came = tile
            self.plan_controls()
            for widget in (self.board, self.undo, self.schedule):
                widget.hide()
            self.cards = Cards(self, self.task, list(every), [], self.right)
            self.cards.show()
            self.title.put(tile.name)
            self.sub.put('改完直接生效')
            self.back.set('一键日常', 'back', 'go')
            self.back.show()
            self.refresh()
            self.cards.body.arrange()
            return self.cards
        self.close_sheet(True)
        self.swap(change)

    def restore(self):
        task = self.task
        if task is None or base.task_active(task):
            return
        before = dict(task.config)
        task.config.reset_to_default()

        def back():
            for key, value in before.items():
                if key != ADVANCED and task.config.get(key) != value:
                    task.config[key] = value
            self.reload()
        self.reload()
        if self.board:
            self.hint('已恢复默认设置', back)

    def reload(self):
        self.stage.stop()
        if self.board:
            self.board.order = daily_order.arranged(self.task.config)
            for tile in self.board.tiles:
                tile.tick(self.board.picked(tile), (0., 0.))
            self.board.changed()
            self.board.place()
        if self.cards:
            for field in self.cards.body.fields:
                field.refresh()
            self.cards.body.build()
            self.cards.body.words()

    def explain(self):
        """「i」：说明从按钮里长出来，再点一下收回去。"""
        if self.note is None:
            self.note = Help(self)
        if not self.note.isVisible():
            self.note.tell(self.task)
        self.note.toggle(self.dots, above=False)

    # ---- 小窗和整页 ----
    def open_sheet(self, owner, tile, count):
        self.stage.stop()
        if isinstance(owner, Today) and tile.full_page():
            return self.unfold(tile)
        if self.sheet and self.sheet.tile is tile:
            return self.sheet.turn()
        self.close_sheet()
        self.sheet = Sheet(self, owner, tile, count)

    def close_sheet(self, now=False):
        for page in (self.board, self.shelf):
            if page:
                page.pending_sheet = None
                if now:
                    page.dismiss_sheets()
        if self.sheet:
            self.sheet.close_now() if now else self.sheet.turn(False)
            self.sheet = None

    def edited(self, source):
        """小窗和整页改的是同一份设置，改完把另一处也刷新。"""
        self.stage.stop()
        self.save_plan()
        for view in (self.cards.body if self.cards else None, self.board):
            if view and view is not source:
                view.words()
        if self.cards and self.cards.body is not source:
            for field in self.cards.body.fields:
                field.refresh()

    def release_header(self):
        """同页切换不会触发换页通知，正在收起的提示条不能继续垫着旧标题栏。"""
        win = self.window()
        head = QRect(self.right.mapTo(win, QPoint()), self.right.size())
        head.setHeight(138)
        for twin in win.findChildren(Twin, options=Qt.FindDirectChildrenOnly):
            if twin.moving and twin.back is not None and twin.geometry().intersects(head):
                twin.live()

    def unfold(self, tile):
        """从卡片原位直接展开，不经过中间小窗。"""
        board = self.board
        at = tile.rect().translated(board.x(), board.y())
        rows = {}
        self.close_sheet(True)
        self.release_header()
        self.came = tile
        self.plan_controls()
        self.schedule.hide()
        self.presets.hide()
        self.resume_preview.hide()
        board.hide()
        self.tabs.hide()
        self.reset.hide()
        self.undo.hide()
        self.cards = Cards(self, tile.task, tile.settings(), [], self.right)
        self.back.set('返回一键日常', 'back', 'glass')
        self.cards.show()
        self.title.put(tile.name, animate=False)
        self.sub.put('按当前设置单独运行，日常勾选和顺序不变', animate=False)
        self.back.show()
        self.refresh()
        self.cards.body.arrange()
        if seen(self.right):
            self.grow_cards(at, rows, tile)

    def grow_cards(self, at, rows, tile):
        body, d = self.cards.body, self.devicePixelRatioF()
        top = QPointF(self.cards.x(), self.cards.y())
        ghost, head = Spring(1, (.24, 1.), .01), Spring(0, (.46, .86), .002)
        movers, springs = [], [ghost, head]

        def shade(p, _):
            if ghost.x > .02:
                p.setOpacity(cut(ghost.x))
                glass.plate(p, at, 'window', d)

        movers.append(shade)
        for i, field in enumerate(body.fields):
            end = QRectF(field.geometry()).translated(top)
            start = rows.get(field.key)
            known = start is not None
            start = start or QRectF(at.x() + 12, at.bottom() - 52, at.width() - 24, 40)
            spring = Spring(0, (.48, .85), .002)
            springs.append(spring)
            movers.append(self.card_mover(field, picture(field), start, end, spring, known))
            clock.after(i * .016 if known else .06 + i * .018, lambda s=spring: s.aim(1))
        buttons = picture(self.right, QRect(int(self.back.x()) - 6, 0, self.right.width() - int(self.back.x()) + 6, 86))

        def chrome(p, _):
            p.setOpacity(cut(head.x * 1.6))
            p.drawPixmap(QPointF(self.back.x() - 6, 0), buttons)

        def title(p, _):
            x = head.x
            size = mix(.44, 1, x)
            p.translate(mix(at.x() + 63, GAP, x), mix(at.y() + 13, 10, x))
            p.scale(size, size)
            p.setFont(font(32, 900, True))
            p.setPen(theme.color('text'))
            p.drawText(QRectF(0, 0, 600, 44), Qt.AlignLeft | Qt.AlignVCenter, tile.name)

        def note(p, _):
            p.setOpacity(cut((head.x - .5) * 2.4))
            p.setFont(font(13))
            p.setPen(theme.color('text_secondary'))
            p.drawText(QRectF(GAP + 1, 55, 500, 20), Qt.AlignLeft | Qt.AlignVCenter, self.sub.now)

        movers += [chrome, title, note]
        self.stage.play(movers, springs)
        ghost.aim(0)
        head.aim(1)

    @staticmethod
    def card_mover(field, image, start, end, spring, known):
        def draw(p, d):
            x = spring.x
            if x <= 0 and not known:
                return
            box = QRectF(mix(start.x(), end.x(), x), mix(start.y(), end.y(), x),
                         max(40, mix(start.width(), end.width(), x)), max(30, mix(start.height(), end.height(), x)))
            p.setOpacity(cut(x * 3 + .25) if known else cut((x - .12) * 2.4))
            glass.plate(p, box, 'card', d, lit=.8 * cut(field.lit.x) * cut(x))
            p.setClipPath(glass.shape(box, min(26, box.height() / 2)))
            p.setOpacity(cut((x - .35) * 2.2))
            w, h = image.width() / d, image.height() / d
            half = w * .5
            y = box.center().y() - h / 2
            p.drawPixmap(QRectF(box.x(), y, half, h), image, QRectF(0, 0, half * d, h * d))
            p.drawPixmap(QRectF(box.right() - (w - half), y, w - half, h), image, QRectF(half * d, 0, (w - half) * d, h * d))
        return draw

    def fold(self):
        """返回：几张卡收回那一块，清单跟着浮出来。"""
        tile, cards = self.came, self.cards
        if not tile and self.origin:
            return self.show_shelf(self.origin)
        if not tile and not self.daily and self.daily_task:
            return self.visit('日常')
        if not tile or not self.board:
            return
        self.close_sheet(True)
        self.release_header()
        d, top = self.devicePixelRatioF(), QPointF(cards.x(), cards.y() - cards.verticalScrollBar().value())
        live = seen(self.right)
        parts = [(QRectF(f.geometry()).translated(top), picture(f), cut(f.lit.x)) for f in cards.body.fields] if live else []
        self.came = self.cards = None
        cards.hide()
        cards.deleteLater()
        self.board.show()
        self.back.hide()
        self.back.set(kind='back')
        self.board.words()
        self.title.put(base.display_name(self.task), -1)
        self.sub.put(summary(self.task), -1)
        self.hint()
        self.refresh()
        self.arrange()
        self.stage.stop()
        if not live:
            return
        goal = tile.rect().translated(self.board.x(), self.board.y())
        whole, show = picture(self.right), Spring(0, PAGE, .004)
        movers, springs = [self.slide(whole, QRectF(self.right.rect()), show, -14)], [show]
        for i, (start, image, lit) in enumerate(parts):
            spring = Spring(0, (.36, 1.), .004)
            springs.append(spring)

            def draw(p, d, start=start, image=image, lit=lit, spring=spring):
                x = spring.x
                if x > .98:
                    return
                box = QRectF(mix(start.x(), goal.x(), x), mix(start.y(), goal.y(), x),
                             mix(start.width(), goal.width(), x), mix(start.height(), goal.height(), x))
                p.setOpacity(cut((1 - x) * 1.7))
                glass.plate(p, box, 'card', d, lit=.8 * lit)
                p.setOpacity(cut(1 - x * 3.4))
                p.drawPixmap(QPointF(box.x(), box.center().y() - image.height() / d / 2), image)
            movers.append(draw)
            clock.after(i * .009, lambda s=spring: s.aim(1))
        self.stage.play(movers, springs)
        show.aim(1)

    # ---- 启动、停止、刷新 ----
    def resume(self):
        """接着看画面。和右上角的按钮是同一件事。"""
        if base.og.executor.exclusive_owner is None:
            base.og.app.start_controller.start()

    def run_one(self, tile):
        if not self.board or tile not in self.board.tiles or self.temporary or self.locked():
            return self.refresh()
        self.close_sheet(True)
        target = tile.task
        picked = frozenset(t.key for t in self.board.tiles if self.board.picked(t))
        restore = None
        if target is self.task:
            if not self.plans:
                return self.hint('日常方案不可用，请检查后重试')
            try:
                restore = self.plans.borrow_selection(tile.key)
            except (ValueError, OSError) as error:
                return self.hint(str(error))
        self.temporary = SingleRun(tile, picked, restore)
        try:
            self.play(target)
        except Exception:
            if self.temporary:
                self.finish_one()
            raise

    def finish_one(self):
        restore = self.temporary.restore
        if restore:
            try:
                restore()
            except (ValueError, OSError) as error:
                return self.hint(str(error))
        self.temporary = None

    def press(self):
        """右上角的键。从清单点进来的设置页上只管停止和继续，不从这里开始整个日常。"""
        task = self.temporary.tile.task if self.temporary and self.board else self.task
        if self.board and (self.came or self.temporary) and not (base.task_active(task) or task.enabled and task.paused):
            return self.refresh()
        if self.temporary and self.board:
            return self.play(task)
        if self.board and not base.task_active(task) and not any(self.board.picked(t) for t in self.board.tiles):
            return self.hint('请先点亮要跑的卡片')
        self.play(task)

    def play(self, task):
        if task is None:
            return
        if task in self.page.trigger_tasks:
            return self.resume()
        base.stop_task(task) if base.task_active(task) else base.start_task(task, self)
        self.refresh()

    def switch(self, task, on):
        if bool(task.enabled) != on:
            base.set_trigger_enabled(task, on)

    def refresh(self):
        if self.temporary:
            from src.daily_preset_dialog import busy
            target = self.temporary.tile.task
            if not busy(target):     # 从排队到开始的空隙里仍要保留本次执行范围
                self.wait_single.stop()
                self.finish_one()
            elif not target.enabled and not base.task_active(target) and not self.wait_single.isActive():
                # 取消会先移出启动队列，启动线程退出后没有下一次通知。页面隐藏也要归还。
                self.wait_single.start()
        self.list.refresh()
        if self.shelf:
            self.shelf.refresh()
        action = self.cards.body.action if self.cards else None
        if action:
            action.refresh()
        task = self.task
        if task is None:
            return
        active = base.task_active(task) or bool(self.board and self.temporary)
        if self.trigger:
            hint = assist_hint(task)
            self.sub.put(hint or summary(task), animate=False)
            self.go.setVisible(bool(hint) and task.executor.connected())
            self.go.set(resume_label(), 'play', 'go')
            self.hold.hide()
            self.power.show()
            if self.power.isChecked() != bool(task.enabled):
                self.power.blockSignals(True)
                self.power.setChecked(bool(task.enabled))
                self.power.blockSignals(False)
        else:
            self.power.hide()
            waiting = self.came is not None
            running = self.temporary.tile.task if self.board and self.temporary else task
            paused = bool(running.enabled and running.paused)
            self.once.setVisible(isinstance(self.came, Today.make) and not active and not paused)
            self.once.setEnabled(not self.once.isHidden() and not self.locked())
            if self.sheet and self.sheet.once:
                self.sheet.once.setEnabled(not self.locked())
            self.go.setVisible(not waiting or active or paused)
            self.hold.setVisible(bool(task.enabled and task.running and not task.paused) and not waiting)
            self.go.set('继续' if paused else '停止' if active else '运行',
                        'stop' if active and not paused else 'play', 'stop' if active and not paused else 'go')
        if self.cards and self.cards.body.config_type is not self.cards.body.task.config_type:
            # 运行后多选项变了，旧控件里还是建表时的那一份。
            body = self.cards.body
            body.config_type = body.task.config_type
            for field in body.fields:
                field.hide()
                field.deleteLater()
            body.fields = []
            body.build()
        ready = self.board is not None or self.cards is not None
        self.reset.setVisible(ready and bool(task.default_config) and not (active and not self.trigger)
                              and (self.came is None or self.board is None))
        self.presets.setVisible(self.daily and self.came is None and not active)
        self.schedule.setVisible(self.daily and self.came is None and not active)
        self.resume_preview.setVisible(self.daily and self.came is None and not active)
        if self.came is None and ready:
            info = self.counted()
            if not info and self.info and not self.info.isHidden():
                self.stage.stop()
                self.tabs.set_current(int(self.only) if self.board else 0, False)
                self.show_info(False, self.only)
            self.tabs.setVisible(info)
        if self.cards and self.came is None and not self.trigger and active != self.busy:
            self.busy = active
            if active and (self.info is None or self.info.isHidden()):
                self.choose(1)  # 单独任务一开始就看进度，想改设置随时切回去
        if self.board and not self.trigger:
            self.board.follow(active or task.running is True)
        if self.info and not self.info.isHidden():
            self.info.refresh()
        self.arrange()
        self.right.update()
        tasks = [*self.page.onetime_tasks, *self.page.trigger_tasks]
        if action:
            tasks.append(action.task)
        busy = any(base.task_active(t) for t in tasks if not getattr(t, 'paused', False))
        if busy and self.isVisible() and not self.window().isMinimized():
            if not self.timer.isActive():
                self.timer.start()
        else:
            self.timer.stop()

    def showEvent(self, _):
        self.refresh()
        if self.first_show:
            self.first_show = False
            QTimer.singleShot(0, self, self.prepare_transition)

    def prepare_transition(self):
        # Qt 首次 render 还会处理窗口内积压的布局。初次显示后先画一个像素，不等点击时才做。
        if seen(self.right):
            self.right.render(QPixmap(1, 1), QPoint(), QRegion(0, 0, 1, 1), QWidget.RenderFlag(0))

    def hideEvent(self, _):
        self.timer.stop()
        self.stage.stop()
        self.close_sheet(True)


    def settle(self):
        """进了主窗口以后：盯着最小化；框架原来的列表和详情挪到看不见的地方，换颜色时不用陪着重刷。"""
        if vars(self.page).get('desk') is not self:
            return  # 已经退回原来的界面
        self.window().installEventFilter(self.watcher)
        self.attic = QWidget(self.window())
        self.attic.hide()
        body = self.page.layout().itemAt(1).layout()
        for widget in (self.page.list_holder, self.page.detail):
            self.moved.append((widget, body, body.stretch(body.indexOf(widget))))
            widget.setParent(self.attic)

    def unsettle(self):
        for widget, body, share in self.moved:
            widget.setParent(self.page)
            body.addWidget(widget, share)
        self.moved = []


class Info(QTextBrowser):
    """这一轮的进度和结果，字可以选中复制。"""

    def __init__(self, desk, parent):
        super().__init__(parent)
        self.desk, self.last = desk, None
        self.setObjectName('runInfo')
        self.setFrameShape(QFrame.NoFrame)
        self.setOpenLinks(False)
        self.setFont(font(13))
        self.document().setDocumentMargin(0)
        self.setViewportMargins(Cards.LEFT + 22, 22, 36, 22)
        self.setStyleSheet('QTextBrowser#runInfo {background: transparent; border: none}')
        self.viewport().setAutoFillBackground(False)
        self.installEventFilter(self)

    def refresh(self):
        from html import escape
        from ok.ui.qt.widget.UpdateConfigWidgetItem import value_to_string
        info = dict(self.desk.task.info or {}) if self.desk.task else {}
        soft, strong = theme.color('text_secondary').name(), theme.color('text').name()
        rows = ''.join(
            f'<tr><td width="150" style="color:{soft}; padding:7px 22px 7px 0">{escape(str(base._app_tr(k)))}</td>'
            f'<td style="color:{strong}; padding:7px 0">{escape(str(base._app_tr(value_to_string(v))))}</td></tr>'
            for k, v in info.items())
        html = f'<table width="100%">{rows}</table>' if rows else f'<p style="color:{soft}">开始运行后，进度会显示在这里。</p>'
        if html != self.last:
            bar = self.verticalScrollBar()
            keep = bar.value()
            self.last = html
            self.setHtml(html)
            bar.setValue(keep)

    def eventFilter(self, obj, event):
        if obj is self and event.type() == QEvent.Paint:
            with QPainter(self) as p:
                p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
                high = min(self.height() - 30, max(76, self.document().size().height() + 38))
                glass.plate(p, QRectF(Cards.LEFT, 6, self.width() - Cards.LEFT - 14, high), 'card', self.devicePixelRatioF())
        return False


class Watcher(QObject):
    """窗口最小化时停表，还原后立刻补一次。"""

    def __init__(self, desk):
        super().__init__(desk)
        self.desk = desk

    def eventFilter(self, obj, event):
        if event.type() == QEvent.WindowStateChange and self.desk.isVisible():
            self.desk.refresh()
        return False


def attach(page):
    """接到框架的任务页上。返回 False 或出错时，调用者保留原来的页面。"""
    if not page.has_tasks():
        return False
    desk = Desk(page)
    desk.list.rebuild(page.onetime_tasks, page.trigger_tasks)
    detail = page.detail
    kept = detail.show_task, detail.refresh, page._apply_filter
    try:
        detail.show_task, detail.refresh, page._apply_filter = desk.show_task, desk.refresh, lambda: None
        desk.show_task(page.selected_task, page.rows[page.selected_task].is_trigger)
    except Exception:
        detail.show_task, detail.refresh, page._apply_filter = kept
        desk.setParent(None)
        desk.deleteLater()
        raise
    page.timer.stop()
    layout = page.layout()
    desk.before = layout.contentsMargins(), layout.spacing(), [layout.stretch(i) for i in range(layout.count())]
    for widget in (page.title_label, page.filter_tabs, page.list_holder, detail):
        widget.hide()
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    for i in range(layout.count()):
        layout.setStretch(i, 0)
    layout.addWidget(desk, 1)
    page.desk = desk
    base.communicate.task_list_updated.connect(desk.rebuild)
    desk.watcher = watcher = Watcher(desk)
    QTimer.singleShot(0, desk, desk.settle)
    return True


def detach(page):
    """已经接好、后面别处又出错时，把原来的任务页放回去。"""
    desk = vars(page).pop('desk', None)
    if desk is None:
        return
    for signal, call in ((theme.changed, desk.repaint_all), (base.communicate.task_list_updated, desk.rebuild)):
        signal.disconnect(call)
    desk.close_sheet(True)
    if desk.note:
        desk.note.deleteLater()
    desk.cancel_build()
    desk.stage.stop()
    desk.timer.stop()
    for owner, name in ((page.detail, 'show_task'), (page.detail, 'refresh'), (page, '_apply_filter')):
        vars(owner).pop(name, None)
    layout, (margins, space, shares) = page.layout(), desk.before
    layout.removeWidget(desk)
    layout.setContentsMargins(margins)
    layout.setSpacing(space)
    for i, share in enumerate(shares):
        layout.setStretch(i, share)
    desk.window().removeEventFilter(desk.watcher)
    desk.unsettle()
    desk.hide()
    desk.setParent(None)
    desk.deleteLater()
    for widget in (page.title_label, page.filter_tabs, page.list_holder, page.detail):
        widget.show()
    page._apply_filter()
    page.timer.start()
    page.select_task(page.selected_task)
