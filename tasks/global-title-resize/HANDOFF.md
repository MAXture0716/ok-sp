# 验证记录

- 基于主线 `36c13cf`。本次只补充启动调窗的加载判断。#742 已处理复用窗口时的进游复读，两处不互相替代。
- 未出现提示文字时，仅接受国际服只读识别返回的 `wake`。更新与加载提示仍优先，其他状态不改。
- 曾在实机观察到国际服标题动画期间提示消失，重新连接已有窗口后成功调至 1920×1080。冷启动的连续加载识别修复仅做离线验证。
- Windows Python 3.12 下运行 `python -m unittest tests.test_startup_resize tests.test_title_readonly tests.test_launcher tests.test_launcher_start`，207 项通过。
