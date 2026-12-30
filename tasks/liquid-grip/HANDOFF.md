# 液银抓取核验（#800）

## 边界

- `liquid_grip.read(frame, ocr)` 只读「校准故障灯具」串联阶段的任务栏和两组互斥的操作提示，使用原生本地 OCR。归一化画面为 1920×1080。
- `grab(task, gateway, lease, native, *, target_id, identify, check)` 仅支持原生后台驱动。调用方提供独占租约、本地点位标识、现场许可检查和独立的唯一目标识别。后者要同时确认位置、目标、无遮挡及握持后与原目标的关系。阳台上看着树篱也有「抓取」，仅凭操作提示绝不能绑定目标。
- 连续两帧、网关检查和记录落盘后的按下前新帧都必须通过。调用方许可检查如有等待，等完再识别并核对动作时限。持键期间只做非阻塞检查。使用已有后台鼠标控制器及持键回收，抓取一次。松键后另外核对两帧。发送异常、丢帧、暂停、被接管或同目标证据不齐时保留待核验，禁止重复左击。第二次左击可能投掷。
- `journal_parse.record_kind` 只增列 `exploration / grip-<id> / prism_ready / left`。中断提示要求核实原光釜和握持栏，提醒不要重复左击。与 #819 的转盘规则无交集，合并时保留双方分支和测试。
- 交付可调用模块，未注册自动任务。未实现通用光釜定位、搬运、放置、通电、解谜完成或奖励核对。无远程服务和新依赖。

## 验证

- Windows，原生依赖环境离线回放本机 16 张完整游戏画面，默认 OCR 识别 4 张普通操作栏和 12 张握持栏。包括同一段操作的相邻帧，不能据此推算泛化准确率。截图、坐标标定和个人记录留在本机。
- 单独的本机后台程序实机测试了调查、抓取、松键后握持、短程搬运、放下和钩索登台。短按未抓起，离开挑战区域会失去握持，均不算完成。实机使用另一套后台驱动，尚未用本 PR 的原生驱动实机输入，固定持键时长待校准。
- `python -B -X utf8 -m unittest tests.test_liquid_grip tests.test_journal_parse tests.test_pending_records -q` 运行 170 项，169 项通过，Windows 跳过 1 项 POSIX 权限测试。子进程启用 UTF-8。包含原生网关、临时目录记录、模拟输入设备和合成 OCR 结果。
- `python -B -X utf8 -S -m unittest tests.test_architecture tests.test_import_cycles tests.test_architecture_entries -q` 通过 19 项。
