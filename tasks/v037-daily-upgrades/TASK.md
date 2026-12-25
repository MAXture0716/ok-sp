# v0.0.37 日常能力接入

- 需求方：用户（本地维护委托）
- 任务卡：无；本机任务，后续按需在 PR 关联
- 目标：先对比旧 fork 新增与官方 v0.0.37 的差别，只把官方没有的日常能力接入，并保留官方已有功能：
  消耗计划与内嵌设置 UI（次数消耗/全部消耗/自动重案回顾）、独立重案回顾入口、重案回顾阶段执行与耗尽记录、
  历练星芒领奖/自动倍率/次数消耗执行器，以及旧 fork 相对 v0.0.36 新增的识别与安全补强。
- 分支：`feat/v037-daily-merged`（fork `MAXture0716/ok-sp`），基于官方 `v0.0.37`（`24b5b1e`），先合并 `origin/main` `3c317eb`，再同步后续 `origin/main` `672321b`（#324/#326/#333，仅旅馆文件）。PR #341 已关闭（未实机即提交，且维护者要求拆分为单功能 PR）；现分支仅本地保留，不再推送。
- 执行者：lead（主智能体）；子代理 weekly-port、logic-ui、v037-audit、test-reconcile 曾并行分工。
- 文件边界：新增/修改 `src/consumption_ui.py`、`src/weekly_ledger_ui.py`、`src/daily_flow/consumption_plan.py`、`weekly_plan_runner.py`、`weekly_review.py`、`weekly_review_runner.py`、`training_reward_star.py`；在 v0.0.37 上增量修改 `training_run.py`、`daily_training.py`、`energy_refill.py`、`training_nav.py`、`training_return.py`、`training_vision.py`、`estate_live.py`、`task_settings.py`、`DailyUnifiedTask.py`、`config.py`、`failure.py`、`orchestrator.py`；注册 `WeeklyReviewTask.py`；相应 `tests/` 与任务笔记。
- 约束与不做的事：保留上游 v0.0.37 的训练 approach/search/reward/retry、旅馆/刷狼人/打轴/地产协助等全部已有逻辑；不复制未授权代码或素材；不提交整帧截图、日志、账号或配置；不改发布元数据；转向灵敏度/动态校准问题用户决定本轮先不管；未做真实游戏实机验证前不宣称到账成功。
- 已有资料与缺口：旧 fork `feat/v036-daily-upgrades` 及 backup；v0.0.37 官方发布源码；本地合成/离屏环境；2026-12-25 首次/二次实机日志与首跑地产待核验归档记录。缺口：真实 v0.0.37 下新能力（历练全部消耗与星芒领奖、周本自动、上游日常模块）仍未取得到账/完成证据。
- 验收标准：相对最新 main 的差异只含上述日常新增能力；上游已有功能与测试保留；离线测试通过；真实 v0.0.37 实机按用户配合验证并如实记录，成熟后再按单能力拆分 PR、征求推送同意。
- 所需证据等级：代码已实现 + 合成测试 / 离屏界面测试已具备；实机操作与到账证据进行中（仅首跑地产到账已核对归档；新能力尚未实机验证）。
- 相关笔记：`tasks/v036-daily-upgrades/`（旧基线历史，不在本分支保留）、`context/INDEX.md`、本目录 `HANDOFF.md`。
- 交付物：本目录 `TASK.md` 与 `HANDOFF.md`；fork 分支 `feat/v037-daily-merged`；上游 PR。
