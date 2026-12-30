"""「一键日常」那一页：上面是今天会做的，下面是还能加的，点一下就换过去。跑完的结果直接写在卡片上。"""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget, QPushButton

from src.daily_flow import consumption_plan as cp
from src.daily_flow import plain
from src.look import glass
from src.look.controls import Cast, Roll, CENTER, LEFT, Segments, blend, font, gradient, lines, short, solid, symbol, tone, wide
from src.look.board import SPACE_X, Board, Tile, daily_items
from src.look.motion import OUT, PAGE, POP, SLIDE, Spring, clock, cut, mix

# 今天会做的多高、还能加的多高、隔多远。窗口矮时收紧，高时舒展，正好铺满一页；再矮才滚动
TIGHT, LOOSE = (68, 47, 8), (82, 56, 11)
HEAD, LEAST, MOST = 42, 300, 400    # 下面每组的名字占的高度，一张卡最窄、最宽
WEEKLY = '自动重案回顾'
DO = 58     # 「＋」「▶」离卡片右边多远；最右边那一格留给「›」
TONES = dict(ok='success', look='warning', now='warning', none='text_secondary')


def columns(view):
    """一行放几张、每张多宽。"""
    room = max(view.width() - view.LEFT - 14, LEAST)
    n = max(1, min(5, int((room + SPACE_X) // (LEAST + SPACE_X))))
    return n, min(float(MOST), (room - SPACE_X * (n - 1)) / n)


def sizes(height, need):
    """窗口高就舒展，矮就收紧，正好铺满一页。need(多高, 矮的多高, 隔多远) 给出一共要多高。"""
    a, b = need(*TIGHT), need(*LOOSE)
    k = cut((height - a) / max(1, b - a))
    return [round(mix(x, y, k)) for x, y in zip(TIGHT, LOOSE)]


class Item(Tile):
    """没加的小卡也保留刚跑完的结果。"""

    def __init__(self, owner, *args, **more):
        self.m, self.swap = Spring(0, PAGE, .002), Spring(1, POP, .004)
        self.kind, self.past, self.needs, self.seat = '', '', False, None
        super().__init__(owner, *args, **more)
        self.m.jump(self.on.x)
        self.m.heard.append(self.moved)
        self.swap.heard.append(self.moved)

    @property
    def high(self):
        return mix(self.owner.low.x, self.owner.tall.x, cut(self.m.x))

    @property
    def least(self):
        return self.w

    def words(self):
        task = self.owner.task
        self.needs = self.owner.picked(self) and bool(plain.missing(task, self.key))
        return plain.summary(task, self.key) or super().words()

    def become(self, kind):
        """右下角的小圆换一种：编号、做好了、没有可领的、要看一眼。"""
        if kind != self.kind:
            self.past, self.kind = self.kind, kind
            self.swap.jump(0)
            self.swap.aim(1)

    # ---- 小窗里的那一句 ----
    def question(self, sheet):
        text = plain.advice(self.owner.task, self.key) if self.kind == 'look' else ''
        if self.key == cp.AUTO and not text:
            return Ask(sheet, self)
        text = text or (f'一周一共最多 {cp.WEEKLY_MAX_COUNT} 次，每次 {cp.WEEKLY_COST} 精力。' if self.key == WEEKLY else '')
        return Note(sheet, text) if text else None

    def settings(self):
        from src.look.desk_meta import common
        if self.task is not self.owner.task:
            return list(dict.fromkeys([*common(self.task), *getattr(self.task, 'advanced_keys', ())]))
        keys = list(self.every)
        if self.key in (cp.AUTO, WEEKLY):
            from src.daily_flow import battle_mode
            if self.key == WEEKLY:
                from src.daily_flow.modules import weekly_review
                from src.look.desk_meta import fighting
                keys.extend(k for k in fighting() if k in self.task.advanced_keys)
                keys.extend((cp.ALLOW, '保存执行报告', weekly_review.LEDGER_UI_KEY))
            keys.extend((battle_mode.RESTORE, '总超时（秒）'))
            mode = cp.TRAIN_MODE_KEY if self.key == cp.AUTO else cp.WEEK_MODE_KEY
            keys.remove(mode)
            keys.insert(0, mode)
        return keys

    def full_page(self):
        """平时看得见的超过四条就进整页，四条以内开小窗；打开某一条才跟着出现的不算。"""
        return len(self.settings()) + (self.key == cp.AUTO) > 4

    def wanted(self):
        config = self.owner.task.config
        if self.key == cp.AUTO:
            mode = config.get(cp.TRAIN_MODE_KEY) if config.get(cp.ALLOW) is True else ''
            own = mode == cp.MODE_COUNT or mode == cp.MODE_ALL and config.get(cp.GOAL) is not True
            return [*([cp.EDIT_TRAIN_PLAN_KEY] if own else ()), cp.GOAL]
        if self.key == WEEKLY:
            return list(cp.WEEK_COUNT_KEYS.values())

    def edited(self, key):
        if self.key == WEEKLY and key in cp.WEEK_COUNT_KEYS.values():
            plain.answer(self.owner.task, self.key, None)

    # ---- 画 ----
    def face(self, p, rect, d, count=0., turn=0., arrow=1.):
        whole, m, on = p.opacity(), cut(self.m.x), cut(self.on.x * 1.25)
        side, mid = mix(34, 46, m), rect.center().y()
        box = QRectF(rect.left() + mix(14, 16, m), mid - side / 2, side, side)
        solid(p, box, side * .35, tone('tile'))
        if on > 0:
            k = .7 + .3 * on
            inner = QRectF(0, 0, side * k, side * k)
            inner.moveCenter(box.center())
            p.setOpacity(whole * on)
            solid(p, inner, side * .35 * k, gradient(inner))
        for name, strength in (('text_secondary', 1 - on), ('ink', on)):
            if strength > .01:
                p.setOpacity(whole * strength)
                symbol(p, self.symbol, tone(name), 22, box.center().x(), mid, d, scale=mix(.78, 1, m))
        p.setOpacity(whole)
        self._mark(p, box, d, count, whole)
        x = box.right() + mix(12, 14, m)
        room, y = rect.right() - x - mix(DO + 26, 42, m), mix(mid - 11, mid - 23, m)
        if self.kind:
            y = mid - 22 - m
        for px, weight, strength, color in ((14.5, 500, 1 - m, 'text_secondary'), (15.5, 600, m, 'text')):
            if strength > .01:
                p.setOpacity(whole * strength)
                p.setFont(font(px, weight))
                p.setPen(tone(color))
                p.drawText(QRectF(x, y, room, 22), LEFT, short(self.name, px, weight, room))
        say = 1. if self.kind else cut(m * 1.8 - .8)
        if say > .01:
            p.setOpacity(whole * say)
            gold = self.live or self.kind == 'look' or not self.kind and self.needs
            color = 'warning' if gold else TONES.get(self.kind, 'text_secondary')
            self.say.draw(p, QRectF(x, mid + 2, room, 20), LEFT, tone(color), face=font(13, 500 if gold else 400), elide=True)
        if m < .99:
            p.setOpacity(whole * (1 - m))
            k = cut(self.owner.triangle.x)
            if k < 1:
                p.setOpacity(whole * (1-m) * (1-k))
                symbol(p, 'plus', tone('text_secondary'), 14, rect.right() - DO, mid, d, turn=90*(m+k))
            if k:
                p.setOpacity(whole * (1-m) * k)
                focused = self.owner.single_buttons[self].hasFocus()
                solid(p, QRectF(rect.right() - DO - 16, mid - 16, 32, 32), 16, tone('track_on' if focused else 'tile'))
                symbol(p, 'play', tone('on_go' if focused else 'text'), 14, rect.right() - DO, mid, d, turn=90*(k-1))
        if arrow > .01:      # 没有设置的卡片也可以展开后单跑
            p.setOpacity(whole * arrow)
            symbol(p, 'next', tone('text_secondary'), 13, rect.right() - 24, mid, d, turn=turn)
        p.setOpacity(whole)

    def _mark(self, p, box, d, count, whole):
        k, t = cut(self.badge.x, 0, 1.3), self.swap.x
        if self.kind:
            k = max(k, t)
        if k < .02:
            return
        p.save()
        p.translate(box.right() - 5, box.bottom() - 5)
        p.scale(k, k)
        for kind, size in ((self.past, 1 - t * 1.7), (self.kind, t)) if t != 1 else ((self.kind, 1.),):
            if size > .02:
                p.save()
                p.scale(size, size)
                p.setOpacity(whole * cut(size))
                self.dot(p, kind, d)
                p.restore()
        p.restore()

    def dot(self, p, kind, d):
        p.setPen(Qt.NoPen)
        p.setBrush(glass.color((0, 0, 0), .22))
        p.drawEllipse(QPointF(0, 1.4), 11, 11)
        gold = tone('track_on') if kind != 'look' or glass.dark() else tone('warning')
        p.setBrush({'ok': glass.color((.247, .616, .420)), 'none': QColor('#7d8494')}.get(kind, gold))
        p.drawEllipse(QPointF(0, 0), 10.4, 10.4)
        if kind == 'ok':
            symbol(p, 'tick', QColor('#ffffff'), 12, 0, 0, d)
        elif kind == 'none':
            solid(p, QRectF(-4.5, -1.1, 9, 2.2), 1.1, QColor('#ffffff'))
        elif kind == 'look':
            symbol(p, 'bang', tone('on_go'), 12, 0, 0, d)
        else:
            self.number.draw(p, QRectF(-11, -11, 22, 21.5), CENTER, tone('on_go'), face=font(12, 700), elide=True)


class Ask(QWidget):
    """「花多少精力」：全部花完，还是自己定。选好就自己收回去。"""

    def __init__(self, sheet, item):
        super().__init__(sheet.rows)
        self.sheet, self.item = sheet, item
        config = item.owner.task.config
        mode = config.get(cp.TRAIN_MODE_KEY) if config.get(cp.ALLOW) is True else ''
        self.bar = Segments(['全部花完', '自己定'], {cp.MODE_ALL: 0, cp.MODE_COUNT: 1}.get(mode, -1), 42 - 2, sheet.WIDE - 36, self)
        self.bar.px = 14
        self.bar.setAccessibleName('花多少精力')
        self.bar.move(10, 4)
        self.bar.picked.connect(self.answer)
        self.resize(sheet.WIDE - 16, 54)

    def answer(self, i):
        task, sheet = self.item.owner.task, self.sheet
        plain.answer(task, self.item.key, ('all', 'own')[i])
        sheet.edited(cp.TRAIN_MODE_KEY)
        if not plain.missing(task, self.item.key) and i == 0:
            clock.after(.55, lambda: sheet.on and sheet.desk.sheet is sheet and sheet.desk.close_sheet())


class Note(QWidget):
    """金色的那几项点开，先说该怎么办。"""

    def __init__(self, sheet, text):
        super().__init__(sheet.rows)
        self.lines = lines(text, 13.5, 400, sheet.WIDE - 16 - 24, 3)
        self.setAccessibleName(text)
        self.resize(sheet.WIDE - 16, 21 * len(self.lines) + 16)

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
            p.setFont(font(13.5))
            p.setPen(tone('text'))
            for i, text in enumerate(self.lines):
                p.drawText(QRectF(12, 3 + 21 * i, self.width() - 20, 21), LEFT, text)


class Line:
    """标题下面那一句，可以分几段颜色。换的时候旧的上去，新的从下面进来。"""
    PX = 14.5

    def __init__(self, host):
        self.now, self.old, self.s = [], [], Spring(1, PAGE, .004, [host])

    def put(self, pieces, animate=True):
        pieces = [(text, kind) for text, kind in pieces if text]
        if pieces == self.now:
            return
        self.old, self.now = self.now if animate else [], pieces
        self.s.jump(0 if animate else 1)
        if animate:
            self.s.aim(1)

    def width(self):
        return sum(wide(text, self.PX, 600) for text, _ in self.now)

    def draw(self, p, x, y):
        t, whole = cut(self.s.x), p.opacity()
        for pieces, move, strength in ((self.old, -9 * t, 1 - 2 * t), (self.now, 9 * (1 - t), t * 1.5 - .5)):
            if strength <= .003:
                continue
            p.setOpacity(whole * cut(strength))
            at = x
            for text, kind in pieces:
                p.setFont(font(self.PX, 600 if kind != 'none' else 500))
                p.setPen(tone(TONES.get(kind, 'text')))
                step = wide(text, self.PX, 600)
                p.drawText(QRectF(at, y + move, step + 8, 24), LEFT, text)
                at += step
        p.setOpacity(whole)


class Today(Board):
    make = Item

    def __init__(self, desk, task, parent):
        self.tall, self.low, self.gap = Spring(LOOSE[0], PAGE, .05), Spring(LOOSE[1], PAGE, .05), LOOSE[2]
        # 还没加的照原来的分组摆：每组的名字、它在哪、看不看得见
        self.parts = [(name, Spring(0, PAGE, .05), Spring(0, PAGE, .004)) for name, _ in self.items(task)]
        desk.only = True
        super().__init__(desk, task, parent)
        for spring in (self.tall, self.low, *(s for _, *pair in self.parts for s in pair)):
            spring.heard.append(self.update)
        self.heads = self.parts
        self.triangle = Spring(0, PAGE, .002, [self.update])
        self.single_buttons = {}
        for tile in self.tiles:
            b = PlanButton(self)
            b.setAttribute(Qt.WA_TransparentForMouseEvents)
            b.setAccessibleName('只跑' + tile.name)
            b.clicked.connect(lambda _, tile=tile: self.single(tile))
            self.single_buttons[tile] = b
        self.sync_actions()

    def sync_actions(self):
        cleared = bool(self.desk.plans and self.desk.plans.cleared)
        self.triangle.aim(float(cleared))
        enabled = not self.desk.locked()
        for tile, b in self.single_buttons.items():
            b.setVisible(cleared and not self.picked(tile) and not self.running)
            b.setEnabled(enabled)
            b.setGeometry(round(tile.slot[0] + tile.w - DO - 22), round(tile.slot[1] - self.offset), 44, round(self.low.to))

    def changed(self):
        super().changed()
        self.desk.save_plan()

    def told(self, tile, back):
        super().told(tile, back)
        self.desk.save_plan()

    def single(self, tile):
        if not self.desk.plans or not self.desk.plans.cleared or self.picked(tile) or self.desk.locked():
            return
        self.desk.run_one(tile)

    def mouseReleaseEvent(self, event):
        hand = self.down
        if hand and not hand['up'] and hand.get('solo'):
            tile = hand['tile']
            self.down = None
            tile.press.aim(1, POP)
            if self.hit(event.position()) is tile and self.zone(tile, event.position()) == 'run':
                self.single(tile)
            return
        super().mouseReleaseEvent(event)

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        if self.down:
            self.down['solo'] = self.zone(self.down['tile'], event.position()) == 'run'

    mouseDoubleClickEvent = mousePressEvent

    @staticmethod
    def items(task):
        return [(name, [row for row in rows if row[0] is not None]) for name, rows in daily_items(task)]

    # ---- 排位置 ----
    @property
    def step(self):
        return self.tall.to + self.gap

    def fixed(self, tile):
        return not self.picked(tile)

    def picked(self, tile):
        # 单跑只改变执行范围，清单仍显示玩家原来的选择和编号。
        if self.desk.temporary:
            return tile.key in self.desk.temporary.picked
        return super().picked(tile)

    def walk(self):
        return [t for t in self.line() if self.picked(t)] + [t for t in self.tiles if not self.picked(t)]

    def zone(self, tile, pos):
        """点在卡片右边哪一格：'set' 进设置，'run' 只跑这一件；别处是加上或拿掉。"""
        far, on = tile.rect().right() - pos.x(), self.picked(tile)
        if far < (46 if on else DO - 18):
            return 'set'
        if not on and self.desk.plans and self.desk.plans.cleared and far < DO + 26:
            return 'run'

    def arrow(self, tile, pos):
        return self.zone(tile, pos) == 'set'

    def columns(self):
        return columns(self)

    def sizes(self, up, low, heads):
        return sizes(self.height(), lambda tall, small, gap: 2 * self.TOP - gap + up * (tall + gap)
                     + heads * HEAD + low * (small + gap))

    def place(self, still=False):
        n, w = self.columns()
        chosen = [t for t in self.line() if self.picked(t)]
        others = [[t for t in self.tiles if t.group == part and not self.picked(t)] for part in range(len(self.parts))]
        up = -(-len(chosen) // n)
        tall, small, self.gap = self.sizes(up, sum(-(-len(own) // n) for own in others), sum(map(bool, others)))

        def move(spring, to, feel=PAGE, now=False):
            spring.jump(to) if still or now else spring.aim(to, feel)

        def put(tile, i, top, step, part):
            x, y = self.LEFT + i % n * (w + SPACE_X), top + i // n * step
            before, tile.seat = tile.seat, (part, i // n)
            tile.w, tile.slot = w, (x, y)
            if tile is self.held:
                return
            # 在同一段里换了行的从底下过去，不和别的卡片叠着横穿
            if not still and before and before[0] == part and before[1] != i // n and tile.dive.x < .08:
                tile.dive.jump(1)
                tile.dive.aim(0, (.52, 1.))
            move(tile.x, x, SLIDE)
            move(tile.y, y, SLIDE)

        move(self.tall, tall)
        move(self.low, small)
        move(self.count, 1.)
        for i, tile in enumerate(chosen):
            if tile.no != i + 1:
                tile.number.put(str(i + 1), 1 if i + 1 > tile.no else -1, not still)
                tile.no = i + 1
            put(tile, i, self.TOP, tall + self.gap, 0)
            move(tile.m, 1)
            move(tile.o, 1)
        y, dim = self.TOP + up * (tall + self.gap), .45 if self.running else 1.
        for part, ((_, top, shown), own) in enumerate(zip(self.parts, others), 1):
            if own:
                move(top, y + 5, now=shown.x < .02)     # 刚冒出来的名字直接在原位显出来，不从别处飞过来
            move(shown, dim if own else 0)
            for i, tile in enumerate(own):
                put(tile, i, y + HEAD, small + self.gap, part)
                move(tile.m, 0)
                single = self.desk.temporary
                move(tile.o, 1. if single and single.tile.key == tile.key else dim)
            if own:
                y += HEAD - (-len(own) // n) * (small + self.gap)
        self.fit(y - self.gap, still, move)
        if hasattr(self, 'single_buttons'):
            self.sync_actions()
        self.update()

    def show_only(self, only, still=False):
        self.cancel()
        self.focus = None
        self.only = self.desk.only = True
        self.scroll_to(0, still, (.40, 1.))
        self.place(still)
        self.desk.hint()

    # ---- 点一下 ----
    def toggle(self, tile, at=(0., 0.)):
        if self.running or self.desk.locked():
            tile.x.v += 240
            tile.x.aim(tile.x.to, (.24, .34))
            return self.desk.hint('正在运行或排队，结束后再改')
        self.change(tile, at)

    def open(self, tile):
        self.reveal(tile)
        if self.scroll in clock.moving or self.waiting is not None:
            self.pending_sheet = tile
        else:
            self.desk.open_sheet(self, tile, cut(self.count.x))

    def change(self, tile, at=(0., 0.)):
        back, on = self.keep(), not self.picked(tile)
        self.task.config[tile.key] = on
        tile.tick(on, at)
        tile.become('')
        self.changed()
        self.place()
        self.desk.hint(f'已{"加上" if on else "拿掉"}「{tile.name}」', back)
        if on and plain.missing(self.task, tile.key):
            clock.after(.36, lambda: self.ask(tile))

    def ask(self, tile):
        """加上的这一项还差一步，就把它的小窗打开问一句。"""
        if self.desk.board is self and self.isVisible() and self.picked(tile) and not self.down and not self.running:
            self.open(tile)

    # ---- 跑起来、跑完 ----
    def follow(self, active):
        if active != self.running:
            self.running = active
            if active:
                self.desk.close_sheet()
                if not self.desk.temporary:
                    self.scroll_to(0, feel=(.40, 1.))
                self.desk.hint()        # 「撤销」不留到跑起来以后，马上写做到第几项
            self.place()
        said = plain.cards(self.task)
        single = self.desk.temporary
        for tile in self.tiles:
            included = tile.key == single.tile.key if single else self.picked(tile)
            say = said.get(tile.key) if not active or included else None
            now = active and say is not None and say.kind == 'now'
            if now and not tile.glow.to:
                tile.flow.jump(0)
                tile.glow.aim(1)
                tile.flow.aim(.9, (30., 1.))
            elif not now and tile.glow.to:
                tile.flow.aim(1, (.26, 1.))
                tile.glow.aim(0, (.5, 1.))
            tile.live = now
            tile.become(say.kind if say and say.kind in ('ok', 'none', 'look') else '')
            tile.say.put(say.text if say and say.text and say.kind != 'wait' else tile.words())
        self.sync_actions()
        self.desk.headline()
        self.update()


class PlanButton(QPushButton):
    """文字和底色由同一块画布画，按钮保留键盘焦点和读屏语义。"""

    def paintEvent(self, event):
        pass

    def focusInEvent(self, event):
        super().focusInEvent(event)
        if isinstance(self.parent(), PlanRow):
            self.parent().show_button(self)
        else:
            board = self.parent()
            board.focus = next(t for t, button in board.single_buttons.items() if button is self)
            board.reveal(board.focus)
            board.update()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.parent().update()


class PlanRow(Cast, QWidget):
    def __init__(self, desk):
        super().__init__(desk.right)
        self.cast()
        self.desk, self.buttons, self.gone = desk, [], []
        self.left, self.span, self.scroll = [Spring(0, PAGE, .05, [self.layout_buttons]) for _ in range(3)]
        self.lit = Spring(1, OUT, .01, [self.update])       # 亮块有多亮，清空时原地淡掉
        self.end = 0
        self.hide()

    def sync(self):
        store = self.desk.plans
        names = [*store.names, None]
        if len(self.buttons) > len(names):      # 删掉的那块原地淡出去，后面的滑过来补上
            for button in [b for b in self.buttons if b.name not in names]:
                self.buttons.remove(button)
                left = Spring(1, OUT, .01, [self.update, self.around])
                self.gone = [g for g in self.gone if g[2].x > .02]
                self.gone.append((QRectF(button.geometry()), button.label, left))
                left.aim(0) if self.isVisible() else left.jump(0)
                button.hide()
                button.deleteLater()
        x = 0
        for i, name in enumerate(names):
            if i == len(self.buttons):
                b = PlanButton(self)
                b.setCursor(Qt.PointingHandCursor)
                b.label = Roll(self)
                b.position = Spring(x, PAGE, .05, [self.layout_buttons])
                b.clicked.connect(lambda _, b=b: self.desk.choose_plan(b))
                self.buttons.append(b)
                b.show()
            b = self.buttons[i]
            b.name = name
            label = f'{name}  {store.count(name)} 项' if name else ''
            b.label.put(label, animate=self.isVisible())
            b.setAccessibleName(('当前方案，' if name == store.active and not store.cleared else '') +
                                (label or '把当前勾选存为新方案'))
            b.setToolTip(label or '存为新方案')
            b.resize(min(260, round(wide(label, 15, 600)) + 36) if name else 44, 44)
            b.position.aim(x)
            x += b.width() + 10
        self.end = x - 10
        target = self.buttons[list(store.names).index(store.active)]
        self.left.aim(target.position.to)
        self.span.aim(target.width())
        self.lit.aim(0 if store.cleared else 1)
        self.show_button(target)
        self.layout_buttons()

    def show_button(self, b):
        x = b.position.to
        right = x + b.width()
        if len(self.buttons) > 1 and b is self.buttons[-2]:
            right = self.end
        self.slide(cut(self.scroll.to, right - self.width(), x))
        self.update()

    def slide(self, x):
        # 停在牌子之间，最后一套和加号一起露出来。
        limit = max(0, self.end - self.width())
        target = cut(x, 0, limit)
        stops = [b.position.to for b in self.buttons]
        self.scroll.aim(next((s for s in stops if s >= target), 0))

    def resizeEvent(self, event):
        self.slide(self.scroll.to)

    def wheelEvent(self, event):
        delta = event.pixelDelta() if not event.pixelDelta().isNull() else event.angleDelta()
        distance = delta.x() or delta.y()
        if distance > 0:
            self.slide(max((b.position.to for b in self.buttons if b.position.to < self.scroll.to), default=0))
        elif distance < 0:
            self.slide(self.scroll.to + 1)

    def layout_buttons(self):
        for b in self.buttons:
            b.move(round(b.position.x - self.scroll.x), 0)
        self.update()
        self.around()

    def mood(self):
        return (*((b.x(), b.width()) for b in self.buttons), *((r.x(), round(left.x, 2)) for r, _, left in self.gone))

    def halo(self, p):
        """影子落在这一排外面；滑出去一半的，影子也跟着淡。"""
        for r, there in [*((QRectF(b.geometry()), 1.) for b in self.buttons), *((QRectF(r), left.x) for r, _, left in self.gone)]:
            inside = there * cut((min(r.right(), self.width()) - max(r.left(), 0)) / r.width())
            if inside > 0:
                p.save()
                r.translate(self.pos())
                self.outside(p, r, 22)
                p.setOpacity(inside)
                glass.plate(p, r, 'pill', self.devicePixelRatioF(), radius=22)
                p.restore()

    def paintEvent(self, event):
        with self.start() as p:
            p.setOpacity(1 if self.isEnabled() else .45)
            d, whole = self.devicePixelRatioF(), p.opacity()
            for r, label, left in self.gone:
                if left.x > .02:
                    p.save()
                    p.setOpacity(whole * left.x)
                    label.draw(p, r.adjusted(10, 0, -10, 0), CENTER, tone('text'), face=font(15, 600), elide=True)
                    p.setClipPath(glass.shape(r, 22))
                    p.setCompositionMode(QPainter.CompositionMode_DestinationOver)
                    glass.plate(p, r, 'pill', d, radius=22)
                    p.restore()
            for b in self.buttons:
                r = QRectF(b.geometry())
                if r.right() > self.width() and self.scroll not in clock.moving:
                    continue
                p.save()
                p.setClipPath(glass.shape(r, 22))
                glass.plate(p, r, 'pill', d, radius=22)
                p.restore()
                if b.hasFocus():
                    p.setPen(tone('warning'))
                    p.setBrush(Qt.NoBrush)
                    p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 21, 21)
                if not b.name:
                    symbol(p, 'plus', tone('text_secondary'), 16, r.center().x(), 22, d)
            thumb = QRectF(self.left.x - self.scroll.x, 0, self.span.x, 44)
            for active in (False, True):
                if active:
                    if thumb.width() < 1 or self.lit.x < .01:
                        break
                    p.setOpacity(whole * cut(self.lit.x))
                    solid(p, thumb, 22, gradient(thumb))
                    p.setClipPath(glass.shape(thumb, 22))
                for b in self.buttons:
                    if b.name and (b.geometry().right() < self.width() or self.scroll in clock.moving):
                        b.label.draw(p, QRectF(b.geometry()).adjusted(10, 0, -10, 0), CENTER,
                                     tone('ink' if active else 'text'), face=font(15, 600), elide=True)


class ClearButton(Cast, QPushButton):
    def __init__(self, desk):
        super().__init__(desk.right)
        self.cast()
        self.fade = Spring(0, PAGE, .002, [self.update])
        self.setCursor(Qt.PointingHandCursor)
        self.clicked.connect(desk.clear_plan)
        self.hide()

    def sync(self, cleared):
        self.setAccessibleName('恢复清空前的方案' if cleared else '临时清空日常勾选')
        self.fade.aim(float(cleared))

    def halo(self, p):
        r = QRectF(self.geometry()).adjusted(1, 1, -1, -1)
        self.outside(p, r, 21)
        glass.plate(p, r, 'pill', self.devicePixelRatioF(), radius=21)

    def paintEvent(self, event):
        with self.start() as p:
            r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
            d, k, whole = self.devicePixelRatioF(), cut(self.fade.x), 1 if self.isEnabled() else .45
            p.setOpacity(whole)
            p.save()
            p.setClipPath(glass.shape(r, 21))
            glass.plate(p, r, 'pill', d, radius=21)
            p.restore()
            color = blend(tone('text'), tone('warning'), k)
            p.setPen(color)
            pen = p.pen()
            pen.setWidthF(2.5 if self.hasFocus() else 1.4)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r, 21, 21)
            p.setFont(font(15, 600))
            for text, mark, size, turn, alpha in [('清空', 'plus', 20, 45, 1 - k), ('恢复', 'reset', 16, 0, k)]:
                p.setOpacity(whole * alpha)
                symbol(p, mark, color, size, r.center().x() - 21, 22, d, turn=turn)
                p.drawText(r.translated(12, 0), CENTER, text)
