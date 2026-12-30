"""「路线」「辅助」两页。一件事占一行，常用的选项直接摆在外面。"""
from datetime import datetime
import re
from time import monotonic
from types import SimpleNamespace

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QWidget, QLineEdit

from ok.ui.qt.kit import Dialog

from ok.ui.qt.tasks import tasks_page as base
from src import axis_local, task_registry as registry
from src.daily_flow import axis
from src.look.controls import LEFT, Chips, Menu, Pill, Segments, Toggle, blend, font, gradient, short, solid, symbol, tone, wide
from src.look.board import Board, More, Sliding, Tile, summary
from src.look.desk_meta import common, spec, symbol_of
from src.look.desk_meta import short as brief
from src.look.motion import OUT, POP, SLIDE, Spring, cut
from src.look.today import Today
from src.task_registry import LIVE

SINGLE, ASSIST = '路线', '辅助'
SAY = {SINGLE: '选好去哪里，点「开始」它就替你跑。点卡片改更多设置', ASSIST: '滑开就在帮忙，关掉就不管。点卡片改更多设置'}
# 摆在外面的字要短。没写在这里的开关不摆出来，仍在它自己的设置页里
TICKS = {'左键长按普攻': '普攻', '右键格挡': '格挡', 'Shift 闪避': '闪避'}
CHOICES = {'只提醒，我自己打': '只提醒我', '程序打': '替我打'}
FOLLOW = {'AxisTask': '打轴'}      # 有自己一整页的那几样


def name_of(task):
    return base.display_name(task).replace('（实验）', '').replace('（常驻）', '')


def paint_head(p, box, r, tile, px, room, d):
    """图标、名字、一句话，两页同一种画法。"""
    whole, on, middle = p.opacity(), cut(tile.on.x * 1.25), box.center().y()
    solid(p, box, r, tone('tile'))
    if on > 0:
        k = .7 + .3 * on
        inner = QRectF(0, 0, box.width() * k, box.height() * k)
        inner.moveCenter(box.center())
        p.setOpacity(whole * on)
        solid(p, inner, r * k, gradient(inner))
    for name, strength in (('text_secondary', 1 - on), ('ink', on)):
        if strength > .01:
            p.setOpacity(whole * strength)
            symbol(p, tile.symbol, tone(name), round(box.width() * .48), box.center().x(), middle, d)
    p.setOpacity(whole)
    big = px > 16
    x, small = box.right() + (18 if big else 14), 13.5 if big else 13
    p.setFont(font(px, 600))
    p.setPen(tone('text'))
    p.drawText(QRectF(x, middle - (26 if big else 23), room, 24 if big else 22), LEFT, short(tile.name, px, 600, room))
    tile.say.draw(p, QRectF(x, middle + (3 if big else 2), room, 20), LEFT, tone('warning' if tile.live else 'text_secondary'),
                  face=font(small), elide=True)


def other_tasks(desk, tiles):
    """按实际清单去重。历练和重案用日常的开关键，接着跑的卡片带自己的任务。"""
    page, daily = desk.page, desk.daily_task
    covered = {tile.task for tile in tiles}
    keys = set()
    if daily is not None:
        covered.add(daily)
        for _, rows in Today.items(daily):
            for row in rows:
                if len(row) == 7:
                    covered.add(row[-1])
                else:
                    keys.add(row[0])
    elif page.onetime_tasks:
        covered.add(page.onetime_tasks[0])  # 竖栏「任务」
    hosts = {type(t).__name__ for t in page.trigger_tasks}
    for task in page.onetime_tasks:
        if task in covered:
            continue
        item = registry.definition(task)
        if item:
            if item.kind in (registry.PAGE, registry.LAUNCH, registry.BACKGROUND) or item.advanced_for in hosts:
                continue
            if item.kind == registry.MANUAL and task.name in keys:
                continue
        yield task


class Shelf(Board):
    """沿用日常的方向键、打开和滚动，不建日常清单，也不能拖动排序。"""
    running = False

    def __init__(self, desk, name, parent):
        Sliding.__init__(self, desk, None, parent)
        self.name, self.only, self.heads, self.tops = name, False, [], []
        self.populate(desk)
        self.place(True)
        self.refresh()

    def populate(self, desk):
        for title, items in registry.grouped(desk.page.onetime_tasks, desk.page.trigger_tasks):
            if title == LIVE and items:
                self.heads.append(title)
                self.tiles += [self.make(task, len(self.heads) - 1) for task, _ in items]
        if len(self.heads) == 1:
            self.heads[0] = ''

    def walk(self):
        return self.tiles

    def columns(self):
        return 1, self.width()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        if self.tiles and event.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason):
            self.focus = self.focus or self.tiles[0]
            self.reveal(self.focus)
            self.update()

    def keyPressEvent(self, event):
        if event.modifiers() & Qt.AltModifier or event.key() == Qt.Key_Escape:
            return Sliding.keyPressEvent(self, event)
        super().keyPressEvent(event)

    def open(self, tile):
        if getattr(tile, 'deep', True):
            tile.click(tile.rect().center())
        else:
            tile.switch.click()     # 没有单独一页的，用键盘选中后就是拨开关

    toggle = open

    def head(self, group):
        """这一组的名字占多高。"""
        return 30 if self.heads[group] else 0

    def put(self, tile, x, y, still):
        tile.slot = x, y
        for spring, to in zip((tile.x, tile.y), tile.slot):
            spring.jump(to) if still else spring.aim(to, SLIDE)

    def end(self, bottom, still):
        self.fit(bottom, still, lambda spring, to, feel: spring.jump(to) if still else spring.aim(to, feel))
        self.update()

    def paintEvent(self, event):
        d = self.devicePixelRatioF()
        with QPainter(self) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
            p.setClipRect(event.rect())
            p.setFont(font(14, 500))
            p.setPen(tone('text_secondary'))
            for title, top in zip(self.heads, self.tops):
                if title:
                    p.drawText(QRectF(self.LEFT + 4, top - self.offset, 300, 22), LEFT, title)
            for tile in self.tiles:
                tile.paint(p, d)
            self.desk.soften(p, self)
            if self.focus and self.hasFocus():
                p.setPen(tone('link'))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(self.focus.rect().adjusted(1.5, 1.5, -1.5, -1.5), 22, 22)
            self.fade_edge(p, d)
            self.fade_edge(p, d, True)

    def mousePressEvent(self, event):
        self.focus = None
        self.update()
        self.down = tile = self.hit(event.position()) if event.button() == Qt.LeftButton else None
        if tile:
            tile.press.aim(tile.sink, OUT)

    mouseDoubleClickEvent = mousePressEvent

    def mouseMoveEvent(self, event):
        self.hover(event.position())

    def mouseReleaseEvent(self, event):
        tile, self.down = self.down, None
        if tile:
            tile.press.aim(1, POP)
            if self.hit(event.position()) is tile:
                tile.click(event.position())


class Single(Tile):
    """点右边的键就做，正在做的亮起来。"""
    sink = .97

    def __init__(self, owner, task, group):
        self.now = Spring(0, POP, .002)
        super().__init__(owner, name_of(task), name_of(task), symbol_of(task), summary(task).split(' · ')[0],
                         task=task, group=group, on=False)
        self.now.heard.append(self.moved)

    def click(self, at):
        desk = self.owner.desk
        desk.play(self.task) if at.x() > self.rect().right() - 60 else desk.page.select_task(self.task)

    def show_now(self):
        on = bool(base.task_active(self.task))
        if self.now.to != float(on):
            self.now.aim(float(on), POP)
            self.on.aim(float(on), (.50, 1.) if on else (.30, 1.))
            self.live = on
            self.say.put('正在做，按 F10 停止' if on else self.words())

    def face(self, p, rect, d, count=0., turn=0., arrow=1.):
        middle = rect.center().y()
        box = QRectF(rect.left() + 16, middle - 23, 46, 46)
        paint_head(p, box, 16, self, 15.5, rect.right() - 74 - box.right(), d)
        spot, k = QRectF(rect.right() - 52, middle - 18, 36, 36), max(cut(self.light.x), cut(self.now.x))
        solid(p, spot, 18, blend(tone('tile'), tone('go_end'), k))
        symbol(p, 'stop' if self.now.to else 'play', blend(tone('text_secondary'), tone('on_go'), k), 14, spot.center().x(), middle, d)


def few(task, key):
    """两三格就放得下的选项，做成滑块；放不下的是空的。"""
    words = [CHOICES.get(o, str(o)) for o in spec(task, key).get('options') or ()]
    return words if len(words) in (2, 3) and max(map(len, words)) <= 5 else []


def deep(task):
    """还有这一行里放不下的设置，才另有一页。"""
    return bool(getattr(task, 'advanced_keys', ())) or any(
        brief(key) not in TICKS and not few(task, key) for key in common(task))


class Helper(Tile):
    """一样辅助占一行：名字、常用的选项、开关。窗口窄了，选项换到下面。"""
    sink = .994

    def __init__(self, owner, task, group):
        super().__init__(owner, name_of(task), name_of(task), symbol_of(task), summary(task), task=task, group=group, on=bool(task.enabled))
        self.options, self.reads, self.link = [], [], None
        desk = owner.desk
        ticks = {key: TICKS[brief(key)] for key in common(task) if brief(key) in TICKS}
        if ticks:
            chips = Chips(ticks.values(), self.ticked(ticks), owner, 40, True)
            chips.setFixedSize(chips.sizeHint())
            chips.changed.connect(lambda chosen: [self.write(key, text in chosen) for key, text in ticks.items()])
            self.add(chips, '要它做的', lambda: chips.set_chosen(self.ticked(ticks)))
        for key in common(task):
            if words := few(task, key):
                options = list(spec(task, key)['options'])
                bar = Segments(words, self.at_(key, options), 40, 92 * len(words) + 8, owner)
                bar.picked.connect(lambda i, key=key, options=options: self.write(key, options[i]))
                self.add(bar, brief(key), lambda bar=bar, key=key, options=options:
                         bar.current == self.at_(key, options) or bar.set_current(self.at_(key, options)))
        page = FOLLOW.get(type(task).__name__)
        if page in desk.window().dock.pages:
            self.link = More(owner, '', 'next', 14)
            self.link.clicked.connect(lambda: desk.open_page(page))
            self.add(self.link, '用哪套轴', lambda: None)
            self.show_axis()
        self.switch = Toggle(bool(task.enabled), owner, 1.25)
        self.switch.setAccessibleName(self.name)
        self.deep = deep(task)
        if not self.deep:
            self.sink = 1.
            self.switch.setToolTip(getattr(task, 'instructions', None) or '')
        self.switch.toggled.connect(lambda on: (desk.switch(task, on), owner.refresh()))

    def add(self, control, name, read):
        control.setAccessibleName(name)
        self.options.append(control)
        self.reads.append(read)

    def ticked(self, ticks):
        return [text for key, text in ticks.items() if self.task.config.get(key)]

    def at_(self, key, options):
        value = self.task.config.get(key)
        return options.index(value) if value in options else -1

    def write(self, key, value):
        if self.task.config.get(key) != value:
            self.task.config[key] = value

    def show_axis(self):
        try:
            name = axis_local.selected(axis.Store())
        except (OSError, ValueError):
            name = ''
        self.link.text = short(name or '选一套轴', 14, 400, 150)
        self.link.setFixedSize(round(wide(self.link.text, 14)) + 48, 40)
        self.link.update()

    def needs(self):
        return sum(o.width() for o in self.options) + 10 * max(0, len(self.options) - 1)

    def click(self, _):
        if self.deep:
            self.owner.desk.page.select_task(self.task)

    def middle(self, rect):
        return rect.top() + 42 if self.owner.low and self.options else rect.center().y()

    def lay(self):
        """把真的控件放到这一行里，跟着滚。"""
        rect, low = self.rect(), self.owner.low
        middle = self.middle(rect)
        x, y = (rect.left() + 94, rect.top() + self.owner.option_top) if low else (rect.left() + self.owner.left, middle - 20)
        for control in self.options:
            control.move(round(x), round(y))
            x += control.width() + 10
        self.switch.move(round(rect.right() - 26 - self.switch.width()), round(middle - self.switch.height() / 2))

    def face(self, p, rect, d, count=0., turn=0., arrow=1.):
        middle = self.middle(rect)
        box = QRectF(rect.left() + 22, middle - 27, 54, 54)
        end = rect.right() - 100 if self.owner.low or not self.options else rect.left() + self.owner.left - 14
        paint_head(p, box, 19, self, 17.5, end - box.right() - 18, d)


class Veil(QWidget):
    """滚到边上的控件也要淡出，所以上下各有一层盖在控件上面。"""

    def __init__(self, owner, bottom=False):
        super().__init__(owner)
        self.bottom = bottom
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def cover(self):
        owner = self.parentWidget()
        self.setGeometry(0, owner.height() - owner.DEEP if self.bottom else 0, owner.width(), owner.DEEP)
        self.raise_()
        self.update()

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.translate(0, -self.y())
            self.parentWidget().fade_edge(p, self.devicePixelRatioF(), self.bottom)


class Helpers(Shelf):
    low, left, veils, option_top = False, 0, (), 80

    def __init__(self, desk, name, parent):
        super().__init__(desk, name, parent)
        self.heads, self.veils = [], (Veil(self), Veil(self, True))
        self.slid()

    def make(self, task, group):
        return Helper(self, task, group)

    def showEvent(self, event):
        super().showEvent(event)
        for tile in self.tiles:
            if getattr(tile, "link", None):       # 从打轴页回来，用的那套可能换了
                tile.show_axis()
        self.place(True)

    def place(self, still=False):
        if not self.tiles:
            return
        room = min(max(self.width() - self.LEFT - 14, 420), 1240)
        words = 94 + max(max(wide(t.name, 17.5, 600), wide(t.words(), 13.5)) for t in self.tiles) + 26
        most = room - 110 - max(t.needs() for t in self.tiles)       # 选项最晚从哪开始还放得下
        self.low, self.left = most < words, max(words, min(.46 * room, most))
        n = len(self.tiles)
        tall = 84 if self.low else round(cut((self.height() - 2 * self.TOP + 12) / n - 12, 84, 110))
        self.step, y = tall + 12, float(self.TOP)
        for tile in self.tiles:
            tile.w, tile.high = room, tall + (48 if self.low and tile.options else 0)
            self.put(tile, self.LEFT, y, still)
            y += tile.high + 12
        self.end(y - 12, still)
        self.slid()

    def slid(self):
        for tile in self.tiles:
            tile.lay()
        for veil in self.veils:
            veil.cover()

    def refresh(self):
        for tile in self.tiles:
            on = bool(tile.task.enabled)
            tile.switch.show_as(on)
            if tile.on.to != float(on):
                tile.on.aim(float(on), (.50, 1.) if on else (.30, 1.))
            for read in tile.reads:
                read()


class RoadBar(Segments):
    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space, Qt.Key_Menu):
            self.row.manage()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self._hit(event.position().x()) == self.current:
            self.row.manage()
        else:
            super().mousePressEvent(event)


class Road(Helper):
    link = None
    flat = True     # 小窗里不再放「全部设置」，少用的几项在右上角「…」里

    def __init__(self, owner, task, name, icon, kind):
        Tile.__init__(self, owner, kind, name, icon, '', task=task, on=False)
        self.options = []
        self.bar = RoadBar([], 0, 40, None, owner)
        self.bar.row = self
        self.anchor = QWidget(self.bar)
        self.anchor.hide()
        self.anchor.row = self
        self.bar.setAccessibleName(name)
        self.bar.picked.connect(self.pick)
        self.switch = Pill('go' if kind == 'hunt' else 'back', '开始录' if kind == 'record' else '开始',
                           'pen' if kind == 'record' else 'play', owner, least=132)
        self.switch.row = self
        self.switch.clicked.connect(self.act)
        self.rows, self.choices, self.selected = [], {}, ''
        self.least = 440
        self.areas = {}
        self.error = ''
        if kind == 'hunt':
            from src.daily_flow.modules.combat import ATTACK, OPTIONAL
            self.keys = ('打几处就停', ATTACK, *OPTIONAL.values())
        elif kind == 'gather':
            self.keys = ('轮数',)

    def wanted(self):
        return self.keys

    def question(self, sheet):
        if self.key == 'gather':
            action = More(sheet.rows, '按材料找路', 'pin', 14)
            action.setFixedHeight(44)
            action.clicked.connect(self.materials)
            return action

    def materials(self):
        from src.tasks.GatherTask import MATERIAL, MODE, AUTO
        self.owner.desk.close_sheet(True)
        names = self.task.config_type[MATERIAL]['options'][1:]
        if not names:
            return self.task.setup_map()

        def run(name):
            if self.owner.active():
                return
            self.task.config[MODE] = AUTO
            self.task.config[MATERIAL] = name
            base.start_task(self.task, self.owner.desk)
            self.owner.refresh()
        self.owner.menu(self.switch, [(f'开始采集{name}', lambda n=name: run(n)) for name in names])

    def click(self, _):
        if self.task and not self.owner.active():
            self.owner.desk.open_sheet(self.owner, self, 0)
            sheet = self.owner.desk.sheet
            if sheet:
                for field in sheet.fields:
                    if field.key == '轮数':
                        field.name = '跑几圈'

    def reload(self):
        self.error = ''
        try:
            self.load()
        except (ValueError, RuntimeError, OSError) as exc:
            self.rows, self.choices = [], {}
            self.error = str(exc)
            self.say.put(self.error)

    def load(self):
        if self.key == 'record':
            self.choices = {k: '打怪的路' if k == 'hunt' else '采集的路' for k in self.owner.runs}
            self.preferences = next(iter(self.owner.runs.values())).task
            choice = self.preferences.route_option('录制类型')
            self.selected = choice if choice in self.choices else next(iter(self.choices))
            self.text = '你走一遍，以后它自己走'
        else:
            hunt = self.key == 'hunt'
            self.rows = self.task.route_rows() if hunt else self.task.route_rows(self.owner.shop)
            areas = {}
            self.choices = {}
            for r in self.rows:
                if hunt and r.source == '自带的':
                    areas.setdefault(r.area, []).append(r.key)
                else:
                    label = r.name
                    number = 1
                    while label in self.choices.values():
                        number += 1
                        label = f'{r.name} {number}'
                    self.choices[r.key] = label
            self.areas = areas
            for area in sorted(areas, key=lambda a: -len(areas[a])):
                self.choices[area] = self.task.route_option('区名'+area, area)
            self.selected = self.task.route_option('选中')
            if self.selected not in self.choices:
                self.selected = ''
            first = self.task.route_option('最近')
            if first in self.choices:
                self.choices = {first: self.choices[first], **self.choices}
            count = sum(map(len, areas.values()))
            self.text = ('照培养目标去打' + (f'，自带 {count} 处狼人' if count else '') if hunt else
                         '沿路走过去，材料自己捡起来' if self.rows else '还没有路，先在下面录一条')
            if self.rows:
                result = self.task.route_option('上次')
                if result:
                    self.text = result.replace(datetime.now().strftime('%Y-%m-%d'), '今天')
        self.say.put(self.text, animate=False)

    def fit_bar(self, room):
        labels = self.choices
        if self.key != 'record' and labels:
            labels = {'': '全部', **labels}
        self.options = [self.bar] if labels else []
        self.bar.setVisible(bool(labels))
        if not labels:
            return
        keys = list(labels)
        cell = min(max(wide(v, 14, 600) for v in labels.values()) + 26, (room - 8) / 3, 150)
        n = max(3, int((room - 8) / cell))
        if len(keys) > n:
            keys = keys[:n - 1]
            if self.selected not in keys:
                keys[-1] = self.selected
            keys.append(None)
            labels[None] = '更多'
        words = [short(labels[k], 14, 600, cell - 14) for k in keys]
        width = round(cell * len(keys) + 8)
        self.visible = keys
        if self.bar.fixed != width or self.bar.options != words:
            self.bar.fixed = width
            self.bar.options = []
            self.bar.set_options(words)
            self.bar.w.jump(width)
        if self.bar.current != keys.index(self.selected):
            self.bar.set_current(keys.index(self.selected), False)

    def pick(self, i):
        key = self.visible[i]
        if key is None:
            self.bar.set_current(self.visible.index(self.selected))
            self.owner.menu(self.bar, [(v, lambda k=k: self.manage() if k == self.selected else self.choose(k))
                                       for k, v in self.choices.items()])
        else:
            self.owner.attempt(self, lambda: self.choose(key))

    def choose(self, key, recent=False):
        if self.owner.active():
            return
        if self.key == 'record':
            self.preferences.set_route_option('录制类型', key)
        else:
            self.task.set_route_option('选中', key)
            if recent:
                self.task.set_route_option('最近', key)
                self.task.pending_route_choice = None
                self.reload()
        self.selected = key
        self.owner.place(True)

    def manage(self):
        key = self.selected
        if not key or not self.task:
            return
        if key not in self.areas and not any(r.key == key and r.source == '自己录的' for r in self.rows):
            return
        left, right = self.bar.edges[self.bar.current:self.bar.current+2]
        self.anchor.setGeometry(round(left), 0, round(right-left), self.bar.height())
        self.owner.menu(self.anchor, [('改名', lambda: self.change(key, False)),
                                      ('删除', lambda: self.change(key, True))])

    def change(self, key, delete):
        built_in = key in self.areas
        if delete and built_in:
            self.task.hide_area(key)
            self.choose('')
            return self.owner.reload()
        title = '删除「' + self.choices[key] + '」' if delete else '路线改名'
        dialog = Dialog(self.owner, title, '删了要重新录' if delete else '',
                        ok_text='删除' if delete else '保存', cancel_text='取消', width=360)
        if not delete:
            field = QLineEdit(self.choices[key])
            field.setAccessibleName('路线名字')
            dialog.body.addWidget(field)

        def apply():
            if delete:
                self.task.delete_route(key)
                self.choose('')
            else:
                name = field.text().strip()
                if not name:
                    raise ValueError('路线名不能为空')
                if not name.isprintable() or any(c in name for c in '<>'):
                    raise ValueError('请填写单行路线名称')
                if any(k != key and n == name for k, n in self.choices.items()) or name in ('全部', '更多'):
                    raise ValueError('已经有同名路线了')
                if built_in:
                    self.task.set_route_option('区名'+key, name)
                else:
                    self.task.rename_route(key, name)
            self.owner.reload()
        dialog.accepted.connect(lambda: self.owner.attempt(self, apply))
        dialog.accepted.connect(dialog.deleteLater)
        dialog.rejected.connect(dialog.deleteLater)
        dialog.open()
        if not delete:
            field.selectAll()
            field.setFocus()

    def act(self):
        self.owner.attempt(self, self.start)

    def start(self):
        owner, desk = self.owner, self.owner.desk
        active = owner.active()
        if active:
            if active is self:
                base.stop_task(owner.recording() or self.task)
        elif self.key == 'record':
            task = owner.runs[self.selected].task
            if self.selected == 'hunt':
                owner.record(task)
            else:
                owner.menu(self.switch, [(name, lambda k=k: owner.record(task, k))
                                         for k, name in task.record_starts().items()])
        elif self.selected:
            self.task.run_only(self.areas.get(self.selected, self.selected), desk)
        elif self.key == 'gather':
            self.task.run_checked(owner.shop, desk)
        else:
            from src.daily_flow.modules.herd import RECORD
            if self.task.config.get(RECORD):
                self.task.config[RECORD] = False
            base.start_task(self.task, desk)
        owner.refresh()


class Singles(Helpers):
    option_top = 72

    def populate(self, desk):
        tasks = {type(t).__name__: t for t in desk.page.onetime_tasks}
        self.shop = tasks.get('WorkshopRouteTask')
        self.runs = {}
        for key, cls, name, icon in [('gather', 'GatherTask', '采集材料', 'pin'),
                                     ('hunt', 'HerdTask', '刷怪物材料', None)]:
            if cls in tasks:
                task = tasks[cls]
                self.runs[key] = Road(self, task, name, icon or symbol_of(task), key)
        self.tiles = list(reversed(self.runs.values()))
        self.rec = None
        if self.tiles:
            self.rec = Road(self, None, '录一条新路', 'pen', 'record')
            self.tiles.append(self.rec)
        self.roads = self.tiles.copy()
        self.count = Spring(0, POP, .002)  # 小窗的背景会调用 Board.scene
        self.previous = None
        for tile in self.roads:
            tile.reload()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.setInterval(500)
        self.others = [Single(self, t, 1) for t in other_tasks(desk, self.tiles) if t is not self.shop]
        self.tiles.extend(self.others)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def place(self, still=False):
        room = min(max(self.width() - self.LEFT - 14, 420), 1240)
        self.low = room < 850
        for tile in self.roads:
            tile.fit_bar(room - (120 if self.low else 550))
        self.left = min(.46 * room, room - 176 - max((t.needs() for t in self.roads), default=0))
        y = float(self.TOP)
        for tile in self.tiles:
            tile.w = room
            tile.high = (120 if self.low and tile.options else 110) if tile in self.roads else 82
            self.put(tile, self.LEFT, y, still)
            y += tile.high + 12
        self.step = 132 if self.low else 122
        self.end(y - 12, still)
        self.slid()

    def slid(self):
        for tile in self.roads:
            tile.lay()
        for veil in self.veils:
            veil.cover()

    def reload(self):
        for tile in self.runs.values():
            tile.reload()
        self.place(True)
        self.refresh()

    def attempt(self, tile, fn):
        try:
            fn()
        except (ValueError, RuntimeError, OSError) as exc:
            tile.say.put(str(exc))
            tile.switch.setToolTip(str(exc))
            self.place(True)

    def menu(self, anchor, rows):
        if not rows:
            return
        desk = self.desk
        desk.menu = Menu(anchor, [label for label, _ in rows], -1,
                         lambda i: self.attempt(getattr(anchor, 'row', self.rec), rows[i][1]))
        desk.menu.popup()

    def more(self):
        rows = []
        if self.shop:
            rows.append(('工坊路线', self.library))
        rows.append(('使用说明', self.help))
        if 'hunt' in self.runs:
            rows.append(('更多刷怪设置', lambda: self.desk.page.select_task(self.runs['hunt'].task)))
        if 'gather' in self.runs:
            rows.append(('更多采集设置', lambda: self.desk.page.select_task(self.runs['gather'].task)))
        if self.shop:
            rows.append(('跑图顺序', lambda: self.desk.page.select_task(self.shop)))
        if 'hunt' in self.runs:
            rows.append(('找回自带的路', self.restore))
        self.menu(self.desk.dots, rows)

    def library(self):
        from src.workshop_route_dialog import route_dialog
        dialog = route_dialog(self.window(), task=self.shop)
        dialog.exec()
        if self.desk.shelf is self:
            self.reload()

    def help(self):
        from src.look.popups import Help
        desk = self.desk
        if desk.note is None:
            desk.note = Help(desk)
        desk.note.tell(SimpleNamespace(name='路线', instructions=(
            '刷怪前先开简化模式，在历练里设好培养目标。「全部」按目标依次去打。\n'
            '采集选「全部」会按勾选顺序跑。点采集卡片可按材料找路。\n'
            '录路时等落地提示再走，走完点「结束」或按 F10。打怪的路走到怪跟前，开打也会保存。\n'
            '再点一次选中的路可以改名或删除。自带的路可以从「…」找回。')))
        desk.note.toggle(desk.dots, above=False)

    def restore(self):
        self.runs['hunt'].task.hide_area()
        self.reload()

    def select_download(self, key):
        tile = self.runs.get('gather')
        if tile:
            tile.reload()
            for r in tile.rows:
                if key in r.aliases:
                    tile.choose(r.key, True)
                    self.refresh()
                    return True
        return False

    def record(self, task, *start):
        task.route_session = (monotonic(), {r.key for r in task.route_rows()})
        task.route_error = ''
        try:
            task.record_one(*start, self.desk)
        except Exception:
            task.route_session = None
            raise
        self.refresh()

    def recording(self):
        return next((t.task for t in self.runs.values() if getattr(t.task, 'route_session', None)), None)

    def active(self):
        if self.recording():
            return self.rec
        return next((t for t in self.runs.values() if base.task_active(t.task) or t.task.running), None)

    def saved(self, tile, before):
        task = tile.task
        tile.reload()
        added = [r for r in tile.rows if r.key not in before]
        if task._saved and len(added) == 1:
            row = added[0]
            # 别的路线可能已经启动。只在空闲时选中，切走再回来也保留这次选择。
            task.pending_route_choice = row.key
            self.rec.text = '录好了：' + tile.choices[row.key]
        else:
            self.rec.text = (tile.error or task.route_error or task.info.get('结果')
                             or '没录成，请等落地提示后走一段再结束')
        self.rec.say.put(self.rec.text)
        self.rec.switch.setToolTip(self.rec.text)
        self.place(True)

    def refresh(self):
        task = self.recording()
        if task:
            began, before = task.route_session
            tile = next(t for t in self.runs.values() if t.task is task)
            if not (base.task_active(task) or task.running or task._request):
                task.route_session = None
                self.attempt(self.rec, lambda: self.saved(tile, before))
                task = None
            else:
                self.rec.selected = tile.key
                self.rec.bar.set_current(list(self.rec.choices).index(tile.key), False)
                elapsed = int(monotonic() - began)
                self.rec.switch.set(f'结束  {elapsed//60}:{elapsed%60:02}', 'stop', 'stop')
                progress = task.info.get('刷怪进度' if tile.key == 'hunt' else '采集进度', '')
                if progress and '按 F10' not in str(progress):
                    self.rec.say.put(str(progress))
                else:
                    self.rec.say.put('正在录，走完点「结束」，或按 F10')
        active = self.active()
        if self.previous and self.previous is not active and self.previous is not self.rec:
            self.attempt(self.previous, lambda: self.result(self.previous))
        self.previous = active
        if not active:
            for tile in self.runs.values():
                key = getattr(tile.task, 'pending_route_choice', None)
                if key and key in tile.choices:
                    self.attempt(self.rec, lambda: tile.choose(key, True))
        if self.timer.isActive() != bool(active):
            self.timer.start() if active else self.timer.stop()
        if self.desk.shelf is self:
            self.desk.dots.setEnabled(not active)
        for t in self.roads:
            t.live = active is t
            t.bar.setEnabled(not active)
            t.switch.setEnabled(t.live or (not active and not t.error and (t.key != 'gather' or bool(t.rows))))
            if t is self.rec:
                if not task:
                    t.switch.set('开始录', 'pen', 'back')
            elif t.live:
                t.switch.set('停止', 'stop', 'stop')
                t.say.put('正在跑，点「停止」或按 F10')
            else:
                t.switch.set('开始', 'play', 'go' if t.key == 'hunt' else 'back')
        for t in self.others:
            t.show_now()

    def result(self, tile):
        tile.say.put(tile.text)
        info = tile.task.info
        result = info.get('本轮收获') or info.get('结果')
        if result:
            match = re.search(r'打了 \d+ 处|走完 \d+ 条路线', str(result))
            text = match.group() if match else str(result).splitlines()[0][:48]
            tile.task.set_route_option('上次', datetime.now().strftime('%Y-%m-%d %H:%M ') + text)
            tile.reload()


PAGES = {SINGLE: Singles, ASSIST: Helpers}
