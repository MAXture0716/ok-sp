"""「设置」：左边一列是各页，右边是选中那一页的内容。"""
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QLabel, QScrollArea, QWidget

from ok.ui.qt.kit import theme
from src.look import glass, style
from src.look.board import GAP
from src.look.controls import CENTER, LEFT, Drawn, Ink, blend, font, solid, symbol, tone
from src.look.motion import LEAD, LIGHT, OUT, PAGE, POP, TRAIL, Spring, animations, clock, cut
from src.look.melt import Strips
from src.look.shell import DEEP, GROUP, SHOWN, SIDE, restore, spread, watch

PAD = 28        # 框架各页自己左边留的空


class Mark:
    """竖着一列里选中的亮块。和左边的导航一样用两根弹簧，走在前面的一边快、后面的一边慢。"""

    def __init__(self, update):
        self.top, self.bottom = (Spring(0, LEAD, .05, [update]) for _ in 'ab')

    def aim(self, spot):
        down = spot.top() > self.top.to
        self.top.aim(spot.top(), TRAIL if down else LEAD)
        self.bottom.aim(spot.bottom(), LEAD if down else TRAIL)

    def rect(self, spot):
        """现在在哪。没在动时照着选中的那一行 spot 放，排版变了也对得上。"""
        if self.top not in clock.moving and self.bottom not in clock.moving:
            self.top.x, self.bottom.x = self.top.to, self.bottom.to = spot.top(), spot.bottom()
        elif (self.top.to, self.bottom.to) != (spot.top(), spot.bottom()):
            self.aim(spot)
        long = self.bottom.x - self.top.x
        thin = min(5., abs(long - spot.height()) * .05)
        return QRectF(spot.left() + thin / 2, self.top.x, spot.width() - thin, max(8., long))


class Side(Drawn, QWidget):
    """「设置」左边那一列：大标题下面一行一页，点一下就换。亮块像最左边的导航那样滑过去，颜色比它浅一档。"""
    WIDE, SLIM, HIGH, STEP, TOP, LOW = 168, 118, 48, 54, 80, 58     # 一行多宽、窗口窄时多宽、多高、隔多远、第一行多低、右边让多少
    ORDER = '设置', '通知', '日志', *DEEP, '待核验', '关于'
    ICON = dict(zip(ORDER, ('gear', 'mail', 'log', 'search', 'bang', 'info')))

    def __init__(self, win):
        super().__init__(win)
        self.win, self.names, self.now, self.count = win, [], None, 0
        self.under = self.held = None
        self.seen, self.lit = Spring(0, PAGE, .004, [self.fade]), Mark(self.update)
        self.y = {name: Spring(0, PAGE, .05, [self.update]) for name in self.ORDER}
        self.on = {name: Spring(0, LIGHT, .004, [self.update]) for name in self.ORDER}
        self.hover = {name: Spring(0, LIGHT, .004, [self.update]) for name in self.ORDER}
        self.size_ = {name: Spring(1, POP, .0005, [self.update]) for name in self.ORDER}
        self.ink = Ink(self)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.TabFocus)
        self.hide()
        self.eye = watch(win.stack, self.moved)
        self.link = win.stack.currentChanged.connect(self.follow)
        theme.changed.connect(self.update)

    # ---- 有哪几行、放在哪 ----
    def wide(self):
        return self.WIDE if self.win.stack.width() >= 880 else self.SLIM

    def box(self, name):
        return QRectF(GAP, self.y[name].x, self.wide(), self.HIGH)

    def page(self):
        """现在是哪一页。"""
        at = self.win.stack.currentWidget()
        return next((n for n, key in self.win.dock.pages.items() if self.win._pages.get(key) is at), None)

    def follow(self, *_):
        from src import overview
        now, pages = self.page(), self.win.dock.pages
        here = now in GROUP + DEEP
        self.seen.aim(here) if self.win.isVisible() else self.seen.jump(here)      # 先记下去不去，让位时会用到
        self.win.stack.setContentsMargins(GAP + self.wide() + 24 - PAD if here else 0, self.LOW if here else 0, 0, 0)
        if not here:
            return
        self.count = len(overview._status(None)[0])
        names = [n for n in self.ORDER if n in pages and (n not in DEEP or now in DEEP)
                 and (n != '待核验' or now == n or self.count)]
        still = not self.isVisible() or self.seen.x < .05
        for i, name in enumerate(names):
            top, fresh = self.TOP + i * self.STEP, still or name not in self.names
            self.y[name].jump(top) if fresh else self.y[name].aim(top)
        for name in self.ORDER:
            self.on[name].jump(name in names) if still else self.on[name].aim(name in names)
        self.names, self.now = names, now
        if not still:
            self.lit.aim(QRectF(GAP, self.y[now].to, self.wide(), self.HIGH))
        self.setAccessibleName(f'设置里的几页，现在是{SHOWN.get(now, now)}')
        self.plain(self.win.stack.currentWidget())
        self.moved()
        self.show()
        self.raise_()

    @staticmethod
    def plain(page):
        """左边已经写了是哪一页，页面自己的大标题就不用再写一遍。"""
        page = page.page() if hasattr(page, 'is_built') else page
        align(page)
        title = next((x for x in page.findChildren(QLabel) if x.property('role') == 'display' and x.text()), None)
        if title is None or title.isHidden():
            return
        if page.objectName() in ('LogPage', 'DiagnosisPage'):
            title.hide()
            restore(page, title.show)
        else:
            text = title.text()
            title.setText('')           # 同一行右边还有按钮，留着位置把它顶在右边
            restore(page, lambda: title.setText(text))
        QApplication.sendPostedEvents(None, QEvent.LayoutRequest)       # 马上要给这一页拍照，先排好

    def moved(self, _=None, event=None):
        if event is None or event.type() in (QEvent.Move, QEvent.Resize):
            stack = self.win.stack
            self.setGeometry(QRect(stack.mapTo(self.win, QPoint()), stack.size()).adjusted(0, 0, GAP + self.wide() + 12 - stack.width(), 0))
            left = GAP + self.wide() + 24 - PAD
            if self.seen.to and stack.contentsMargins().left() != left:
                stack.setContentsMargins(left, self.LOW, 0, 0)

    def fade(self):
        self.set_shade(cut(self.seen.x))
        if not self.seen.to and self.seen.x < .02:
            self.hide()

    # ---- 点 ----
    def at(self, pos):
        return next((n for n in self.names if self.box(n).contains(pos)), None)

    def point(self, name):
        if name != self.under:
            for which in (self.under, name):
                if which:
                    self.hover[which].aim(which == name)
            self.under = name
            self.setCursor(Qt.PointingHandCursor if name else Qt.ArrowCursor)

    def pick(self, name):
        self.win.dock.go('设置', self.win.dock.pages[name])

    def mouseMoveEvent(self, event):
        self.point(self.at(event.position()))

    def leaveEvent(self, _):
        self.point(None)

    def mousePressEvent(self, event):
        name = self.at(event.position()) if event.button() == Qt.LeftButton else None
        if name:
            self.held = name
            self.size_[name].aim(.96, OUT)
            self.ink.start(event.position(), self.box(name))

    mouseDoubleClickEvent = mousePressEvent

    def mouseReleaseEvent(self, event):
        name, self.held = self.held, None
        if name:
            self.size_[name].aim(1, POP)
            self.ink.end()
            if self.at(event.position()) == name and name != self.now:
                self.pick(name)

    def keyPressEvent(self, event):
        step = {Qt.Key_Up: -1, Qt.Key_Down: 1}.get(event.key())
        if step and self.now in self.names:
            self.pick(self.names[(self.names.index(self.now) + step) % len(self.names)])
        else:
            super().keyPressEvent(event)

    # ---- 画 ----
    def paintEvent(self, _):
        with self.start() as p:
            p.setFont(font(32, 900, True))
            p.setPen(tone('text'))
            p.drawText(QRectF(GAP, 10, self.width() - GAP, 44), LEFT, '设置')
            if self.now not in self.names:
                return
            mark = self.lit.rect(self.box(self.now))
            r = min(17., mark.height() / 2)
            solid(p, mark, r, tone('pick'))
            if self.ink.drops:
                self.ink.draw(p, glass.shape(self.ink.drops[-1][4], 17), tone('text'))
            if self.hasFocus() and self.by_key:
                p.setPen(QPen(tone('track_on'), 2))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(mark.adjusted(1, 1, -1, -1), r - 1, r - 1)
            for name in self.ORDER:
                if name != self.now and self.hover[name].x > .01:
                    p.setOpacity(self.shade * .5 * cut(self.hover[name].x) * cut(self.on[name].x))
                    solid(p, self.box(name), 17, tone('pick'))
                    p.setOpacity(self.shade)
                if self.on[name].x > .01:
                    self.row(p, name, glass.shape(mark, r))

    def row(self, p, name, lit):
        """一行：图标、名字。亮块盖到的地方是一种颜色，外面是另一种。"""
        box, whole = self.box(name), self.shade * cut(self.on[name].x)
        dim, k, say = QPainterPath(), self.size_[name].x, SHOWN.get(name, name)
        dim.addRect(box)
        soft = blend(tone('text_secondary'), tone('text'), self.hover[name].x)
        pad = 26 if self.wide() == self.WIDE else 22
        for path, color, weight in ((dim.subtracted(lit), soft, 500), (lit, tone('text'), 700)):
            p.save()
            p.setOpacity(whole)
            p.setClipRect(box)
            p.setClipPath(path, Qt.IntersectClip)
            p.translate(box.center())
            p.scale(k, k)
            p.translate(-box.center())
            symbol(p, self.ICON[name], color, 19, box.x() + pad, box.center().y(), self.devicePixelRatioF())
            p.setFont(font(15.5, weight))
            p.setPen(color)
            p.drawText(box.adjusted(pad + 21, 0, -6, 0), LEFT, say)
            p.restore()
        p.setOpacity(whole)
        at = QPointF(box.right() - 20, box.center().y())
        if name == '待核验' and self.count:
            text = str(min(self.count, 99))
            r = QRectF(0, 0, max(20, 10 + 7.5 * len(text)), 20)
            r.moveCenter(at)
            solid(p, r, 10, tone('live_soft'))
            p.setFont(font(12, 600))
            p.setPen(tone('live'))
            p.drawText(r, CENTER, text)
        elif self.win.dock.pages.get(name) in self.win.dock.marked:
            solid(p, QRectF(at.x() - 3.5, at.y() - 3.5, 7, 7), 3.5, tone('live'))
        p.setOpacity(self.shade)

    def leave(self):
        self.win.stack.currentChanged.disconnect(self.link)
        self.win.stack.removeEventFilter(self.eye)
        self.win.stack.setContentsMargins(0, 0, 0, 0)
        self.hide()
        self.deleteLater()


class Reel(QWidget):
    """滑动时盖在内容上的一层：内容一条一条照下来，之后只挪照片，不用每一帧重画整页，缩放 175% 时字和边线也不会跟着抖。
    底下真的内容一起走，点到的就是看到的；半路上自己去滚，就停在那里交给手。"""
    FEEL = .50, .92

    def __init__(self, area):
        super().__init__(area.viewport())
        self.area, self.bar = area, area.verticalScrollBar()
        self.y, self.strips, self.own = Spring(0, self.FEEL, .2, [self.step]), None, False
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.hide()
        self.bar.valueChanged.connect(self.moved)
        theme.changed.connect(self.finish)
        area.viewport().installEventFilter(self)

    def go(self, to):
        """滑到这个位置。已经在滑的，从当时的位置和速度接着走。"""
        view, to = self.parentWidget(), int(cut(to, 0, self.bar.maximum()))
        if not view.isVisible() or not hasattr(self.window(), 'look_paint') or clock.still or not animations():
            return self.put(to)
        if self.isHidden():
            self.y.x, self.y.v, self.strips = float(self.bar.value()), 0., Strips(self.area.widget(), to)
        self.y.aim(to)
        if self.y in clock.moving:
            self.setGeometry(view.rect())
            self.strips.take(self.y.x, self.y.x + self.height())
            self.show()
            self.raise_()

    def put(self, value):
        self.own = True
        self.bar.setValue(round(value))
        self.own = False

    def step(self):
        self.put(self.y.x)
        if self.y in clock.moving:
            self.strips.take(self.y.x, self.y.x + self.height())
            self.update()
        else:
            self.stop()

    def moved(self, _):
        if not self.own:
            self.stop()

    def finish(self):
        if self.y in clock.moving:
            self.put(self.y.to)
            self.stop()

    def stop(self):
        clock.moving.pop(self.y, None)
        self.strips = None
        self.hide()

    def hideEvent(self, _):
        self.finish()

    def eventFilter(self, _, event):
        if event.type() == QEvent.Resize:
            self.finish()
        return False

    def paintEvent(self, _):
        win, d = self.window(), self.devicePixelRatioF()
        with QPainter(self) as p:
            at = self.mapTo(win, QPoint())
            p.translate(-at)
            win.look_paint(p)
            p.translate(at)
            base = self.strips.base
            self.strips.draw(p, round((base - self.y.x) * d) / d - base)  # 离终点总是整像素，字才不糊


# ---- 换框架的这几处 ----

def dress(page):
    """右边从上往下一组一组排，框架自己左边那一列分节不要了。从别处跳进来时仍滑到那一组。"""
    if not page.anchors:
        return
    holder, lay, column = page.anchors[0].parentWidget(), page.layout(), page.column
    before, inside, gap = lay.contentsMargins(), column.contentsMargins(), lay.spacing()
    page.reel = Reel(page.scroll)
    holder.hide()
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(0)
    column.setContentsMargins(PAD, 20, PAD, 40)

    def undo():
        page.reel.finish()
        page.reel.deleteLater()
        del page.reel
        holder.show()
        lay.setContentsMargins(before)
        lay.setSpacing(gap)
        column.setContentsMargins(inside)

    restore(page, undo)


def align(page, most=860):
    """能滚的几页：卡片右边和日常页对齐；窗口再宽，一行也不拉长，免得名字和开关离太远。"""
    area = page.findChild(QScrollArea)
    body = area and area.widget()
    if body is None or body.layout() is None or body.property('aligned') or page.objectName() == 'DiagnosisPage':
        return
    column, before = body.layout(), body.layout().contentsMargins()
    body.setProperty('aligned', True)

    def fit(_=None, event=None):
        if event is None or event.type() == QEvent.Resize:
            m, bar = column.contentsMargins(), area.width() - area.viewport().width()
            right = max(SIDE - bar, body.width() - m.left() - most)
            if m.right() != right:
                column.setContentsMargins(m.left(), m.top(), right, m.bottom())

    eye = watch(body, fit)
    fit()

    def undo():
        body.removeEventFilter(eye)
        body.setProperty('aligned', None)
        column.setContentsMargins(before)

    restore(body, undo)


def scroll_to(original):
    def run(page, widget):
        page.reel.go(widget.y() - 8) if 'reel' in vars(page) else original(page, widget)
    return run


def recolor(original):
    """「浅色」「深色」也像右上角的「外观」那样，从点的地方铺开。"""
    def run(page, key):
        from ok.ui.qt.common.config import cfg
        win, tabs = page.window(), page.theme_tabs
        if key == cfg.theme_mode or not hasattr(win, 'look_paint'):
            return original(page, key)
        change = (lambda: original(page, key)) if key == 'auto' else lambda: style.choose(glass.state['set'], key == 'dark')
        spread(win, change, tabs.mapTo(win, tabs.item(key).geometry().center()))
    return run


def patches():
    from ok.ui.qt.settings.settings_page import SettingsPage
    return [(SettingsPage, 'scroll_to', scroll_to), (SettingsPage, '_set_theme', recolor)], [(SettingsPage, '__init__', dress)]
