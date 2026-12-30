# 共用旅馆卡片评分表

在 `src/daily_flow/modules/hotel_strategy.py` 中让选卡与刷新共用三类卡的评分函数表。
分别保留两处的候选校验和回退规则。用离线测试确认异常卡种仍会被拒绝刷新。
