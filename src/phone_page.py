"""「手机远程」页：总开关、地址、配对码和已配对的设备。"""
TITLE = '手机远程'
_service = None


def start():
    """主窗口显示后调用一次。没打开总开关时，不开线程、不监听端口。"""
    global _service
    if _service is None:
        from ok import og
        from src.phone.service import PhoneService
        _service = PhoneService(og.exit_event)
        _service.apply()
    return _service


def build_page():
    from PySide6.QtCore import Qt, QTimer, QUrl
    from PySide6.QtGui import QDesktopServices
    from ok.ui.qt.kit import Button, Label, SettingGroup, SettingRow, Switch
    from ok.ui.qt.widget.Tab import Tab

    service = _service

    class PhonePage(Tab):
        def __init__(self):
            super().__init__()
            self.setObjectName('ok_sp_phone')
            self.add_widget(Label(TITLE, 'display'))
            group = SettingGroup()
            self.power = Switch(service.on)
            self.power.setAccessibleName('打开')
            self.power.toggled.connect(lambda on: (service.set_on(on), self.refresh()))
            group.add_row(SettingRow('打开', '用手机或浏览器看进度、停下的原因和游戏画面。只能看，不能操作。关着的时候谁也连不上。', self.power))
            self.state_row = group.add_row(SettingRow('地址', '正在打开…'))
            self.state = self.state_row.description_label
            self.state.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.open = Button('在浏览器打开', variant='primary')
            self.open.clicked.connect(self.browse)
            self.open_row = group.add_row(SettingRow('网页', '不用安装。手机上用浏览器打开上面的 Tailscale 地址。', self.open))
            self.code = Button('显示配对码')
            self.code.clicked.connect(lambda: (service.pairing.new_code(), self.refresh()))
            self.code_row = group.add_row(SettingRow('配对码', '第一次用的手机或浏览器要填。只能用一次，5 分钟内有效。', self.code))
            self.add_widget(group)
            self.devices = SettingGroup('已配对的设备')
            self.add_widget(self.devices)
            self.listed = None
            self.timer = QTimer(self, interval=1000)
            self.timer.timeout.connect(self.refresh)
            self.refresh()

        def showEvent(self, event):
            super().showEvent(event)
            self.refresh()
            self.timer.start()

        def hideEvent(self, event):
            self.timer.stop()
            super().hideEvent(event)

        def browse(self):
            if service.server is None:
                return
            if not service.pairing.current_code():  # 多半是第一次打开，顺手把配对码亮出来
                service.pairing.new_code()
            QDesktopServices.openUrl(QUrl(service.server.urls[0][1]))  # 这台电脑自己的地址排在最前面
            self.refresh()

        def refresh(self):
            on, server = service.on, service.server
            for row in (self.state_row, self.open_row, self.code_row):
                row.setVisible(on)
            lines = [f'{url}　{kind}' for kind, url in (server.urls if server else ())]
            self.state.setText('\n'.join([*lines, *([service.status] if service.status else [] if server else ['正在打开…'])]))
            code = service.pairing.current_code()
            self.code.setText(f'{code[0][:3]} {code[0][3:]}   {int(code[1]) // 60}:{int(code[1]) % 60:02d}' if code else '显示配对码')
            for button in (self.open, self.code):
                button.setEnabled(server is not None)
            devices = service.pairing.devices
            self.devices.setVisible(bool(devices))
            if devices != self.listed:
                self.listed = devices
                for row in self.devices.rows:
                    row.hide()
                    row.deleteLater()
                self.devices.rows = []
                for one in devices:
                    remove = Button('移除')
                    remove.clicked.connect(lambda _=False, device=one['id']: (service.pairing.remove(device), self.refresh()))
                    self.devices.add_row(SettingRow(one.get('name') or '没有名字的设备', f'{one.get("added")} 配对', remove))
    return PhonePage()
