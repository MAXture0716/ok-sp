from ok import BaseTask, og
from ok.ui.qt.kit import icon
from src.vision import blur_diagnostic_frame, recognized_text


class ScreenReadTask(BaseTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = icon('scan')
        self.name = '当前画面 OCR（只读）'
        self.description = '识别整个窗口的文字，结果可选中复制。'
        self.default_config.update({'最低置信度（%）': 60, '同时预览截图': True})
        self.config_type['最低置信度（%）'] = {'min': 1, 'max': 100}

    def validate_config(self, key, value):
        if key == '最低置信度（%）' and not 1 <= value <= 100:
            return '置信度应在 1 到 100 之间'

    def run(self):
        frame = self.next_frame()
        if frame is None or not frame.size:
            self.log_warning('没有收到画面，请检查绑定、窗口状态和截图方式。', screenshot=False)
            return
        view = blur_diagnostic_frame(frame, og)
        if view is None:
            self.log_warning('没能遮住左下角的 UID，已跳过识别和预览。', screenshot=False)
            return
        threshold = self.config['最低置信度（%）'] / 100
        texts = recognized_text(self.ocr(frame=view, threshold=threshold,
                                         log=False, screenshot=False))
        self.info_set('识别文字块数', len(texts))
        # 原生 info_set 会写入日志，正文只交给预览窗口。
        og.my_app.ready.emit(view.copy() if self.config['同时预览截图'] else None,
                             '\n'.join(texts) or '未识别到文字')
        self.log_info(f'OCR 完成，共 {len(texts)} 个文字块')