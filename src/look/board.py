"""任务卡片和清单共用控件。"""
from math import hypot
from time import monotonic

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import QScrollBar, QWidget

from ok.ui.qt.kit import theme
from ok.ui.qt.tasks import tasks_page as base
from src.daily_flow import daily_order
from src.look import glass
from src.look.controls import CENTER, LEFT, Roll, blend, font, ramp, short as elide, wide
from src.look.desk_meta import BRIEF, daily_items, summary as _summary
from src.look.icons import icon
from src.look.melt import seen
from src.look.motion import DROP, FLOW, LIGHT, OUT, PAGE, POP, SLIDE, Spring, clock, cut, mix
from src.look.shell import scroll_hint

LIST, GAP = 0, 26
TILE, TALL, SPACE_X, SPACE_Y = 242, 64, 12, 10


def summary(task):
    return _summary(task, base._app_tr)


def pill_brush(rect):
    brush = QLinearGradient(0, rect.top(), 0, rect.bottom())
    brush.setColorAt(0, theme.color('pill'))
    brush.setColorAt(1, theme.color('pill_end'))
    return brush


def snapped(value, dpr):
    return round(value * dpr) / dpr


def picture(widget, area=None):
    """把控件连同子控件画成透明底的图，过渡时用。"""
    area = area or widget.rect()
    d = widget.devicePixelRatioF()
    image = QPixmap(max(1, round(area.width() * d)), max(1, round(area.height() * d)))
    image.setDevicePixelRatio(d)
    image.fill(Qt.transparent)
    widget.render(image, -area.topLeft(), widget.rect(), QWidget.DrawChildren)
    return image


class Tile:
    """清单里的一块。所有会动的量都是弹簧，半路改主意也不会跳。"""
    high, least = TALL, 0       # 多高；展开的小窗最窄多宽

    def __init__(self, owner, key, name, symbol, text, keys=(), every=(), task=None, *, group=0, on=None):
        self.owner, self.x, self.y, self.w, self.was = owner, None, None, TILE, None
        self.task = task or owner.task  # 设置在哪个任务上
        heard = [self.moved]
        self.key, self.name, self.symbol = key, name, symbol
        self.text, self.keys, self.every, self.group = text, tuple(keys), tuple(every), group
        self.plain = on is None
        value = 1. if on or on is None else 0.
        self.x, self.y = Spring(0, PAGE, .05, heard), Spring(0, PAGE, .05, heard)
        self.o, self.up, self.turn = Spring(1, PAGE, .002, heard), Spring(0, PAGE, .002, heard), Spring(0, PAGE, .01, heard)
        self.dive, self.on, self.badge = Spring(0, PAGE, .004, heard), Spring(value, (.50, 1.), .002, heard), Spring(value, POP, .004, heard)
        self.flow, self.glow, self.done = Spring(0, FLOW, .002, heard), Spring(0, OUT, .004, heard), Spring(0, POP, .004, heard)
        self.press, self.light = Spring(1, LIGHT, .001, heard), Spring(0, LIGHT, .004, heard)
        self.fail = Spring(0, LIGHT, .004, heard)
        self.say, self.number = Roll(self.moved, shift=9, eps=.004), Roll(self.moved, shift=8, eps=.004)
        self.at, self.hide, self.no, self.spot, self.live = (0., 0.), 0., 0, (0., 0.), False
        self.say.put(self.words(), animate=False)

    def words(self):
        return self.text(self.task, self.keys) if callable(self.text) else self.text

    def moved(self):
        """只让自己（连影子）这一片重画。"""
        if self.y is None:
            return
        more = 64 if self.up.x > .001 or self.up.to else 0      # 拿起来时影子大一圈，放下后要一起擦掉
        now = self.rect().toAlignedRect().adjusted(-44 - more, -40 - more, 44 + more, 48 + more)
        self.owner.update(now.united(self.was) if self.was else now)
        self.was = now

    def rect(self):
        return QRectF(self.x.x, self.y.x - self.owner.offset, self.w, self.high)

    def question(self, sheet):
        """小窗最上面先问的那一句，没有就不放。"""

    def wanted(self):
        """小窗里放哪几样；没说就按开头给的那几样。"""

    def edited(self, key):
        """小窗里改了一样。"""

    def tick(self, on, at=None):
        if at is not None:
            self.at = at
        self.on.aim(1 if on else 0, (.50, 1.) if on else (.30, 1.))
        self.badge.aim(1 if on else 0, POP if on else OUT)

    def paint(self, p, d, count=0., scene=None):
        dive = 4 * self.dive.x * (1 - self.dive.x)
        seen = cut(self.o.x) * (1 - .62 * dive) * (1 - self.hide)
        if seen < .02:
            return
        size = mix(.88, 1, self.o.x) * (1 + .04 * self.up.x) * (1 - .06 * dive) * self.press.x
        p.save()
        p.setOpacity(p.opacity() * seen)
        high = self.high
        p.translate(snapped(self.x.x, d) + self.w / 2, snapped(self.y.x - self.owner.offset, d) + high / 2)
        if abs(size - 1) > 1e-4 or self.turn.x:
            p.rotate(self.turn.x)
            p.scale(size, size)
        rect = QRectF(-self.w / 2, -high / 2, self.w, high)
        if scene and self.up.x > .02:
            scene(p, rect, self)
        near = (self.spot[0] - self.w / 2, self.spot[1] - high / 2, self.light.x) if self.light.x > .01 else None
        glass.plate(p, rect, 'tile', d, lit=0 if self.plain else cut(self.on.x * 2.5), at=self.at, spread=self.on.x,
                    up=cut(self.up.x), go=(self.flow.x, (.34 if not glass.dark() else .40) * self.glow.x), near=near)
        self.face(p, rect, d, count)
        p.restore()

    def face(self, p, rect, d, count=0., turn=0., arrow=1.):
        """图标、名字、一行小结。小窗的抬头也用它画，所以两边一模一样。"""
        whole, on = p.opacity(), 0. if self.plain else cut(self.on.x * 1.25)
        box = QRectF(rect.left() + 12, rect.top() + 12, 40, 40)
        p.setPen(Qt.NoPen)
        p.setBrush(theme.color('tile'))
        p.drawRoundedRect(box, 15, 15)
        if on > 0:
            k = .7 + .3 * on
            inner = QRectF(0, 0, 40 * k, 40 * k)
            inner.moveCenter(box.center())
            p.setOpacity(whole * on)
            p.setBrush(pill_brush(inner))
            p.drawRoundedRect(inner, 15 * k, 15 * k)
        spot = box.topLeft() + QPointF(10, 10)
        for name, strength in (('text_secondary', 1 - on), ('ink', on)):
            if strength > .01:
                p.setOpacity(whole * strength)
                p.drawPixmap(spot, icon(self.symbol, theme.color(name).name(), 20, d))
        p.setOpacity(whole)
        self._mark(p, box, d, count, whole)
        room = 41 if self.keys else 12
        text = QRectF(box.right() + 11, rect.top() + 13, rect.right() - room - box.right() - 11, 19)
        strong, soft = theme.color('text'), theme.color('text_secondary')
        lit = 1. if self.plain else on
        p.setFont(font(14, 600))
        p.setPen(blend(soft, strong, lit))
        p.drawText(text, LEFT | Qt.TextSingleLine, elide(self.name, 14, 600, text.width() + 1))
        color = theme.color('warning') if self.live else blend(soft, strong, lit * .78 if not self.plain else 0)
        self.say.draw(p, QRectF(text.left(), rect.top() + 32, text.width(), 18), LEFT, color, face=font(12), elide=True)
        if self.keys and arrow > .01:
            p.save()
            p.setOpacity(whole * arrow)
            center = QPointF(rect.right() - 24, rect.center().y())
            p.translate(center)
            p.rotate(turn)
            p.drawPixmap(QPointF(-6, -6), icon('next', soft.name(), 12, d))
            p.restore()

    def _mark(self, p, box, d, count, whole):
        k = cut(self.badge.x, 0, 1.3)
        if self.plain or k < .02:
            return
        done, fail = cut(self.done.x), cut(self.fail.x)
        p.save()
        p.translate(box.right() - 5, box.bottom() - 5)
        p.scale(k, k)
        p.setPen(Qt.NoPen)
        p.setBrush(glass.color((0, 0, 0), .20))
        p.drawEllipse(QPointF(0, 1.4), 9.6, 9.6)
        color = blend(theme.color('track_on'), theme.color('danger') if fail > .5 else glass.color((.247, .616, .420)), max(done, fail))
        p.setBrush(color)
        p.drawEllipse(QPointF(0, 0), 9, 9)
        count *= 1 - max(done, fail)
        ink = theme.color('on_go').name() if max(done, fail) < .5 else '#ffffff' if color.lightnessF() < .7 else '#231314'
        if count < .99:
            p.setOpacity(whole * (1 - count))
            p.drawPixmap(QPointF(-5.5, -5.5), icon('bang' if fail > .5 else 'tick', ink, 11, d))
        if count > .01:
            p.setOpacity(whole * count)
            self.number.draw(p, QRectF(-9, -9.5, 18, 18), CENTER, theme.color('on_go'), face=font(11, 700), elide=True)
        p.restore()


class Panel(QWidget):
    """能放很多块的画布：悬停微亮、按下、点箭头，清单和「更多设置」共用。"""

    def __init__(self, desk, task, parent):
        super().__init__(parent)
        self.desk, self.task, self.tiles, self.held, self.down = desk, task, [], None, None
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.focus = None

    offset = 0.

    def hit(self, pos):
        for tile in reversed(self.tiles):
            if tile.o.to and tile.rect().contains(pos):
                return tile

    def arrow(self, tile, pos):
        return bool(tile.keys) and pos.x() > tile.rect().right() - 46

    def hover(self, pos):
        found = self.hit(pos) if pos else None
        for tile in self.tiles:
            if tile is found:
                tile.spot = (pos.x() - tile.x.x, pos.y() - tile.rect().top())
                tile.moved()
            if tile.light.to != float(tile is found):
                tile.light.aim(float(tile is found))
        self.setCursor(Qt.PointingHandCursor if found and getattr(found, 'deep', True) else Qt.ArrowCursor)

    def leaveEvent(self, _):
        self.hover(None)

    def words(self, way=1, still=False):
        for tile in self.tiles:
            if not tile.live:
                tile.say.put(tile.words(), way, not still)


class Sliding(Panel):
    """放不下时能滚的画布。卡片记的是清单里的位置，画和点的时候再减去滚了多少。"""
    LEFT, TOP = 30, 14  # 四周留给影子的地方
    DEEP = 34           # 下面还有时，底边淡出多高
    step = TALL + SPACE_Y       # 一行连同空隙多高

    def __init__(self, desk, task, parent):
        super().__init__(desk, task, parent)
        self.fade, self.scroll = {}, Spring(0, (.24, 1.), .05, [self.scrolled])
        self.pending_sheet, self.waiting, self.sheets = None, None, set()
        self.bar = QScrollBar(Qt.Vertical, self)
        self.bar.setFocusPolicy(Qt.NoFocus)
        self.bar.valueChanged.connect(self.seek)
        self.bar.installEventFilter(self)
        scroll_hint(self, (self.bar,))

    def resizeEvent(self, _):
        self.dismiss_sheets()
        self.place(True)

    def fit(self, bottom, still, move):
        """清单比窗口高多少，就能滚多少。"""
        limit = max(0, round(bottom + self.TOP - self.height()))
        self.bar.setGeometry(self.width() - 9, 0, 9, self.height())
        self.bar.setPageStep(self.height())
        # 清单缩短时，滚动条自己夹紧数值，不能让 valueChanged 打断卡片回位。
        with QSignalBlocker(self.bar):
            self.bar.setRange(0, limit)
        self.bar.setVisible(limit > 0)
        if self.destination() > limit or still and self.offset > limit:
            self.scroll_to(min(self.destination(), limit), still, (.40, 1.))

    def destination(self):
        return self.scroll.to if self.waiting is None else self.waiting

    def scroll_to(self, target, immediate=False, feel=(.24, 1.)):
        # Desk 已经放开的小窗可能还在收起。等最后一张收完，再去最新的目标。
        if self.sheets and (target != self.offset or self.waiting is not None):
            self.waiting = target
            for sheet in tuple(self.sheets):
                sheet.turn(False)
        elif immediate:
            self.scroll.jump(target)
        else:
            self.scroll.aim(target, feel)

    def dismiss_sheets(self):
        self.waiting = self.pending_sheet = None
        for sheet in tuple(self.sheets):
            sheet.close_now()

    def sheet_closed(self, sheet):
        self.sheets.discard(sheet)
        if not self.sheets and self.waiting is not None:
            target, self.waiting = self.waiting, None
            target = min(target, self.bar.maximum())
            self.scroll_to(target, immediate=target == self.offset)

    def scrolled(self):
        self.offset = max(0., self.scroll.x)
        self.bar.setValue(min(round(self.offset), self.bar.maximum()))
        self.slid()
        self.update()

    def slid(self):
        """跟着滚动要改的。"""

    def seek(self, value):
        if self.waiting is not None or value != min(round(self.offset), self.bar.maximum()):
            self.pending_sheet = None
            following = self.bar.isSliderDown() and self.scroll in clock.moving
            if self.sheets or following:
                # 原生滑块先改值再发信号，收窗截图前先还原到清单的实际位置。
                with QSignalBlocker(self.bar):
                    self.bar.setValue(round(self.offset))
            self.scroll_to(value, immediate=not following)

    def eventFilter(self, obj, event):
        if obj is self.bar and event.type() == QEvent.Wheel:
            self.wheelEvent(event)
            return event.isAccepted()
        return super().eventFilter(obj, event)

    def wheelEvent(self, event):
        delta = event.pixelDelta().y() or event.angleDelta().y() * self.step / 120
        if not delta or not self.bar.maximum() or self.down:
            return event.ignore()
        self.desk.stage.stop()
        self.scroll_to(cut(self.destination() - delta, 0, self.bar.maximum()))
        self.desk.close_sheet()
        event.accept()

    def reveal(self, tile):
        y = tile.slot[1]
        target = cut(self.destination(), y + tile.high + self.TOP - self.height(), y - self.TOP)
        target = cut(target, 0, self.bar.maximum())
        self.scroll_to(target)

    def fade_edge(self, p, d, bottom=False):
        """贴着上边或下边的一小条用同位置的底图淡出，渐变主题也不会露出色差。没得滚时也收一下，不然影子到画布的边会断成一道线。"""
        self._fade(p, d, self.TOP, bottom)
        left = self.bar.maximum() - self.offset if bottom else self.offset
        if left >= .5:       # 那边还有，多淡一截
            self._fade(p, d, self.DEEP, bottom, cut(left / self.TOP))

    def _fade(self, p, d, tall, bottom, strength=1.):
        y = self.height() - tall if bottom else 0
        key = (self.size(), self.window().size(), self.mapTo(self.window(), QPoint()), d, glass.look(), glass.dark(),
               None if bottom else self.desk.thrown())
        if self.fade.get((tall, bottom), (None,))[0] != key:
            image = QPixmap(round(self.width() * d), round(tall * d))
            image.setDevicePixelRatio(d)
            image.fill(Qt.transparent)
            with QPainter(image) as q:
                q.translate(0, -y)
                self.desk.sky(q, self)
                if not bottom:
                    self.desk.throw(q, self)
                q.resetTransform()
                q.setCompositionMode(QPainter.CompositionMode_DestinationIn)
                brush = ramp(QLinearGradient(0, 0 if bottom else tall, 0, tall if bottom else 0))
                q.fillRect(0, 0, self.width(), tall, brush)
            self.fade[tall, bottom] = key, image
        p.setOpacity(strength)
        p.drawPixmap(0, y, self.fade[tall, bottom][1])
        p.setOpacity(1)


class Board(Sliding):
    """一键日常。「全部」和「已选」是同一份清单的两种看法，顺序只有一份，在哪边拖都一样。"""
    make = Tile

    def __init__(self, desk, task, parent):
        super().__init__(desk, task, parent)
        self.only, self.back = desk.only, None
        self.count = Spring(float(self.only), PAGE, .002, [self.update])
        self.pending_sheet = None
        self.table = self.items(task)
        self.order = daily_order.arranged(task.config)
        self.heads = []
        for group, (name, items) in enumerate(self.table):
            self.heads.append((name, Spring(0, PAGE, .05, [self.update]), Spring(float(not self.only), PAGE, .002, [self.update])))
            for key, title, *rest in items:
                self.tiles.append(self.make(self, key or title, title, *rest, group=group,
                                       on=None if key is None else bool(task.config.get(key))))
        self.tops, self.running = {}, False
        self.place(True)

    # ---- 排位置 ----
    @staticmethod
    def items(task):
        return daily_items(task)

    def fixed(self, tile):
        """不能拖的。"""
        return tile.plain

    def walk(self):
        """方向键按什么顺序走。"""
        line = [t for t in self.line() if t.o.to]
        return line if self.only else sorted(line, key=lambda t: (t.group, self.rank(t)))

    def rank(self, tile):
        return self.order.index(tile.key) if tile.key in self.order else len(self.order)

    def picked(self, tile):
        return not tile.plain and bool(self.task.config.get(tile.key))

    def line(self):
        return sorted(self.tiles, key=self.rank)

    def columns(self):
        """一行放几块、每块多宽。窗口宽了先加宽，再多放一列。"""
        room = max(self.width() - self.LEFT - 14, 300)
        n = max(1, min(4, int((room + SPACE_X) // (TILE - 26 + SPACE_X))))
        return n, min(300., (room - SPACE_X * (n - 1)) / n) if room < n * TILE + SPACE_X * (n - 1) or n > 3 else TILE

    def place(self, still=False):
        n, wide = self.columns()
        chosen = [t for t in self.line() if self.picked(t)]
        for i, tile in enumerate(chosen):
            if tile.no != i + 1:
                tile.number.put(str(i + 1), 1 if i + 1 > tile.no else -1, not still)
                tile.no = i + 1

        def move(spring, to, feel=PAGE, now=False):
            spring.jump(to) if still or now else spring.aim(to, feel)

        def put(tile, i, top):
            x, y = self.LEFT + i % n * (wide + SPACE_X), top + i // n * (TALL + SPACE_Y)
            now = tile.o.x < .05
            tile.w, tile.slot = wide, (x, y)
            if tile is self.held:
                return
            if self.held and not now and abs(y - tile.y.to) > 4 and abs(x - tile.x.to) > wide and tile.dive.x < .08:
                tile.dive.jump(1)
                tile.dive.aim(0, (.52, 1.))
            move(tile.x, x, SLIDE, now)
            move(tile.y, y, SLIDE, now)

        move(self.count, float(self.only))
        y = self.TOP
        if self.only:
            for i, tile in enumerate(chosen):
                put(tile, i, self.TOP)
            for tile in self.tiles:
                on = self.picked(tile)
                move(tile.o, float(on), PAGE if on else OUT)
            for _, _, seen in self.heads:
                move(seen, 0, OUT)
        else:
            for group, (_, top, seen) in enumerate(self.heads):
                move(top, y)
                move(seen, 1)
                y += 26
                self.tops[group] = y
                own = [t for t in self.line() if t.group == group]
                for i, tile in enumerate(own):
                    put(tile, i, y)
                    move(tile.o, 1)
                y += -(-len(own) // n) * (TALL + SPACE_Y) + 2
        self.fit(max((t.slot[1] + t.high for t in self.tiles if t.o.to), default=0), still, move)
        self.update()

    def slid(self):
        if self.pending_sheet and self.scroll not in clock.moving:
            tile, self.pending_sheet = self.pending_sheet, None
            if self.isVisible() and tile.o.to and not self.running and QRectF(self.rect()).contains(tile.rect()):
                self.desk.open_sheet(self, tile, cut(self.count.x))
        if self.held:
            self.held.y.jump(self.down['off'][1] + self.down['last'].y() + self.offset)
            self.over(self.held)

    def edge(self, hand):
        if self.down is not hand or not self.held or not self.isVisible():
            return
        y = hand['last'].y()
        direction = -1 if y < 32 else 1 if y > self.height() - 32 else 0
        target = cut(self.offset + direction * 6, 0, self.bar.maximum())
        if target != self.offset:
            self.scroll_to(target, True)
            clock.after(1 / 60, lambda: self.edge(hand))
        else:
            hand['edge'] = False

    def show_only(self, only, still=False):
        self.cancel()
        self.focus = None
        self.scroll_to(0, still, (.40, 1.))
        self.only = self.desk.only = only
        self.place(still)
        self.desk.hint()

    def resume(self):
        self.order = daily_order.arranged(self.task.config)
        for tile in self.tiles:
            if not tile.plain:
                tile.on.jump(self.picked(tile))
                tile.badge.jump(self.picked(tile))
        self.place(True)

    # ---- 画 ----
    def paintEvent(self, event):
        d = self.devicePixelRatioF()
        with QPainter(self) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
            p.setClipRect(event.rect())
            for name, top, seen in self.heads:
                if seen.x > .02:
                    p.setOpacity(cut(seen.x))
                    p.setFont(font(13, 500))
                    p.setPen(theme.color('text_secondary'))
                    p.drawText(QRectF(self.LEFT + 4, top.x - self.offset, 300, 20), Qt.AlignLeft | Qt.AlignVCenter, name)
            p.setOpacity(1)
            self.scene(p, d, frost=self.frosted)
            self.desk.soften(p, self)
            if self.focus in self.tiles and self.hasFocus():
                p.setPen(theme.color('link'))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(self.focus.rect().adjusted(1.5, 1.5, -1.5, -1.5), 22, 22)

            self.fade_edge(p, d)
            self.fade_edge(p, d, True)

    def scene(self, p, d, skip=None, frost=None):
        level = lambda t: 2 if t is self.held or t.up.x > .01 else 0 if t.dive.x > .01 else 1
        clip = p.clipBoundingRect() if p.hasClipping() else None
        for tile in sorted(self.tiles, key=level):
            if tile is not skip and (clip is None or clip.intersects(tile.rect().adjusted(-108, -104, 108, 112))):
                tile.paint(p, d, cut(self.count.x), frost)

    def frosted(self, p, rect, tile):
        """拿起来的那块，底下的字被玻璃化开。"""
        d = self.devicePixelRatioF()
        area = tile.rect()

        def under(q):
            self.desk.sky(q, self)
            self.scene(q, 1., skip=tile)

        image, source = glass.frost(under, area, d)
        p.save()
        p.setOpacity(p.opacity() * cut(tile.up.x))
        p.setClipPath(glass.shape(rect, 24), Qt.IntersectClip)
        p.drawImage(rect, image, source)
        p.restore()

    # ---- 勾选 ----
    def keep(self):
        order, values = list(self.order), {t.key: self.picked(t) for t in self.tiles}

        def back():
            self.order = order
            daily_order.save(self.task.config, order)
            for tile in self.tiles:
                if self.picked(tile) != values[tile.key]:
                    self.task.config[tile.key] = values[tile.key]
                    tile.tick(values[tile.key], (0., 0.))
            self.changed()
            self.place()
        return back

    def changed(self):
        self.words()
        self.desk.counted()

    def toggle(self, tile, at=(0., 0.)):
        if self.running:
            tile.x.v += 240
            tile.x.aim(tile.x.to, (.24, .34))
            self.desk.hint('运行中，停止后可以修改')
            return
        back, on = self.keep(), not self.picked(tile)
        self.task.config[tile.key] = on
        tile.tick(on, at)
        self.changed()
        if self.only:
            def gone():
                if self.desk.board is not self or self.isHidden():
                    return
                self.place()
                self.desk.hint(f'已拿掉「{tile.name}」', back)
            clock.after(.17, gone)
        else:
            self.place()

    # ---- 拖动 ----
    def mates(self, tile):
        return [t for t in self.line() if (self.picked(t) if self.only else t.group == tile.group)]

    def shift(self, own, start, to):
        tile = own.pop(start)
        own.insert(to, tile)
        self.order.remove(tile.key)
        if to + 1 < len(own):
            at = self.order.index(own[to + 1].key)
        else:
            at = self.order.index(own[to - 1].key) + 1
        self.order.insert(at, tile.key)
        self.order = daily_order.grouped(self.order)

    def told(self, tile, back):
        daily_order.save(self.task.config, self.order)
        self.desk.hint(f'「{tile.name}」改到第 {tile.no} 个' if self.picked(tile) else '已调整顺序', back)

    def over(self, tile):
        """明显更近才换位置，在边上来回蹭不会抖。"""
        n, wide = self.columns()
        own = self.mates(tile)
        top = self.TOP if self.only else self.tops[tile.group]
        x, y, start = tile.x.x - self.LEFT, tile.y.x - top, own.index(tile)
        cell = (cut(round(y / self.step), 0, -(-len(own) // n) - 1) * n + cut(round(x / (wide + SPACE_X)), 0, n - 1))
        to = min(int(cell), len(own) - 1)
        off = lambda i: hypot(x - i % n * (wide + SPACE_X), y - i // n * self.step)
        if to == start or cell < len(own) and off(to) > off(start) - 14:
            return
        self.shift(own, start, to)
        self.place()

    def mousePressEvent(self, event):
        pos = event.position()
        tile = self.hit(pos)
        self.focus = None
        self.waiting = self.pending_sheet = None
        if self.offset <= self.bar.maximum():
            self.scroll.jump(self.offset)
        if not tile:
            return
        self.desk.stage.stop()
        if event.button() == Qt.RightButton:
            self.open(tile)
            return
        if event.button() != Qt.LeftButton or self.held:
            return
        tile.press.aim(.97, OUT)
        now = monotonic()
        self.down = dict(tile=tile, start=pos, last=pos, at=now, v=[0., 0.], arrow=self.arrow(tile, pos), up=False,
                         origin=self.offset, off=(tile.x.x - pos.x(), tile.rect().top() - pos.y()), order=list(self.order), back=None)

    mouseDoubleClickEvent = mousePressEvent

    def mouseMoveEvent(self, event):
        pos, hand = event.position(), self.down
        if not hand:
            self.hover(pos)
            return
        tile, now = hand['tile'], monotonic()
        if not hand['up']:
            if self.running or self.fixed(tile) or hypot(pos.x() - hand['start'].x(), pos.y() - hand['start'].y()) < 5:
                return
            hand.update(up=True, back=self.keep())
            self.held = tile
            self.desk.close_sheet()
            tile.press.aim(1, LIGHT)
            tile.light.aim(0)
            tile.up.aim(1, (.30, .70))
            self.setCursor(Qt.ClosedHandCursor)
        dt = max(now - hand['at'], .006)
        for i, move in enumerate((pos.x() - hand['last'].x(), pos.y() - hand['last'].y())):
            hand['v'][i] = mix(hand['v'][i], move / dt, .4)
        hand.update(last=pos, at=now)
        tile.x.jump(hand['off'][0] + pos.x())
        tile.y.jump(hand['off'][1] + pos.y() + self.offset)
        tile.turn.aim(cut(hand['v'][0] * .0022, -2.8, 2.8), (.26, .9))

        def rest():
            if self.down is hand and hand['at'] == now:
                tile.turn.aim(0, (.5, .7))
                hand['v'] = [0., 0.]
        clock.after(.07, rest)
        self.over(tile)
        if not hand.get('edge'):
            hand['edge'] = True
            self.edge(hand)

    def mouseReleaseEvent(self, event):
        hand, self.down = self.down, None
        if not hand or event.button() != Qt.LeftButton:
            return
        tile = hand['tile']
        tile.press.aim(1, POP)
        if hand['up']:
            self.drop(hand)
        elif self.hit(event.position()) is tile:
            if (hand['arrow'] or tile.plain) and not self.running:
                self.open(tile)
            else:
                self.toggle(tile, (event.position().x() - tile.x.x - tile.w / 2, event.position().y() - tile.rect().top() - tile.high / 2))
        self.hover(event.position())

    def drop(self, hand, undo=False):
        tile, v = hand['tile'], hand['v'] if monotonic() - hand['at'] < .09 else [0., 0.]
        self.held = None
        if undo:
            hand['back']()
            self.scroll_to(hand['origin'])
        tile.x.v, tile.y.v = cut(v[0], -2200, 2200), cut(v[1], -2200, 2200)
        tile.x.aim(tile.slot[0], DROP)
        tile.y.aim(tile.slot[1], DROP)
        tile.up.aim(0, (.44, .82))
        tile.turn.aim(0, (.55, .55))
        if not undo and self.order != hand['order']:
            self.told(tile, hand['back'])

    def cancel(self):
        """按 Esc 把正在拖的放回原处。"""
        self.pending_sheet = None
        hand, self.down = self.down, None
        if hand and hand['up']:
            self.drop(hand, True)
            return True

    def keyPressEvent(self, event):
        self.pending_sheet = None
        self.desk.stage.stop()
        key, line = event.key(), self.walk()
        n = self.columns()[0]
        step = {Qt.Key_Left: -1, Qt.Key_Right: 1, Qt.Key_Up: -n, Qt.Key_Down: n}.get(key)
        if key == Qt.Key_Escape and self.cancel():
            return
        if step and line:
            if self.focus not in line:
                self.focus = line[0]
            elif event.modifiers() & Qt.AltModifier and not self.running:
                own, back = self.mates(self.focus), self.keep()
                start = own.index(self.focus)
                to = int(cut(start + step, 0, len(own) - 1))
                if to != start:
                    self.shift(own, start, to)
                    self.place()
                    self.told(self.focus, back)
            else:
                self.focus = line[int(cut(line.index(self.focus) + step, 0, len(line) - 1))]
            self.reveal(self.focus)
            self.update()
        elif key in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter) and self.focus in line:
            self.open(self.focus) if self.focus.plain else self.toggle(self.focus)
        elif key == Qt.Key_Menu and self.focus in line:
            self.open(self.focus)
        else:
            super().keyPressEvent(event)

    def open(self, tile):
        if self.running:
            return self.toggle(tile)
        if not tile.keys:
            return self.desk.hint('这一项没有需要改的设置')
        self.reveal(tile)
        if self.scroll in clock.moving or self.waiting is not None:
            self.pending_sheet = tile
        else:
            self.desk.open_sheet(self, tile, cut(self.count.x))

    # ---- 运行 ----
    def follow(self, active):
        """跟着这一轮的进度走：正在做的铺光，做完的打勾，没做成的标出来。"""
        if active != self.running:
            self.running = active
            if active:
                self.was = self.only
                self.desk.close_sheet()
                self.desk.choose(1)
            elif getattr(self, 'was', None) is False:
                self.desk.choose(0)
        steps = daily_order.progress(self.task)
        for tile in self.tiles:
            state, text, seconds = steps.get(tile.key, ('', '', 0))
            for label, brief in BRIEF:  # 卡片上放不下完整的话，全文在「本次进度」
                text = brief if text.startswith(label) else text
            now, over = active and state == 'now', state in ('done', 'fail', 'skip')
            if now and not tile.glow.to:
                tile.flow.jump(0)
                tile.glow.aim(1)
                tile.flow.aim(.9, (30., 1.))
            elif not now and tile.glow.to:
                tile.flow.aim(1, (.26, 1.))
                tile.glow.aim(0, (.5, 1.))
            tile.done.aim(float(state == 'done'), POP)
            tile.fail.aim(float(state == 'fail'), LIGHT)
            tile.live = now
            took = f' · {int(seconds // 60)}:{int(seconds % 60):02d}' if seconds and over else ''
            tile.say.put(text + took if (now or over) and text else tile.words())
        self.update()


class More(QWidget):
    """小窗最下面那一条「全部设置 ›」。"""
    clicked = Signal()

    def __init__(self, parent, text='全部设置', mark='next', px=13):
        super().__init__(parent)
        self.text, self.mark, self.px = text, mark, px
        self.over, self.held = Spring(0, LIGHT, .004, [self.update]), Spring(1, LIGHT, .001, [self.update])
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self.setAccessibleName(text)

    def enterEvent(self, _):
        self.over.aim(1)

    def leaveEvent(self, _):
        self.over.aim(0)

    def mousePressEvent(self, _):
        self.held.aim(.97, OUT)

    def mouseReleaseEvent(self, event):
        self.held.aim(1, POP)
        if self.rect().contains(event.position().toPoint()):
            self.clicked.emit()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.clicked.emit()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
            p.translate(QRectF(self.rect()).center())
            p.scale(self.held.x, self.held.x)
            p.translate(-QRectF(self.rect()).center())
            p.setPen(Qt.NoPen)
            p.setBrush(theme.color('tile'))
            p.setOpacity(.78 + .22 * self.over.x)
            r = min(20, self.height() / 2) if self.px > 13 else 17
            p.drawRoundedRect(self.rect(), r, r)
            p.setOpacity(1)
            p.setFont(font(self.px))
            p.setPen(theme.color('text'))
            w = wide(self.text, self.px)
            x = (self.width() - w - (18 if self.mark else 0)) / 2
            p.drawText(QRectF(x, 0, w + 4, self.height()), Qt.AlignLeft | Qt.AlignVCenter, self.text)
            if self.mark:
                p.drawPixmap(QPointF(x + w + 7 + 2 * self.over.x, self.height() / 2 - 5.5),
                             icon(self.mark, theme.color('text_secondary').name(), 11, self.devicePixelRatioF()))
