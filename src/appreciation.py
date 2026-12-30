"""两套界面共用的微信赞赏弹窗。只在用户点开时读取 README 的本地图片。"""
from hashlib import sha256
from pathlib import Path

CODE = Path(__file__).resolve().parents[1] / 'docs' / 'wechat-appreciation.jpg'
# 仅展示维护者核对过的那张码。更换时一起核对收款人并更新摘要。
CODE_SHA256 = 'd8d874e1649c6310851190f8a951f8acd67c939b1d663155259add94d2c650b7'
TITLE = '侦探，今天的日常就交给我吧！'
MESSAGE = '如果觉得这位小助手还算称职，欢迎请我喝杯咖啡 ☕'
CAPTION = '微信赞赏码'


def show_appreciation(parent):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPixmap
    from PySide6.QtWidgets import QLabel
    from ok.ui.qt.kit import Dialog, Label

    name = 'ok_sp_appreciation_dialog'
    if any(d.isVisible() for d in parent.window().findChildren(Dialog, name)):
        return
    dialog = Dialog(parent, TITLE, MESSAGE, ok_text='下次一定', width=416)
    dialog.setObjectName(name)
    dialog.set_cancel_visible(False)
    dialog.ok_button.setFixedWidth(144)
    dialog._buttons.addStretch(1)
    dialog.title_label.setAlignment(Qt.AlignCenter)
    dialog.message_label.setAlignment(Qt.AlignCenter)
    try:
        data = CODE.read_bytes()
    except OSError:
        data = b''
    image = QPixmap()
    if sha256(data).hexdigest() != CODE_SHA256 or not image.loadFromData(data):
        dialog.message_label.setText('暂时无法显示微信赞赏码。感谢你的支持！')
        dialog.ok_button.setText('关闭')
    else:
        code = QLabel()
        code.setAccessibleName('微信赞赏码')
        code.setContentsMargins(8, 8, 8, 8)
        code.setStyleSheet('background: white; border-radius: 16px;')
        scale = dialog.devicePixelRatioF()
        picture = image.scaledToWidth(round(344 * scale), Qt.SmoothTransformation)
        picture.setDevicePixelRatio(scale)
        code.setPixmap(picture)
        dialog.body.addWidget(code, 0, Qt.AlignCenter)
        dialog.body.addWidget(Label(CAPTION, 'caption'), 0, Qt.AlignCenter)
    dialog.accepted.connect(dialog.deleteLater)
    dialog.rejected.connect(dialog.deleteLater)
    dialog.open()


def install(window):
    """原版导航的独立按钮，不注册成任务页，也不会改变当前页的选中状态。"""
    nav = getattr(window, 'navigation', None)
    footer = getattr(nav, '_bottom', None)
    if footer is None:
        return
    from ok.ui.qt.kit.navigation import NavItem

    if nav.findChild(NavItem, 'ok_sp_appreciation') is not None:
        return
    button = NavItem('ok_sp_appreciation', '赞赏', 'heart', nav)
    button.setObjectName('ok_sp_appreciation')
    button.setCheckable(False)
    button.set_compact(nav.is_compact())
    nav.compact_changed.connect(button.set_compact)
    button.clicked.connect(lambda: show_appreciation(button))
    footer.insertWidget(0, button)
