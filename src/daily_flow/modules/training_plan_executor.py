"""一键日常「全部消耗」：开战后读精力，按 30 向下取整分场，再逐场轮换副本。

不复制识别、导航或领奖实现：每一场仍调用 training_run 的既有单场执行链，并保留
入场基线、逐场领奖核验、退出与失焦保护。本模块只负责读取计划、设置当场所选副本、
安排下一场以及在运行中核对计划/模式是否仍有效。
"""
from __future__ import annotations

from src.daily_flow import consumption_plan as consumption
from src.daily_flow.modules import training_nav, training_options, training_return, training_run
from src.daily_flow.modules.training_run import LimitReached, TrainingReceipt, TrainingSkip


def _selected_targets(config):
    """仍为 ALL 模式且清单有效时返回目标顺序；否则 None，绝不按旧模式继续。"""
    if config.get(consumption.TRAIN_MODE_KEY) != consumption.MODE_ALL:
        return None
    targets = consumption.training_all_targets_from_config(config)
    if targets is None or consumption.validate_training_all_targets(targets):
        return None
    return targets


def run_all_training(task, native, lease, journal, *, receipt=None):
    """执行公开的 ALL 计划。只支持全部消耗；次数消耗与新周本仍由各自入口明确拒绝。"""
    original_targets = _selected_targets(task.config)
    if not original_targets:
        raise TrainingSkip('全部消耗配置无效或已更改，未执行')
    if receipt is None:
        receipt = TrainingReceipt()
    original = dict(task.config)
    saved = {}
    written = {}

    def set_config(**values):
        for key, value in values.items():
            if key not in saved:
                saved[key] = original.get(key, _MISSING)
            task.config[key] = value
            written[key] = value

    def check_plan():
        if training_options.AUTO in original and task.config.get(training_options.AUTO) is not True:
            raise RuntimeError('自动历练已关闭，本轮停止')
        current = _selected_targets(task.config)
        if current != original_targets:
            raise RuntimeError('全部消耗清单或模式已变化，本轮停止')
        # 临时预算/倍率/分组只用于本次单场调用。用户若在运行中调整设置，不覆盖新值，
        # 也不把它带入下一场导致单目标连战或预算变成多场。
        if any(task.config.get(key, _MISSING) != value for key, value in written.items()):
            raise RuntimeError('历练设置已变化，本轮停止')

    try:
        # 单场策略调用既有 run_training。ALLOW/倍率/预算/分组只是本次调用的受控子策略，
        # 不写回配置；finally 恢复用户保存的原值。AUTO 保持原值，运行中关闭会被 settings 检出。
        set_config(**{training_run.ALLOW: True, training_run.RATE: training_run.SINGLE,
                      training_run.BUDGET: 30, training_run.RESERVE: 0})
        schedule = []
        messages = []

        def observe_and_prepare(task_, native_, lease_, journal_, sample, guard):
            check_plan()
            training_nav.prepare(task_, native_, lease_, journal_, sample, guard)
            check_plan()
            view = sample()
            energy = getattr(view, 'energy', None)
            if energy is None:
                raise TrainingSkip('未读到当前精力，未安排全部消耗场次')
            task._daily_all_allocations = consumption.split_training_runs(original_targets, energy)
            new_schedule = consumption.round_robin_training_runs(original_targets, energy)
            task.info_set('历练分配', '；'.join(f'{name} ×{count} 场' for name, count in task._daily_all_allocations)
                          + f'（开始任务时精力 {energy}，不足30的 {energy % 30} 不计）')
            task._daily_all_schedule = schedule[:] if schedule else new_schedule
            schedule.extend(new_schedule)
            receipt.planned_runs = len(new_schedule)
            if not new_schedule:
                raise TrainingSkip(f'当前精力 {energy}，不足 30，未执行全部消耗计划')
            task.info_set('历练顺序', ' → '.join(new_schedule))

        def use_target(target):
            group = consumption.training_category(target)
            if not group:
                raise TrainingSkip(f'全部消耗清单包含不可执行的副本：{target}')
            if group not in written and task.config.get(group, _MISSING) != original.get(group, _MISSING):
                raise RuntimeError('历练副本设置已变化，本轮停止')
            set_config(**{training_options.TARGET: group, group: target})

        def return_world(target):
            # 首场/任意一场退出后可能落在入口提示或自动寻路途中。复用统一的有界返回；
            # 使用本计划的校验器，而不是旧单目标授权，拒绝用未知页面盲按。
            page = training_return.back(task, native, lease, journal, target,
                                        home_only=True, settings=check_plan)
            if page != 'world':
                raise RuntimeError('已核验领奖，但未确认回到大世界，停止下一场')

        # 首场在既有调用内完成导航和读精力；读完后 schedule 才被填充。
        use_target(original_targets[0])
        message = training_run.run_training(task, native, lease, journal, prepare=observe_and_prepare,
                                            target=original_targets[0], receipt=receipt, direct_only=True)
        messages.append(message)
        if receipt.planned_runs == 0:
            return message
        if not (receipt.submitted and receipt.verified and receipt.exited):
            return message
        # 其余每场：回到大世界后重新导航并进入编排好的下一个本，绝不在结算页"再来一次"。
        return_world(original_targets[0])
        for index, target in enumerate(schedule[1:], 2):
            check_plan()
            use_target(target)
            current = TrainingReceipt(planned_runs=1)
            receipt.later_rounds.append(current)
            try:
                message = training_run.run_training(task, native, lease, journal,
                                                    prepare=training_nav.prepare, target=target,
                                                    receipt=current, direct_only=True)
            except TrainingSkip as error:
                if current.entered or current.submitted:
                    raise
                if isinstance(error, LimitReached):
                    messages.append(f'第 {index} 场（{target}）未入场：{error}')
                    receipt.limit_reached = True
                    break
                # 导航失败、目标不可达或授权变化不能当作“正常达到精力上限”。
                raise RuntimeError(f'第 {index} 场（{target}）未入场：{error}')
            messages.append(f'第 {index} 场（{target}）：{message}')
            if not (current.submitted and current.verified and current.exited):
                break
            task.info_set(training_run.VERIFIED, index)
            return_world(target)
        return '\n'.join(messages)
    finally:
        for key, value in saved.items():
            # 只撤回本执行器自己写入的临时值。若用户运行中改了这个键，保留用户的新值。
            if task.config.get(key, _MISSING) == written[key]:
                if value is _MISSING:
                    task.config.pop(key, None)
                else:
                    task.config[key] = value


class _Missing:
    pass


_MISSING = _Missing()
