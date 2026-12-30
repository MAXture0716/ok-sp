# 旅馆事件匹配交接

- 已验证分支 `refactor/hotel-event-option-match` 的代码提交 `bf082ee83213555651cf61baa267b96a750b005d`，基线 `b6f8c86`。
- `match_event` 和 `choose_event_option` 共用 `_match_option`，各自维护本轮已匹配的选项。
- 离线通过事件策略 15 项、旅馆流程 165 项、队长偏好 1 项，以及架构、循环导入和冷启动 19 项。
- 未提供外部事件资料，未核对原始表格或实机画面。
