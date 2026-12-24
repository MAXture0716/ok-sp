"""Shared, finite hotel camera commands for both Windows input backends."""
from src.resolution import supported_size

# 按住方向键最多跑多少秒
RUN_LIMITS = {('w',): 6., ('w', 'a'): 6., ('w', 'd'): 6., ('a',): 2.5, ('d',): 2.5, ('s',): 1.2}


def check_run(keys, seconds, release_when):
    if not (callable(release_when) and 0 < seconds <= RUN_LIMITS.get(keys, 0)):
        raise RuntimeError('不支持的操作')


def check_view_turn(units, size):
    if type(units) is not int or not 0 < abs(units) <= 20000 or not supported_size(size):
        raise RuntimeError('视角转动量或尺寸不明')
