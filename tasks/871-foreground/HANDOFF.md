# 进展

- `walk_segment(..., foreground=True)` 接受禁止主动拉焦点、未混用后台发送器的宿主前台驱动。未传参数时保持后台专用。
- Windows Python 3.12 用合成帧、替身控制器与真实按键释放逻辑测试。正常前台短步、失焦松开双键、切换模式中断、未授权前台拒绝均通过。
- 复跑 `python -m unittest tests.test_exploration_step_walk tests.test_stop_outcome tests.test_child_shared_calls.DriverContractTests tests.test_architecture tests.test_architecture_entries tests.test_import_cycles`。
- 还需任务调用方显式选用，提供同层且走过的普通箱短线，在普通窗口前台和后台验收。没有在实机上发送方向键、开启宝箱或测试镜头拖动。
