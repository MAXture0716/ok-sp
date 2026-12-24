"""独立「自动历练」：与一键日常共用设置布局；新计划执行器接入前只保存配置与试算。"""
from src.daily_flow.actions import acquire_window_lease
from src.daily_flow.journal import ActionJournal
from src.daily_flow import consumption_plan as consumption
from src.daily_flow.modules import training_queue, training_run, combat
from src import task_settings
from src.daily_flow import stop_outcome
from src.tasks.CombatTask import TIMEOUT, CombatTask


class TrainingTask(CombatTask):
    evidence = ((training_run.EFFECTIVE, '有效场数'), ('历练导航', '最后导航状态'), ('历练补找', '补找'), *CombatTask.evidence)
    _receipt = None  # 仅保留旧版停止说明读取的兼容属性

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '自动历练'
        self.description = '从大世界、主菜单或历练页开始；先开启并选择精力消耗方式。按住 F10 停止。'
        self.instructions = ('从大世界、主菜单或历练页开始。先开启自动历练并选择精力消耗方式：'
                             '次数消耗：多选副本，每行分别设置预计消耗；全部消耗：只选副本，进入任务时按实际可支付的倍率逐场核验扣费，可打场次轮流平分。'
                             '新消耗计划的执行器尚未接入，当前只提供配置与试算，不会消耗精力；'
                             '窗口失焦、遮挡、手动操作或按住 F10 时停止并松开按键。')
        self.default_config.pop(combat.SINGLE, None)
        training_run.configure(self, daily=True)
        from src import consumption_ui
        consumption_ui.configure_training(self)
        self.arrange_settings()

    def arrange_settings(self):
        task_settings.arrange(
            self, [training_run.training_options.AUTO],
            [combat.ATTACK, combat.OPTIONAL['parry'], combat.OPTIONAL['dodge'], combat.LOCK_ONCE,
             '大招 Q', '技能 E', TIMEOUT],
            descriptions=combat.DESCRIPTIONS, tips=combat.TIPS)

    def migrate_config(self, raw, config):
        """旧版的场数/预算/队列授权不再沿用；升级后先关闭，等用户在新界面重新选择。"""
        notes = list(super().migrate_config(raw, config) or [])
        auto = training_run.training_options.AUTO
        was_new = auto in raw and consumption.TRAIN_MODE_KEY in raw
        removed = []
        for key in (training_run.RUNS, training_run.BUDGET, training_run.RESERVE,
                    training_queue.ENABLE, training_queue.QUEUE, training_run.ALLOW):
            if key in raw:
                raw.pop(key, None)
                removed.append(key)
            config.pop(key, None)
        if not was_new:
            dict.__setitem__(config, auto, False)
            notes.append('旧版独立历练的场数、预算与队列授权已停用；新界面默认关闭，请重新开启并选择精力消耗方式')
        elif removed:
            notes.append('已清理旧版独立历练键：' + '、'.join(removed))
        return notes

    def describe(self, outcome, info, run):
        return stop_outcome.training_result(self.name, outcome, info, run, self._receipt)

    def extra_lines(self, outcome, info, run):
        return super().extra_lines(outcome, info, run)

    def _refuse(self, reason):
        # 设置无法唯一解析或不允许消费：只写原因，不做任何输入。
        self.info_set(training_run.ESTIMATE, f'不消耗精力：{reason}')
        self.info_set(training_run.VERIFIED, '未开始')
        self.info_set(training_run.STOP, stop_outcome.shown_text(reason))
        self.show_outcome(training_run.TrainingSkip(reason), reason)

    @stop_outcome.reported
    def run(self):
        self._receipt = None
        self.check_exit_policy()
        journal = ActionJournal()
        with acquire_window_lease() as lease:
            self.note_start(journal)
            journal.assert_clear()
            try:
                reason = self._prototype_stop_reason(self.config)
                self._refuse(reason)
            except Exception as error:
                # 保护现有停止报告约定：本入口绝不会因为配置被绕过而落入旧执行器。
                self._refuse(str(error) or type(error).__name__)
                raise

    @staticmethod
    def _prototype_stop_reason(config):
        if config.get(training_run.training_options.AUTO) is not True:
            return '未开启自动历练；未选择不会执行，未发送任何输入。'
        mode = config.get(consumption.TRAIN_MODE_KEY, consumption.MODE_NONE)
        if mode not in (consumption.MODE_COUNT, consumption.MODE_ALL):
            return '未选择精力消耗方式；未选择不会自动历练。'
        return consumption.execution_reason_for_training(config)
