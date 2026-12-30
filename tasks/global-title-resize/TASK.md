# 国际服标题提示闪烁时确认加载完成

国际服简中标题页的 `CLICK TO START` 会间歇消失。冷启动调窗等待期间，完整标题、侧栏和唯一区服栏能作为标题画面证据。

- `src/startup_resize.py` 复用现有只读标题识别。进游点击条件保持不变。
- `tests/test_startup_resize.py` 覆盖提示消失、更新中、弹窗和缺少区服栏。
