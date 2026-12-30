"""重案回顾的两关共用每周次数。只展示本地配置，不访问游戏或写入账本。"""
from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QWidget

from src.daily_flow import consumption_plan as cp
from src.look.controls import Field, font, short, tone
from src.look.motion import POP, Spring

# 只供设置页辨认这块内容，不作为配置项保存。
PANEL = '重案回顾次数分配'
COUNTS = tuple(cp.WEEK_COUNT_KEYS.values())
LEFT = Qt.AlignVCenter | Qt.AlignLeft
RIGHT = Qt.AlignVCenter | Qt.AlignRight


def grouped(keys, config):
    """只合并成对的周本次数。未选择方式时隐藏旧数值，不删除已保存的分配。"""
    if cp.WEEK_MODE_KEY not in keys or not all(key in keys for key in COUNTS):
        return keys
    result = [key for key in keys if key not in COUNTS]
    if config.get(cp.WEEK_MODE_KEY) in (cp.MODE_COUNT, cp.MODE_ALL):
        result.insert(result.index(cp.WEEK_MODE_KEY) + 1, PANEL)
    return result


class Allocation(QWidget):
    """复用两个原生次数控件，卡片和弹窗用同一份计划显示分项与总额。"""
    key = PANEL
    changed = Signal(str)

    def __init__(self, task, kind, parent):
        super().__init__(parent)
        self.task = task
        self.line = kind == 'line'
        self.lit = Spring(1, POP, heard=[self.update])
        self.setAccessibleName(PANEL)
        self.fields = []
        for dungeon, key in cp.WEEK_COUNT_KEYS.items():
            field = Field(task, key, 'line', name=dungeon, parent=self)
            field.control.setAccessibleName(key)
            field.changed.connect(self.changed.emit)
            self.fields.append(field)
        self.refresh_plan()

    def refresh(self):
        for field in self.fields:
            field.refresh()
        self.refresh_plan()

    def refresh_plan(self):
        config = self.task.config
        plan = cp.weekly_plan(config)
        values = [config.get(key, 0) for key in COUNTS]
        valid = all(type(x) is int and 0 <= x <= cp.WEEKLY_MAX_COUNT for x in values)
        self.total = sum(values) if valid else None
        self.note = f'每次领奖 {cp.WEEKLY_COST} 精力，剩余次数以游戏内为准'
        self.problem = False
        if not valid or self.total > cp.WEEKLY_MAX_COUNT:
            self.problem, self.note = True, '次数设置有误，请重新分配'
        elif config.get(cp.WEEK_MODE_KEY) == cp.MODE_COUNT and cp.weekly_count_entries_from_config(config) != ():
            self.problem, self.note = True, '请核对旧清单和两关的次数设置'
        elif not self.total:
            self.note = '两关均为 0 次，本轮跳过重案回顾'
        elif not plan.ok:
            self.problem, self.note = True, '请先核对副本和次数设置'
        if self.problem:
            self.total = None
        self.counts = tuple(values) if not self.problem else (0, 0)
        for field, name, count in zip(self.fields, cp.WEEK_COUNT_KEYS, self.counts):
            detail = f'{count * cp.WEEKLY_COST} 精力' if count else '跳过'
            field.name = name if self.problem else f'{name}   ·   {detail}'
            field.update()
        self.title = '请核对次数' if self.problem else f'计划 {self.total} 次  /  每周上限 {cp.WEEKLY_MAX_COUNT} 次'
        self.cost = '' if self.problem else f'最多 {self.total * cp.WEEKLY_COST} 精力'
        self.setAccessibleDescription(f'{self.title} {self.cost} {self.note}')
        self.update()

    def preferred_height(self, width):
        return 184 if self.line else 196

    def resizeEvent(self, event):
        margin = 14 if self.line else 20
        for i, field in enumerate(self.fields):
            field.setGeometry(margin, 52 + 44*i, self.width() - 2*margin + 8, 44)

    def paintEvent(self, event):
        m = 14 if self.line else 20
        width = self.width() - 2*m
        colors = [tone('link'), tone('success')]
        with QPainter(self) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
            if self.line:
                p.setPen(tone('border'))
                p.setBrush(tone('well'))
                p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 17, 17)
            p.setFont(font(13, 600))
            p.setPen(tone('text'))
            p.drawText(QRectF(m, 10, width, 23), LEFT, self.title)
            p.setPen(tone('link'))
            p.drawText(QRectF(m, 10, width, 23), RIGHT, self.cost)
            gap = 5
            slot = (width - gap * (cp.WEEKLY_MAX_COUNT - 1)) / cp.WEEKLY_MAX_COUNT
            p.setPen(Qt.NoPen)
            used = 0
            for i, field in enumerate(self.fields):
                count = self.counts[i]
                p.setBrush(colors[i] if count else tone('track'))
                p.drawEllipse(QRectF(m, field.y()+19, 6, 6))
                for _ in range(count):
                    p.drawRoundedRect(QRectF(m + used*(slot+gap), 40, slot, 5), 2.5, 2.5)
                    used += 1
            p.setBrush(tone('track'))
            for i in range(used, cp.WEEKLY_MAX_COUNT):
                p.drawRoundedRect(QRectF(m + i*(slot+gap), 40, slot, 5), 2.5, 2.5)
            p.setPen(tone('border'))
            p.drawLine(m, 144, self.width()-m, 144)
            p.setFont(font(12.5))
            p.setPen(tone('warning' if self.problem else 'text_secondary'))
            p.drawText(QRectF(m, 145, width, self.height()-149), LEFT, short(self.note, 12.5, 400, width))
