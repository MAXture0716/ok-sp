# #190 单段移动交接

- 分支 `feat/exploration-step-feedback-190`，核对基线 `d5cf6e6`。已完成原生后台移动函数与离线验证，尚未注册到任务页。
- 下一步请用获准的录像核定每步位移、抵达容差、楼层证据和转向偏差，再在一个已验证的短段实机测试。无法确认楼层时停下。
- 调用 `step_walk.walk_segment(task, native, lease, route, segment_id, tracker, inspect, ready=ready)`。复用当前租约、后台 LiveInput、同一 WGC 捕获和已标定镜头方向的 #188 Tracker。仅传已经核实通行情况的 #388 轨迹段。
- `inspect(frame)` 从归一化画面返回 StepView，含灰度小地图裁图、经现场确认的资源与楼层。只有在画面正常更新且非战斗、加载、未知弹层或其他交互时才置 clear=True。若识别到唯一的目标交互提示，给出对应 stop_id。
- `ready()` 负责非阻塞核对本段许可、最新可行性、人工接管和未结操作。任何一项不明就返回 False。它在持键时也会执行，不能取帧、等待或运行 OCR。
- 每步 70 或 120 毫秒，返回前由原生 run / hold_keys 松键。停下后最多等待 5 秒或 60 帧，要求同一定位轮次连续两帧确认。默认总时限 45 秒、80 步，调用上限 120 秒、200 步。所有数值均为合成测试初值。
- 已修复 #821 审查指出的漏判。松键后每次确认定位，都会对照本步起点、按键方向和当前路段检查位移、行进方向、镜头转角与偏离距离。任何一项超限立即停步。合成测试覆盖回稳前异常、稳定双帧首帧异常、正常回稳与失锁等待。
- 返回 Arrival 表示到达。开箱停靠点只有在最后两帧得到一致目标提示时才随结果返回，不能当作开箱成功。未发送 F，#189 仍需重新检查画面、待核记录和新回执。
- 异常停止，不补发输入。仅在重新核实位置与路线后才可选择下一段。尚未接入自动多站巡查、绕路调度或真实游戏场景识别。
- `python -X utf8 -B -m unittest tests.test_exploration_step_walk tests.test_route_format tests.test_route_recorder tests.test_chest_open -q` 可复跑短段及相关回归。新用例含 #188 Tracker 读取程序合成的小地图，无系统按键、游戏画面、私人地图或网络服务。未装 NumPy、OpenCV 时跳过两项图像测试。
- `python -S -B -m unittest tests.test_architecture tests.test_import_cycles tests.test_architecture_entries -q` 复跑架构与冷启动检查。
