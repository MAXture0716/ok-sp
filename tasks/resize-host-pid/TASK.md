# 隔离调窗测试的宿主进程号

只修改 `tests/test_startup_resize.py` 的 `StartHarness.build()`。模拟游戏的进程号为 7 或 8，宿主应始终是另一个进程。
保留真实窗口身份检查，验证测试进程号与模拟游戏重合时的启动、换窗和拒绝绑定行为。
