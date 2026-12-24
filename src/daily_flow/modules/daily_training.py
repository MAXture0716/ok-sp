"""用当前日常的窗口租约、超时和待核记录执行所选历练。"""
from dataclasses import dataclass, field
from src.daily_flow import battle_mode
from src.daily_flow.actions import check_task_runtime
from src.daily_flow.contracts import EvidenceLevel, ModuleResult, ModuleStatus
from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.modules import training_nav, training_return, training_run
from src.daily_flow.modules.pc_ui import read_pc
from src.daily_flow.modules.reward_ui import HOME
from src.resolution import supported_size


def _back_in_world(task, native, lease, gateway):
    # 退出历练后可能留在沙漏旁。只读新帧，绝不补按 Esc 或 F。
    gate = FrameGate()
    stable = 0
    for _ in range(12):
        lease.assert_valid()
        check_task_runtime(task)
        gateway.journal.assert_clear()
        native.check()
        frame = gate.accept(task.next_frame(), task.executor, client_size=native.size)
        if (gateway.expired() or frame.shape[:2] != (1080, 1920)
                or not supported_size(native.size)
                or task.executor.method.hwnd_window is not native.hwnd_window
                or native.hwnd_window.hwnd != native.target):
            return False
        view = read_pc(frame, task, task.executor.feature_set, 'roam')
        stable = stable+1 if view.page == HOME else 0
        if stable >= 2:
            native.check()
            return True
        task.sleep(.12)
    return False


@dataclass
class TrainingResult(ModuleResult):
    """历练结果，另带本模块实例至今全部回执的身份（`TrainingReceipt.serial`）。

    - submitted_receipts：已提交领奖的回执序号；verified_receipts：已核验结算的回执序号。
    - 两者是累计集合，不是本次增量：窗口恢复后重进，结果会再次带上中断前的同一批回执。
    - actions / verified_actions 等于两个集合的大小。编排器 `_receipts` 按身份取并集，只计一次；
      没有这两项的普通结果仍按每次运行的计数累加。
    - 只供计数交接，不进保存报告（`as_dict` 不含）和 repr。
    """
    submitted_receipts: frozenset = field(default=frozenset(), repr=False)
    verified_receipts: frozenset = field(default=frozenset(), repr=False)


class DailyTraining:
    module_id, config_key, order = 'training', training_run.TARGET, 35
    evidence_level = EvidenceLevel.PC_TEST
    supports_menu = True  # 接受前一模块的主菜单，完成后仍需确认大世界。

    def __init__(self, target):
        self.target = target
        self.title = '历练 · '+str(target)
        self.receipt = training_run.TrainingReceipt()

    def run(self, task, lease, gateway, *, keep_menu=False):
        def result(status, note, home=False, menu=False):
            # 按回执序号去重，不用对象地址：地址在旧回执释放后可能被新回执复用。
            rounds = {r.serial: r for r in self.receipt.rounds}
            submitted = frozenset(key for key, r in rounds.items() if r.submitted)
            verified = frozenset(key for key, r in rounds.items() if r.verified)
            return TrainingResult(self.module_id, status, self.title, self.evidence_level,
                                  actions=len(submitted), verified_actions=len(verified),
                                  returned_home=home, returned_menu=menu, note=note,
                                  submitted_receipts=submitted, verified_receipts=verified)

        lease.assert_valid()
        gateway.journal.assert_clear()
        if (self.target not in training_run.TARGETS
                or training_run.training_options.selected(task.config, daily=True) != self.target
                or not training_run.authorized(task)):
            return result(ModuleStatus.NOT_AUTHORIZED, '历练目标或精力授权未确认')
        if self.receipt.submitted or gateway.expired():
            return result(ModuleStatus.FAILED, '本轮已提交或已超时，停止历练')
        simple = getattr(task, '_daily_simple_confirmed', False)
        preparation_error = None
        if not simple and battle_mode.available():
            prepare = getattr(task, 'prepare_daily', None)
            try:
                if not callable(prepare):
                    return result(ModuleStatus.NOT_AUTHORIZED, '缺少简化模式准备入口')
                task._training_gateway = gateway
                prepare(lease, gateway.journal)
                simple = getattr(task, '_daily_simple_confirmed', False)
            except RuntimeError as error:
                preparation_error = str(error)
            finally:
                task._training_gateway = None
        native = task.executor.interaction.foreground_input()
        task._training_gateway = gateway
        try:
            if preparation_error is not None:
                if gateway.journal.has_pending():
                    return result(ModuleStatus.UNCERTAIN, '操作模式检查后有待核验记录')
                return result(ModuleStatus.FAILED, f'操作模式检查失败：{preparation_error}',
                              home=_back_in_world(task, native, lease, gateway))
            try:
                if not simple:
                    raise training_run.TrainingSkip('缺少简化模式模板')
                message = training_run.run_training(task, native, lease, gateway.journal,
                                                    prepare=training_nav.prepare, target=self.target,
                                                    receipt=self.receipt, direct_only=True, auto_rate=True)
            except training_run.TrainingSkip as error:
                if gateway.journal.has_pending() or self.receipt.submitted:
                    return result(ModuleStatus.UNCERTAIN, '已有待核验操作，未执行返回')
                if self.receipt.entered:
                    return result(ModuleStatus.FAILED, '已进入历练，未执行自动返回')
                page = training_return.back(task, native, lease, gateway, self.target,
                                            keep_menu=keep_menu, home_only=not simple)
                if page not in ('world', 'menu'):
                    return result(ModuleStatus.NOT_RETURNED, f'{error}，未确认返回，停止后续日常')
                return result(ModuleStatus.SKIPPED_NO_WORK, f'已跳过历练，{error}',
                              home=page == 'world', menu=page == 'menu')
            rounds = self.receipt.rounds
            if gateway.journal.has_pending() or any(r.submitted and not r.verified for r in rounds):
                return result(ModuleStatus.UNCERTAIN, '历练领取结果不明，未重试')
            if not (self.receipt.verified and self.receipt.exited) or any(
                    r.entered and not (r.verified and r.exited) for r in rounds):
                return result(ModuleStatus.UNCONFIRMED, message)
            if not _back_in_world(task, native, lease, gateway):
                return result(ModuleStatus.NOT_RETURNED, '已核对结算，未确认回到大世界')
            completed = sum(r.verified and r.exited for r in rounds)
            # 预算、预计余额或预留不足而停止属于正常结束；其他原因少于计划场数仍记为部分完成。
            if completed < self.receipt.planned_runs and not self.receipt.limit_reached:
                return result(ModuleStatus.PARTIAL,
                              f'已核验 {completed}/{self.receipt.planned_runs} 场；{message}', True)
            return result(ModuleStatus.COMPLETED, message, True)
        except RuntimeError as error:
            task.info_set('历练停止', f'{type(error).__name__}: {error}')
            if gateway.journal.has_pending():
                return result(ModuleStatus.UNCERTAIN, '历练领取结果不明，已保留待核记录')
            return result(ModuleStatus.FAILED, str(error))
        finally:
            task._training_gateway = None
            monitors = native.hwnd_window.visible_monitors
            if native in monitors:
                monitors.remove(native)


class DailyTrainingAll:
    """一键日常「全部消耗」：按实际倍率逐场扣费直到不足30，场次轮转平分给多副本。"""
    module_id, config_key, order = 'training', training_run.TARGET, 35
    evidence_level = EvidenceLevel.PC_TEST
    supports_menu = True

    def __init__(self, targets):
        self.targets = tuple(targets)
        self.title = '历练 · 全部消耗 · ' + ' / '.join(self.targets)
        self.receipts = []

    def run(self, task, lease, gateway, *, keep_menu=False):
        def result(status, note, home=False, menu=False):
            rounds = {r.serial: r for receipt in self.receipts for r in [receipt, *receipt.later_rounds]}
            submitted = frozenset(key for key, r in rounds.items() if r.submitted)
            verified = frozenset(key for key, r in rounds.items() if r.verified)
            return TrainingResult(self.module_id, status, self.title, self.evidence_level,
                                  actions=len(submitted), verified_actions=len(verified),
                                  returned_home=home, returned_menu=menu, note=note,
                                  submitted_receipts=submitted, verified_receipts=verified)

        from src.daily_flow import consumption_plan as consumption
        lease.assert_valid()
        gateway.journal.assert_clear()
        plan = consumption.training_plan(task.config)
        if (not plan.ok or task.config.get(consumption.TRAIN_MODE_KEY) != consumption.MODE_ALL
                or not self.targets or not training_run.authorized(task)):
            return result(ModuleStatus.NOT_AUTHORIZED, '历练全部消耗清单或精力授权未确认')
        if any(r.submitted for receipt in self.receipts for r in [receipt, *receipt.later_rounds]) or gateway.expired():
            return result(ModuleStatus.FAILED, '本轮已提交或已超时，停止历练')
        task._daily_all_allocations = None
        native = task.executor.interaction.foreground_input()
        task._training_gateway = gateway
        messages = []
        try:
            # 首场在真正进入历练后读取精力并生成轮转表；之后每场只执行表中的下一个副本。
            # 一次只授权一场，结束后回到大世界，再按表选下一个副本，避免「再来一次」连刷同本。
            all_targets = self.targets
            target_index = 0
            while True:
                if all_targets is None:
                    schedule = getattr(task, '_daily_all_schedule', None) or ()
                    if target_index >= len(schedule):
                        break
                    target = schedule[target_index]
                    planned = 1
                else:
                    target = self.targets[0]
                    planned = None
                receipt = training_run.TrainingReceipt()
                self.receipts.append(receipt)
                try:
                    message = training_run.run_training(
                        task, native, lease, gateway.journal, prepare=training_nav.prepare,
                        target=target, receipt=receipt, direct_only=True, auto_rate=True,
                        planned_runs=planned, all_plan_targets=all_targets)
                except training_run.TrainingSkip as error:
                    task.info_set('历练停止', str(error))
                    if target_index == 0:
                        page = training_return.back(task, native, lease, gateway, target,
                                                    keep_menu=keep_menu, home_only=False)
                        if page not in ('world', 'menu'):
                            return result(ModuleStatus.NOT_RETURNED, f'{error}，未确认返回，停止后续日常')
                        return result(ModuleStatus.COMPLETED, f'本次历练未执行：{error}',
                                      home=page == 'world', menu=page == 'menu')
                    return result(ModuleStatus.PARTIAL, f'完成前 {target_index} 场后停止：第 {target_index + 1} 场未入场：{error}', True)
                # 单场执行时，本场回执就是 receipt 本身；later_rounds 为空。
                # 必须把首场一起计入核验，否则会把已领奖并回到大世界的成功场误判为 0/1。
                rounds = [receipt, *receipt.later_rounds]
                if gateway.journal.has_pending() or any(r.submitted and not r.verified for r in rounds):
                    return result(ModuleStatus.UNCERTAIN, '历练领取结果不明，未重试')
                if not (receipt.verified and receipt.exited) or any(
                        r.entered and not (r.verified and r.exited) for r in rounds):
                    return result(ModuleStatus.UNCONFIRMED, message)
                completed = sum(r.verified and r.exited for r in rounds)
                messages.append(f'第 {target_index + 1} 场 · {target}: {message}')
                if not _back_in_world(task, native, lease, gateway):
                    return result(ModuleStatus.NOT_RETURNED, '已核对结算，未确认回到大世界')
                if completed < receipt.planned_runs and not receipt.limit_reached:
                    return result(ModuleStatus.PARTIAL, f'已核验 {completed}/{receipt.planned_runs} 场；{message}', True)
                if completed < receipt.planned_runs:
                    # 余额不足等正常上限：全部消耗以实际可支付场数为终点。
                    break
                # 自动倍率按领奖页实读余额扣费：首场余额>=60会扣60，不能拿开场的
                # energy//30预先算出的场数硬跑到底。每场以实际核验的扣费余额决定
                # 是否还有下一场；若自然恢复让余额多撑出一场，则继续轮换下一个副本。
                if receipt.charged is not None and receipt.energy_before is not None:
                    remaining = receipt.energy_before - receipt.charged
                    task.info_set('历练余额', f'第 {target_index + 1} 场领奖前 {receipt.energy_before}，'
                                             f'本场核验扣费 {receipt.charged}，剩余 {remaining} 精力')
                    if remaining < 30:
                        task.info_set('历练停止', f'本场结算后仅余 {remaining} 精力，不足单倍 30；'
                                                 '已用完可支付场次，正常结束')
                        break
                target_index += 1
                all_targets = None
                schedule_now = tuple(getattr(task, '_daily_all_schedule', None) or ())
                if target_index >= len(schedule_now):
                    # 开场只是预估；余额足够继续时按副本轮转顺序追加，不回头连刷同本。
                    task._daily_all_schedule = schedule_now + (self.targets[target_index % len(self.targets)],)
            return result(ModuleStatus.COMPLETED, '\n'.join(messages), True)
        except RuntimeError as error:
            task.info_set('历练停止', f'{type(error).__name__}: {error}')
            if gateway.journal.has_pending():
                return result(ModuleStatus.UNCERTAIN, '历练领取结果不明，已保留待核记录')
            return result(ModuleStatus.FAILED, str(error))
        finally:
            task._training_gateway = None
            monitors = native.hwnd_window.visible_monitors
            if native in monitors:
                monitors.remove(native)
