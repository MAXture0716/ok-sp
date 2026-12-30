# 共用诊断画面遮挡设置

- 在 `refactor/shared-diagnostic-blur` 分支将框架遮挡区域和算法的读取集中到 `src/vision.py`。
- 仅接入 `src/ocr_button.py`、`src/tasks/PreviewTask.py` 和 `src/tasks/ScreenReadTask.py`。手机端保持不变。
- 按 #828 评审意见，框架交回原帧时停止预览、保存和 OCR。只保存已遮挡的副本，失败提示不附截图。
- 用合成画面核对原帧、预览和 OCR 输入，检查跨平台导入和架构边界。
