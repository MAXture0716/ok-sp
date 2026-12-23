"""OK 原生手动入口：单独执行一次重案回顾（每周）。"""
from ok import BaseTask
from ok.ui.qt.kit import icon

from src import task_settings, weekly_ledger_ui
from src.daily_flow.modules import training_run, weekly_review, weekly_review_runner
from src.daily_flow.modules.weekly_review_runner import WeeklyReviewModule
from src.tasks.DailyUnifiedTask import TIMEOUT, DailyUnifiedTask


class WeeklyReviewTask(DailyUnifiedTask):
    """复用一键日常的窗口/超时/异常收尾，只执行周本模块。"""

    def __init__(self, *args, **kwargs):
        BaseTask.__init__(self, *args, **kwargs)
        self.icon = icon('scan')
        self.name = '自动重案回顾'
        self.description = '从大世界或主菜单开始，检查并挑战重案回顾；开启领奖开关才消耗精力；按住 F10 停止。'
        self.instructions = ('从大世界或主菜单开始，进入重案回顾并挑战所选阶段。次数用尽时跳过；'
                             '领取默认关闭，开启「允许消耗精力领奖」后才会消耗精力领奖。'
                             '窗口失焦、遮挡、手动操作或按住 F10 时停止并松开按键。')
        self.default_config.update({
            weekly_review_runner.DUNGEON_KEY: weekly_review.DUNGEONS[0],
            weekly_review_runner.STAGE_KEY: weekly_review_runner.STAGE,
            training_run.ALLOW: False,
            '保存执行报告': True,
            TIMEOUT: 600,
        })
        self.config_type.update({
            weekly_review_runner.DUNGEON_KEY: {'type': 'drop_down', 'options': list(weekly_review.DUNGEONS)},
            weekly_review_runner.STAGE_KEY: {
                'type': 'drop_down', 'options': [weekly_review_runner.STAGE, *weekly_review_runner.STAGE_NAMES]},
            TIMEOUT: {'min': 60, 'max': 3600},
            weekly_review.LEDGER_UI_KEY: {'type': 'button', 'buttons': weekly_ledger_ui.ledger_buttons()},
        })
        task_settings.arrange(
            self,
            [weekly_review_runner.DUNGEON_KEY, weekly_review_runner.STAGE_KEY, training_run.ALLOW],
            ['保存执行报告', TIMEOUT, weekly_review.LEDGER_UI_KEY],
            descriptions={
                weekly_review_runner.DUNGEON_KEY: '选择每周要刷的重案回顾副本；使用当前大世界编队。',
                weekly_review_runner.STAGE_KEY: '选择要挑战的阶段；最高已解锁需要进入副本后确认。',
                training_run.ALLOW: '关闭时只检查、不进入也不领奖；开启才允许消耗精力领取周本奖励。',
                weekly_review.LEDGER_UI_KEY: '查看或清除本机本周的周本耗尽缓存；清除后会重新向游戏确认次数。',
            },
            tips={training_run.ALLOW: '周本领奖同样受总超时与失焦保护；结果不明时会保留待核验记录。'},
        )

    def build_modules(self):
        self._build_skips = []
        return [WeeklyReviewModule()]
