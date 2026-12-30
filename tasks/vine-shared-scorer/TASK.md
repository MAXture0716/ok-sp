# 红藤推演评分复用

- 仅调整 `src/daily_flow/vine_engine/` 下的 `planner.py`、`es_play.py` 和 `rollout.py`。
- 复用已有的出牌组合评分，保留各自的决策、随机采样、成长计数和缓存范围。
- 离线对比评分与完整出牌决策，运行红藤相关测试和架构检查。
