"""周本耗尽记录的原生设置页按钮。"""
from PySide6.QtWidgets import QMessageBox

from src.daily_flow.modules.weekly_review import LEDGER_UI_KEY, WeeklyLedger


def ledger_buttons():
    return [
        {'text': '查看', 'callback': lambda *_: show_ledger()},
        {'text': '清除本周缓存', 'callback': lambda *_: clear_ledger()},
    ]


def show_ledger():
    try:
        text = WeeklyLedger().describe()
    except Exception as error:
        text = f'无法读取周本耗尽记录：{error}'
    QMessageBox.information(None, LEDGER_UI_KEY, text)


def clear_ledger():
    ledger = WeeklyLedger()
    try:
        text = ledger.describe()
    except Exception as error:
        QMessageBox.warning(None, LEDGER_UI_KEY, f'无法读取周本耗尽记录：{error}')
        return
    box = QMessageBox(QMessageBox.Icon.Question, LEDGER_UI_KEY,
                      f'{text}\n\n确认清除本周缓存？下次运行时将重新向游戏确认次数。',
                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    box.setDefaultButton(QMessageBox.StandardButton.No)
    box.setEscapeButton(QMessageBox.StandardButton.No)
    box.exec()
    if box.clickedButton() != box.button(QMessageBox.StandardButton.Yes):
        return
    try:
        removed = ledger.clear_current_week()
    except Exception as error:
        QMessageBox.warning(None, LEDGER_UI_KEY, f'清除失败：{error}')
        return
    QMessageBox.information(None, LEDGER_UI_KEY,
                            f'已清除 {removed} 条本周耗尽记录。' if removed else '本周没有需要清除的耗尽记录。')
