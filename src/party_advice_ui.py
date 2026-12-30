"""只读配队窗口，等级仅用于本次计算。"""
from src.daily_flow.char_catalog import CHARACTERS
from src.daily_flow.party_advice import MODES, ROLES, recommend


def create_advice_dialog(parent=None):
    """打开界面时才加载 Qt，离线导入不需要桌面环境。"""
    from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                                   QGridLayout, QHBoxLayout, QLabel, QLineEdit, QScrollArea, QSpinBox,
                                   QVBoxLayout, QWidget)

    class AdviceDialog(QDialog):
        def __init__(self, parent=None):
            super().__init__(parent)
            self.setWindowTitle('配队推荐')
            layout = QVBoxLayout(self)
            layout.setContentsMargins(22, 18, 22, 16)
            layout.setSpacing(12)
            intro = QLabel('填入已拥有角色的等级。显示「—」的角色不参加，关闭窗口后不保留等级。')
            intro.setWordWrap(True)
            layout.addWidget(intro)
            choices = QHBoxLayout()
            self.mode, self.core = QComboBox(), QComboBox()
            self.mode.addItems(MODES)
            self.core.addItem('不限', None)
            for c in CHARACTERS:
                self.core.addItem(c.zh_name, c.slug)
            for title, field in [('用途', self.mode), ('一队核心', self.core)]:
                label = QLabel(title)
                label.setBuddy(field)
                field.setAccessibleName(title)
                choices.addWidget(label)
                choices.addWidget(field, 1)
                field.currentIndexChanged.connect(self.refresh)
            self.dual = QCheckBox('双队不重人')
            self.dual.toggled.connect(self.refresh)
            choices.addWidget(self.dual)
            layout.addLayout(choices)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            form = QWidget()
            grid = QGridLayout(form)
            grid.setHorizontalSpacing(14)
            grid.setVerticalSpacing(7)
            self.levels = {}
            for i, (role, title) in enumerate(ROLES.items()):
                head = QLabel(title)
                font = head.font()
                font.setBold(True)
                head.setFont(font)
                grid.addWidget(head, 0, 2*i, 1, 2)
                for j, c in enumerate((v for v in CHARACTERS if v.role == role), 1):
                    level = QSpinBox()
                    level.setRange(0, 99)
                    level.setSpecialValueText('—')
                    level.setAccessibleName(c.zh_name + '等级')
                    level.setMinimumWidth(62)
                    level.setToolTip(c.combat_style + ' · ' + c.element_zh)
                    name = QLabel(c.zh_name)
                    name.setBuddy(level)
                    name.setToolTip(level.toolTip())
                    self.levels[c.slug] = level
                    level.valueChanged.connect(self.refresh)
                    grid.addWidget(name, j, 2*i)
                    grid.addWidget(level, j, 2*i+1)
            grid.setRowStretch(grid.rowCount(), 1)
            scroll.setWidget(form)
            layout.addWidget(scroll, 1)
            self.note = QLabel()
            self.note.setWordWrap(True)
            self.note.setMinimumHeight(42)
            layout.addWidget(self.note)
            self.lines = []
            for index in (1, 2):
                row = QHBoxLayout()
                row.addWidget(QLabel(f'{index} 队'))
                line = QLineEdit()
                line.setReadOnly(True)
                line.setAccessibleName(f'推荐阵容 {index}')
                row.addWidget(line)
                layout.addLayout(row)
                self.lines.append(line)
            hint = QLabel('依次为主攻、击破、辅助和生存。选中结果后可自行复制，不会改动旅馆目标阵容。')
            hint.setWordWrap(True)
            layout.addWidget(hint)
            close = QDialogButtonBox(QDialogButtonBox.Close)
            close.button(QDialogButtonBox.Close).setText('关闭')
            close.rejected.connect(self.reject)
            layout.addWidget(close)
            self.resize(850, 610)
            self.refresh()

        def refresh(self):
            for line in self.lines:
                line.clear()
                line.setToolTip('')
            self.lines[1].setEnabled(self.dual.isChecked())
            mode = self.mode.currentText()
            try:
                teams = recommend({s: v.value() for s, v in self.levels.items()},
                                  mode=mode, core=self.core.currentData(), teams=1+self.dual.isChecked())
            except ValueError as e:
                self.note.setText(str(e))
                return
            focus = '击破' if mode == '首领破势' else '主攻'
            why = f'优先考虑全队等级，{focus}等级计两次。同等练度优先匹配主攻风格。'
            if self.dual.isChecked():
                why += '双队先平衡两队练度。'
            self.note.setText(why)
            for line, team in zip(self.lines, teams):
                line.setText(team.lineup)
                line.setToolTip('等级  ' + ' / '.join(map(str, team.levels)))

    return AdviceDialog(parent)


def show_advice():
    from PySide6.QtWidgets import QApplication
    create_advice_dialog(QApplication.activeWindow()).exec()
