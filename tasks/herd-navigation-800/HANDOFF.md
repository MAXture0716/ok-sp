# 聚集区寻怪反馈交接

- 基线 `d5cf6e6`，分支 `feat/herd-navigation-800`。只调整了寻怪期间的移动判断。
- 下一次实机可选一处已录制的狼人聚集区，记录标记持续偏转、贴墙、短暂失锁后重新对准的情况。此次没有实机或录像验证。
- 以下数字来自 `tests.test_herd.Round` 的模拟时钟，与游戏实际耗时无关。
- 标记或人物方向持续偏差 30°，此前三次转向后仍向前走，模拟 40.5 秒发出 15 次 W。现在第三次转向后按新画面核对，仍未对准就返回「走不到」，不按 W。
- 标记在正前方、位置只有微小波动时，原来 40.5 秒反复走了 45 次，最后判为「没找到人」。现在按原地定位容差累计位移，连续三次没走开就返回「走不到」，同一模拟耗时 2.8 秒。
- 复用原调度。两个可见区域的整轮测试依次尝试第一处、第二处、第一处。空场转圈、宣战确认、遇袭、结算和掉落流程保留。
- 失锁时先退出原有的持键回调，松手后用连续画面恢复定位。沿用街道的 0.3 米漂移容差，避免让 wait 比较两个浮点位置元组是否完全相同。每次相差 0.01 米时可恢复，交替相差 7 米时停步。
- `python -B -m unittest tests.test_herd tests.test_herd_walk tests.test_herd_routes tests.test_herd_map -q` 通过 110 项。
- `python -S -B -m unittest tests.test_architecture tests.test_import_cycles tests.test_architecture_entries -q` 通过 19 项。
