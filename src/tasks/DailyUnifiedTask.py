"""OK 原生一键日常入口：每次点击运行执行一轮。"""
from ok import og
from src.tasks.BaseSPTask import BaseSPTask
from ok.task.exceptions import FinishedException, TaskDisabledException
from ok.ui.qt.kit import icon

from src.daily_flow.actions import ActionGateway
from src.daily_flow import battle_mode, daily_order
from src.daily_flow import consumption_plan as consumption
from src.daily_flow.journal import ActionJournal
from src.daily_flow.local_profile import load_local_profiles
from src.daily_flow.modules.estate import EstateModule
from src.daily_flow.modules.detective import DetectiveModule
from src.daily_flow.modules import estate_assist
from src.daily_flow.modules.mail import MailModule
from src.daily_flow.modules.roam import RoamModule
from src import task_settings, weekly_ledger_ui
from src.daily_flow.modules import (combat, energy_refill, gift, gift_plan, training_run, weekly_plan_runner, weekly_review,
                                    weekly_review_runner)
from src.daily_flow.modules.daily_training import DailyTraining, DailyTrainingAll, DailyTrainingCount
from src.daily_flow.orchestrator import DailyOrchestrator
from src.daily_flow.contracts import ModuleResult, ModuleStatus
from src.daily_flow.report import (HEADLINE, PENDING_ROW, RESULT_COUNTS, RESULT_PREFIX, insert_skipped, report_failure,
                                   result_rows)


# 弹窗或失焦后等待窗口恢复的上限（秒）。超时则停止后续自动输入。
RESUME_WAIT_SECONDS = 60
TIMEOUT = '总超时（秒）'
COMBAT_SECTION = '自动战斗'
WEEKLY_TOGGLE = '自动重案回顾'
COMBAT_OPTIONS = '战斗设置'


def migrate_config(raw, config):
    """迁移旧版历练设置并清理已移出界面的倍率、预算、预留键。"""
    notes = list(training_run.migrate_daily(raw, config) or [])
    if '重案回顾（每周）' in raw:
        if WEEKLY_TOGGLE not in config:
            config[WEEKLY_TOGGLE] = raw.get('重案回顾（每周）') is True
        raw.pop('重案回顾（每周）', None)
    removed = []
    # 旧版一键日常的 RATE 已删除；新版的 RATE 是我们的「领取倍率」，不能删。
    new_consumption = consumption.TRAIN_MODE_KEY in raw
    for key in (training_run.RATE, training_run.BUDGET, training_run.RESERVE):
        if key == training_run.RATE and new_consumption:
            continue
        if key in raw:
            raw.pop(key, None)
            removed.append(key)
        config.pop(key, None)
    if removed:
        notes.append('已移除旧版' + '、'.join(f'「{key}」' for key in removed) + '，历练改为按实际余额自动选择倍率')
    if training_run.ALLOW in config:
        # 旧周本领奖开关已并入「周本精力消耗」，保留键但不再作为授权。
        config[training_run.ALLOW] = False
    notes += consumption.migrate_plan_keys(raw, config)
    return notes


class DailyUnifiedTask(BaseSPTask):
    manual_daily = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = icon('scan')
        self.name = '一键日常'
        self.description = '从大世界或主菜单开始。开启自动历练后按配置消耗精力。按住 F10 停止。'
        self.instructions = ('从大世界或主菜单开始，依次处理城市地产、地产协助、邮件、历练、每日送礼、城中漫游/足迹和侦探行令。'
                             '地产协助默认关闭；开启后领取完成的协助，让原来的人接着去，再给空着的地产派角色，不花东西。'
                             '每日送礼默认关闭；开启后给同伴送他喜欢的礼物，不够时用古董币买，可以关掉购买或限制花费。'
                             '历练默认关闭；开启后还须明确选择精力消耗方式，未选择不会执行。'
                             '次数消耗：多选副本，每行分别设置预计消耗，按所选倍率逐场执行并核验扣费。'
                             '全部消耗：只选副本，进入任务时按当时实际精力逐场核对倍率与扣费，可打场次轮流平分。'
                             '两种方式都在余额不足、次数耗尽或结果不明时停止；窗口失焦、遮挡、手动操作或按住 F10 时停止并松开按键。')
        self.default_config.update({
            '城市地产': True,
            estate_assist.ENABLED: False,
            '邮件': True,
        })
        training_run.configure(self, daily=True)
        # 新消耗计划 UI 不再展示旧「允许消耗精力领奖」：日常的消费授权由
        # consumption_plan.training_plan 的开关/预算/清单决定；旧键在 migrate_config 里强制为 False。
        for key in (training_run.ALLOW, training_run.BUDGET, training_run.RESERVE, training_run.RUNS):
            self.default_config.pop(key, None)
            self.config_type.pop(key, None)
            if hasattr(self, 'config_description'):
                self.config_description.pop(key, None)
            if hasattr(self, 'config_tooltip'):
                self.config_tooltip.pop(key, None)
        from src import consumption_ui
        consumption_ui.configure_training(self)
        # 次数消耗按计划场数逐场执行；余额不足时仍可按既有「体力药上限」用稳定剂补能（0＝不用）。
        # 全部消耗按全部可支付精力执行，不补能。
        count_controls = self.config_type[consumption.TRAIN_MODE_KEY]['sub_configs'][consumption.MODE_COUNT]
        if energy_refill.LIMIT not in count_controls:
            count_controls.insert(count_controls.index(consumption.RATE_KEY) + 1, energy_refill.LIMIT)
        self.default_config[energy_refill.LIMIT] = 0
        self.config_type[energy_refill.LIMIT] = {'min': 0, 'max': energy_refill.LIMIT_MAX}
        if hasattr(self, 'config_description'):  # OK BaseTask 有；最小测试替身可省略
            self.config_description[energy_refill.LIMIT] = '次数消耗用稳定剂补到计划场数，0 不用；一瓶 60 精力。'
        consumption_ui.configure_weekly(self)
        self.default_config.update({
            COMBAT_SECTION: True,
            WEEKLY_TOGGLE: False,
            COMBAT_OPTIONS: True,
            combat.ATTACK: True,
            combat.OPTIONAL['parry']: True,
            combat.OPTIONAL['dodge']: True,
            combat.FINISH: False,
            '城中漫游/足迹': True,
            '侦探行令': True,
            **gift_plan.DEFAULTS,
            '保存执行报告': True,
            TIMEOUT: 600,
            weekly_review_runner.STAGE_KEY: weekly_review_runner.STAGE,
            weekly_review_runner.ASSEMBLE_KEY: False,
            daily_order.KEY: [],
        })
        self.config_type[TIMEOUT] = {'min': 60, 'max': 3600}
        self.config_type.update(gift_plan.CONFIG_TYPE)
        self.config_type[COMBAT_SECTION] = {
            'sub_configs': {True: [WEEKLY_TOGGLE, training_run.training_options.AUTO, COMBAT_OPTIONS]},
        }
        self.config_type[COMBAT_OPTIONS] = {
            'sub_configs': {True: [combat.ATTACK, combat.OPTIONAL['parry'], combat.OPTIONAL['dodge'], combat.FINISH]},
        }
        self.config_type[WEEKLY_TOGGLE] = {
            'sub_configs': {True: [consumption.WEEK_MODE_KEY,
                                    weekly_review_runner.STAGE_KEY, weekly_review_runner.ASSEMBLE_KEY]},
        }
        self.config_type[weekly_review.LEDGER_UI_KEY] = {
            'type': 'button', 'buttons': weekly_ledger_ui.ledger_buttons()}
        self.config_type[weekly_review_runner.STAGE_KEY] = {
            'type': 'drop_down', 'options': [weekly_review_runner.STAGE, *weekly_review_runner.STAGE_NAMES]}
        task_settings.arrange(
            self, ['城市地产', estate_assist.ENABLED, '邮件', COMBAT_SECTION, '城中漫游/足迹', '侦探行令', gift_plan.ENABLED],
            ['保存执行报告', TIMEOUT, weekly_review.LEDGER_UI_KEY],
            descriptions={
                COMBAT_SECTION: '统一控制历练、重案回顾和战斗选项；关闭时跳过这些项目。',
                training_run.training_options.AUTO: '开启后选择目标与消耗方式；未选择不会执行。',
                WEEKLY_TOGGLE: '开启后自动处理重案回顾每周奖励。',
                COMBAT_OPTIONS: '展开后可调整战斗中的按键行为。',
                weekly_review_runner.STAGE_KEY: '选择要挑战的阶段；最高已解锁需要进入副本后确认。',
                weekly_review_runner.ASSEMBLE_KEY: '默认不改反应釜。尚未适配，开启时周本会拒绝执行。',
                weekly_review.LEDGER_UI_KEY: '查看或清除本机本周的周本耗尽缓存；清除后会重新向游戏确认次数。',
                **combat.DESCRIPTIONS,
                **estate_assist.DESCRIPTIONS,
                **gift_plan.DESCRIPTIONS,
                combat.ATTACK: '仅在本轮开启并授权的战斗中生效。',
            },
            tips={**combat.TIPS, COMBAT_SECTION: '关闭时本轮不运行自动历练和自动重案回顾。',
                  COMBAT_OPTIONS: '分组开关，仅影响下面三项是否显示；实际行为由三个子开关决定。'})

    def load_config(self):
        # 迁移出错时关闭消费授权，等用户重新确认。
        task_settings.load(self, super().load_config, migrate_config,
                           {training_run.training_options.AUTO: False, training_run.ALLOW: False})

    def build_modules(self):
        try:
            profiles = load_local_profiles()
        except ValueError as error:
            self.log_warning(f'本地配置无效，邮件、漫游和行令不运行：{error}', screenshot=False)
            profiles = {}
        config = getattr(self, 'config', None) or self.default_config
        self.info_set(training_run.ESTIMATE, training_run.estimate(config, daily=True).text())
        combat_enabled = config.get(COMBAT_SECTION, True) is True
        options = training_run.training_options
        mode = config.get(consumption.TRAIN_MODE_KEY, consumption.MODE_NONE)
        target = training_run.OFF
        weekly_enabled = combat_enabled and config.get(WEEKLY_TOGGLE) is True
        self._build_skips = []
        new_ui = options.AUTO in config and consumption.TRAIN_MODE_KEY in config
        if combat_enabled and config.get(options.AUTO) is True and new_ui:
            reason, title = '', '历练'
            if mode in (consumption.MODE_COUNT, consumption.MODE_ALL):
                reason = consumption.execution_reason_for_training(config)
                if mode == consumption.MODE_COUNT:
                    entries = consumption.training_count_entries_from_config(config) or ()
                    chosen = ' / '.join(name for name, _ in entries)
                    title = f'历练 · 次数消耗 · {chosen}' if chosen else '历练 · 次数消耗'
                    if not reason:
                        target = entries[0][0] if entries else training_run.OFF
                else:
                    title = '历练 · 全部消耗'
                    if not reason:
                        target = consumption.training_all_targets_from_config(config)[0]
            else:
                reason = '未选择精力消耗方式；未选择不会自动历练。'
            if reason:
                self.info_set(title if title != '历练' else '历练', reason)
                self._build_skips.append(ModuleResult(DailyTraining.module_id, ModuleStatus.NOT_AUTHORIZED,
                                                      title, DailyTraining.evidence_level, note=reason))
                target = training_run.OFF
        elif combat_enabled and not new_ui and config.get(options.AUTO, True) is True:
            # 纯旧字典没有新开关时保留单目标实现供旧调用测试；正式界面始终显式带新开关。
            target = options.selected(config, daily=True)
            if target != training_run.OFF and (target not in training_run.TARGETS or not training_run.authorized(self)):
                reason = ('跳过重案回顾，尚未适配编队' if target == '永恒与瞬息'
                          else '已跳过，请选择分类和副本')
                self._build_skips.append(ModuleResult(DailyTraining.module_id, ModuleStatus.NOT_AUTHORIZED,
                                                      f'历练 · {target}' if target in training_run.TARGETS else '历练',
                                                      DailyTraining.evidence_level, note=reason.removeprefix('已跳过，')))
                target = training_run.OFF
        weekly_reason = consumption.execution_reason_for_weekly(config) if weekly_enabled else None
        if weekly_reason:
            self.info_set('重案回顾（每周）', weekly_reason)
            self._build_skips.append(ModuleResult(weekly_review_runner.WeeklyReviewModule.module_id,
                                                  ModuleStatus.NOT_AUTHORIZED, '重案回顾（每周）',
                                                  weekly_review_runner.WeeklyReviewModule.evidence_level,
                                                  note=weekly_reason))
        return daily_order.apply([
            EstateModule(),
            estate_assist.EstateAssistModule(),
            MailModule(profiles.get('mail')),
            *([weekly_plan_runner.WeeklyPlanModule(consumption.weekly_plan(config).allocations)]
              if weekly_enabled and not weekly_reason else []),
            *(self._training_modules(config, mode, new_ui, combat_enabled, target, options)),
            gift.GiftModule(),  # 足迹里有「向任意角色送出1份礼物」，先送再领
            RoamModule(profiles.get('roam')),
            DetectiveModule(profiles.get('detective')),
        ], config)

    def _training_modules(self, config, mode, new_ui, combat_enabled, target, options):
        if not (new_ui and combat_enabled and config.get(options.AUTO) is True and target != training_run.OFF):
            return [DailyTraining(target)] if target != training_run.OFF else []
        if mode == consumption.MODE_COUNT:
            entries = consumption.training_count_entries_from_config(config) or ()
            return [DailyTrainingCount(config.get(consumption.RATE_KEY, consumption.RATE_AUTO), entries)]
        if mode == consumption.MODE_ALL:
            return [DailyTrainingAll(consumption.training_all_targets_from_config(config))]
        return []

    def check_exit_policy(self):
        if self.executor.exit_event.is_set():
            raise FinishedException()
        if (getattr(self, 'exit_after_task', False) or getattr(self.executor, 'exit_after_task', False)
                or getattr(self, 'config', {}).get('Exit After Task')):
            self.log_warning('一键日常不允许完成后退出游戏，请先关闭该设置。', screenshot=False)
            raise TaskDisabledException()
        gateway = getattr(self, '_training_gateway', None)
        if gateway is not None and gateway.expired():
            raise RuntimeError('一键日常总超时，停止历练')

    def check_runtime(self):
        self.check_exit_policy()
        self.executor.check_enabled()

    def prepare_daily(self, lease, journal):
        self._daily_simple_confirmed = False
        if not battle_mode.available():
            self.info_set('操作模式', '缺少设置模板，未切换')
            return
        self.check_runtime()
        journal.assert_clear()
        native = self.executor.interaction.foreground_input()
        try:
            battle_mode.ensure_simple(self, native, lease, journal)
            self._daily_simple_confirmed = True
        finally:
            if native in native.hwnd_window.visible_monitors:
                native.hwnd_window.visible_monitors.remove(native)

    def recover_daily(self, next_module, lease, gateway):
        # 不按键。用下一项的原生识别器确认入口；有待核验记录时不试图恢复。
        from src.daily_flow.modules.pc_ui import ENTRY
        from src.daily_flow.modules.reward_ui import HOME, MENU, PC, NativeReader, NativeRewardDriver, Profile
        self.check_runtime()
        gateway.journal.assert_clear()
        mode = getattr(next_module, 'mode', 'roam')
        if mode not in ENTRY:
            return None
        native = self.executor.interaction.foreground_input()
        try:
            driver = NativeRewardDriver(native, self, lease, gateway, allowed_actions=())
            read = NativeReader(self, driver, Profile(execution_scope=PC), mode)
            previous = None
            # 首轮加三轮只读复核，保留同一窗口和独立新帧检查。
            from src.daily_flow.window_retry import INTERRUPTIONS
            for index in range(24):
                if INTERRUPTIONS.hard_stop is not None or INTERRUPTIONS.blocked is not None:
                    return None
                if index and index % 6 == 0:
                    self.info_set('返回复核', f'{index // 6}/3')
                gateway.journal.assert_clear()
                if gateway.expired():
                    return None
                view = read()
                confirmed = ('home' if view.page == HOME else 'menu' if
                             view.page == MENU and getattr(next_module, 'supports_menu', False)
                             and view.target(ENTRY[mode]) is not None else None)
                if confirmed and previous == view:
                    return confirmed
                previous = view if confirmed else None
                self.sleep(.15)
            return None
        finally:
            monitors = native.hwnd_window.visible_monitors
            if native in monitors:
                monitors.remove(native)

    def wait_window_ready(self, lease, gateway):
        """弹窗或失焦后只读等待：不切前台、不发送输入。窗口连续 2 秒可用才继续。"""
        from time import monotonic
        from src.estate_live import window_ready
        from src.daily_flow.window_retry import wait_until_ready

        def check():
            self.check_runtime()
            lease.assert_valid()
            if gateway.journal.has_pending() or gateway.expired():
                raise RuntimeError('有待核验记录或已超时，不再等待')

        try:
            return wait_until_ready(window_ready, check=check, sleep=self.sleep, clock=monotonic,
                                    timeout=RESUME_WAIT_SECONDS)
        except RuntimeError as error:
            self.info_set('窗口打断', f'停止等待：{error}')
            return False

    def run(self):
        config = dict(getattr(self, 'config', None) or self.default_config)
        # 一次性手动任务。显式禁用始终优先，旧设置无需迁移。
        config.setdefault('自动执行授权', True)
        config.setdefault('侦探行令', False)
        config.setdefault(gift_plan.ENABLED, False)
        config.setdefault(estate_assist.ENABLED, False)
        self.check_runtime()
        self._daily_simple_confirmed = False
        journal = ActionJournal()
        gateway = ActionGateway(self, journal)
        self.clear_results()
        modules = self.build_modules()
        orchestrator = DailyOrchestrator(
            self, modules, gateway, config=config,
            propagate_exceptions=(FinishedException, TaskDisabledException))
        report = orchestrator.run()
        orders = {module.module_id: getattr(module, 'order', 0) for module in modules}
        for skipped in getattr(self, '_build_skips', ()):
            order = daily_order.place(training_run.training_options.AUTO, config, DailyTraining.order)
            insert_skipped(report, skipped, order, orders)
        self.show_results(report)
        try:
            if config.get('保存执行报告', True):
                try:
                    path = report.save()
                    self.info_set('执行报告', str(path))
                except OSError as error:
                    report.notes.append(f'报告保存失败：{type(error).__name__}')
                    self.log_warning(f'执行报告写入失败：{type(error).__name__}', screenshot=False)
        finally:
            self.info_set('任务结果', report.summary())
            og.my_app.ready.emit(None, report.to_observation())

    def clear_results(self):
        """去掉上一轮的逐项结果，避免本轮未出现的项目残留。"""
        info = getattr(self, 'info', None)
        if isinstance(info, dict):
            for key in [key for key in info if key in (HEADLINE, RESULT_COUNTS, PENDING_ROW, *estate_assist.RESULTS)
                        or str(key).startswith(RESULT_PREFIX)]:
                del info[key]
        daily_order.forget(self)

    def show_results(self, report):
        # 逐项写入任务信息，保存报告关闭或失败时也能在任务页查看。
        try:
            line = report_failure(report).headline()
        except Exception as error:  # 说明出错时退回原来的摘要，照常显示、保存和弹出结果
            line = report.summary()
            self.log_warning(f'结论未能生成：{type(error).__name__}', screenshot=False)
        self.info_set(HEADLINE, line)
        for key, value in result_rows(report):
            self.info_set(key, value)
