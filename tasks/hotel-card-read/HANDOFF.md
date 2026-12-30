# 旅馆选卡交接

- `perf/hotel-read-card-titles-once` 已基于 `a598119` 完成离线验证，待合并审查。
- `hotel_cards.buff_group` 复用本次读取的三张标题。新卡可区分牌组，刷新仍须严格命中。
- `test_hotel_buff_visibility` 检查混合别名与新卡只读一次。`test_hotel_flow` 按画面提供首组未收录卡的模拟数据。
- 旅馆测试 681 项、架构与入口测试 19 项通过。另对照旧规则检查 3993 组标题与种类组合，结果一致。
- 原有 `ocr.keep` 已复用区域文字。本次验证卡名读取次数，未测实机耗时或游戏输入。
