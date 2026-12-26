"""历练导航和执行共用的单场费用、授权检查和入场前跳过信号。"""

ALLOW = '允许消耗精力领奖'
RATE = '领取倍率'
SINGLE = '单倍（30精力）'
DOUBLE = '双倍（60精力）'


class TrainingSkip(RuntimeError):
    """尚未进入战斗。仅在已确认的页面允许有界返回。"""


def cost(task):
    rate = task.config.get(RATE)
    return 30 if rate == SINGLE else 60 if rate == DOUBLE else None


def authorized(task):
    return task.config.get(ALLOW) is True and cost(task) is not None
