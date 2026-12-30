"""历练导航和执行共用的单场费用、授权检查和入场前跳过信号。"""

ALLOW = '允许消耗精力领奖'
RATE = '领取倍率'
SINGLE = '单倍（30精力）'
DOUBLE = '双倍（60精力）'


class TrainingSkip(RuntimeError):
    """尚未进入战斗。仅在已确认的页面允许有界返回。"""

    def __init__(self, *args, page_timeout=False):
        super().__init__(*args)
        self.page_timeout = page_timeout


def cost(task):
    """单场最低入场门槛（新计划）或官方旧倍率费用；无效返回 None。"""
    from src.daily_flow import consumption_plan as consumption
    if consumption.new_plan_active(task.config):
        mode = task.config.get(consumption.TRAIN_MODE_KEY)
        rate = task.config.get(RATE)
        if mode == consumption.MODE_ALL:
            return 30  # 自动倍率的最低门槛；逐场实读余额再定 60/30
        if mode == consumption.MODE_COUNT:
            if rate in (SINGLE, DOUBLE, consumption.RATE_AUTO):
                return 30 if rate != DOUBLE else 60
        return None
    rate = task.config.get(RATE)
    return 30 if rate == SINGLE else 60 if rate == DOUBLE else None


def authorized(task):
    """授权是所有历练路径必需项；新计划还要求清单有效。"""
    if cost(task) is None or task.config.get(ALLOW) is not True:
        return False
    from src.daily_flow import consumption_plan as consumption
    if consumption.new_plan_active(task.config):
        if task.config.get(consumption.TRAIN_MODE_KEY) not in (consumption.MODE_COUNT, consumption.MODE_ALL):
            return False
        return consumption.training_plan(task.config).ok
    return True
