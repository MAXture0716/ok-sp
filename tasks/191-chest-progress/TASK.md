# #191 巡宝进度与中断续跑

- 来源为 #191 的本地进度与核验部分，分支 `feat/exploration-resume-191`。
- 在 `src/daily_flow/modules/exploration/chest_progress.py` 提供巡查协调器可按站调用的接口。复用原生 Route、#189 Outcome、ActionJournal 和原子写入。
- 验收涵盖多区普通箱的已确认、原已开、跳过、受阻、未达、待核验、未尝试和未支持分类。本轮确认和历史确认分开。
- 验收涵盖独立存档、重复编号、地图或路线变化、文件损坏、写入失败和中断重启。恢复先核对定位，走位次数有上限。交互待核验时禁止自动重发。
- 测试限 `tests/test_chest_progress.py` 和 `tests/test_chest_open.py` 中模块入口的隔离断言。文档见 [巡宝进度](../../docs/chest-progress.md)。
- 使用合成路线、临时存档和 #189 离线场景。无第三方数据包。保留游戏任务、传送、跨区走位、录像回放及实机验收给后续协调器接入。
