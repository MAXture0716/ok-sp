"""OK 原生一键日常入口：每次点击运行执行一轮。"""
from ok import BaseTask, og
from ok.task.exceptions import FinishedException, TaskDisabledException
from ok.ui.qt.kit import icon

from src.daily_flow.actions import ActionGateway
from src.daily_flow import battle_mode
from src.daily_flow.journal import ActionJournal
from src.daily_flow.local_profile import load_local_profiles
from src.daily_flow.modules.estate import EstateModule
from src.daily_flow.modules.detective import DetectiveModule
from src.daily_flow.modules.mail import MailModule
from src.daily_flow.modules.roam import RoamModule
from src.daily_flow.modules import combat, training_run
from src.daily_flow.modules.daily_training import DailyTraining
from src.daily_flow.modules.weekly_review_runner import WeeklyReviewModule
from src.daily_flow.orchestrator import DailyOrchestrator
from src.daily_flow.contracts import ModuleResult, ModuleStatus
from src.daily_flow.report import PENDING_ROW, RESULT_COUNTS, RESULT_PREFIX, insert_skipped, result_rows


# 弹窗或失焦后等待窗口恢复的上限（秒）。超时则停止后续自动输入。
RESUME_WAIT_SECONDS = 60


class DailyUnifiedTask(BaseTask):
    manual_daily = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = icon('scan')
        self.name = '一键日常'
        self.description = ('从大世界或主菜单开始。历练可按分类选择直达副本，选定副本并授权后，默认最高已解锁难度单倍 30 精力，'
                            '默认最多连续八场、预算上限 480 精力，可选双倍 60，可设预留精力。运行开始时显示本轮预计最多消耗。')
        self.default_config.update({
            '城市地产': True,
            '邮件': True,
        })
        training_run.configure(self, daily=True)
        from src.daily_flow.modules.weekly_review import DUNGEONS
        self.default_config.update({
            '重案回顾（每周）': False,
            '重案回顾副本': DUNGEONS[0],
            '重案回顾阶段': '最高已解锁',
            '周本自动一键装配': False,
        })
        self.config_type.update({
            '重案回顾副本': {'type': 'drop_down', 'options': list(DUNGEONS)},
            '重案回顾阶段': {'type': 'drop_down', 'options': ['最高已解锁', '一阶', '二阶', '三阶', '四阶', '五阶', '六阶']},
        })
        self.default_config.update({
            combat.ATTACK: True,
            combat.OPTIONAL['parry']: False,
            combat.OPTIONAL['dodge']: False,
            '城中漫游/足迹': True,
            '侦探行令': False,
            '保存执行报告': True,
            '总超时（秒）': 600,
        })
        self.config_type['总超时（秒）'] = {'min': 60, 'max': 3600}
        if hasattr(self, 'config_description'):
            self.config_description[combat.ATTACK] = '仅在本轮主动选择并授权历练时生效。'
            self.config_description[combat.OPTIONAL['dodge']] = combat.DODGE_DESCRIPTION
            self.config_description['重案回顾（每周）'] = '每日刷体力前先检查周本的本周可收取奖励次数；用尽时跳过并记到本周结束。'
            self.config_description['重案回顾副本'] = '选择每周要刷的重案回顾副本；使用当前大世界编队。'
            self.config_description['重案回顾阶段'] = '选择要挑战的阶段；最高已解锁需要进入副本后确认。'
            self.config_description['周本自动一键装配'] = '默认不改反应釜。此项目前尚未适配：开启时周本会拒绝执行，不会点击「一键装配」。'

    def build_modules(self):
        try:
            profiles = load_local_profiles()
        except ValueError as error:
            self.log_warning(f'本地配置无效，邮件、漫游和行令不运行：{error}', screenshot=False)
            profiles = {}
        config = getattr(self, 'config', None) or self.default_config
        self.info_set(training_run.ESTIMATE, training_run.estimate(config, daily=True).text())
        target = training_run.training_options.selected(config, daily=True)
        weekly = config.get('重案回顾（每周）') is True
        self._build_skips = []
        if target != training_run.OFF and (target not in training_run.TARGETS or not training_run.authorized(self)):
            reason = ('跳过重案回顾，尚未适配编队' if target == '永恒与瞬息'
                      else '已跳过，请选择分类和副本，并允许消耗精力领奖')
            self.info_set('历练', reason)
            title = f'历练 · {target}' if target in training_run.TARGETS else '历练'
            self._build_skips.append(ModuleResult(DailyTraining.module_id, ModuleStatus.NOT_AUTHORIZED,
                                                  title, DailyTraining.evidence_level,
                                                  note=reason.removeprefix('已跳过，')))
            target = training_run.OFF
        return [
            EstateModule(),
            MailModule(profiles.get('mail')),
            *([WeeklyReviewModule()] if weekly else []),
            *([DailyTraining(target)] if target != training_run.OFF else []),
            RoamModule(profiles.get('roam')),
            DetectiveModule(profiles.get('detective')),
        ]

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
            insert_skipped(report, skipped, DailyTraining.order, orders)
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
            for key in [key for key in info if key in (RESULT_COUNTS, PENDING_ROW)
                        or str(key).startswith(RESULT_PREFIX)]:
                del info[key]

    def show_results(self, report):
        # 逐项写入任务信息，保存报告关闭或失败时也能在任务页查看。
        for key, value in result_rows(report):
            self.info_set(key, value)
