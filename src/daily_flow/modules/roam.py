"""城中漫游和足迹领奖入口。"""
from src.daily_flow.modules.reward_types import OVERLAY, ROAM, UNKNOWN, TODO_TRAINING, Snapshot, Target
from src.daily_flow.modules.roam_reader import (
    DONE, READY, TIERS, TODO, Word, _list_tasks, words_from_boxes, _red, page, roam_paging,
    _claims, _rows_all_read, _footprint_total, read_roam, _full_receipt, ARRIVED, SWEPT, REASONS,
    _tiers_legal, _more_below, receipt_evidence, SETTLED_SECONDS, Arrival, JITTER_PX, receipt_same,
    recheck_reason, ReceiptWatch,
)
from src.daily_flow.modules.reward_cycle import RewardModule


class RoamModule(RewardModule):
    module_id, title, config_key, order = 'roam', '城中漫游/足迹', '城中漫游/足迹', 40
    mode, page = 'roam', ROAM
    resume_pages = frozenset({ROAM, TODO_TRAINING})

    @staticmethod
    def verified(before, after):
        # 足迹增量等于已消失行合计、目标行已消失、礼盒档位合法；足迹已满时走列表变化分支。
        # 连同看不到的行一起领取的，还要看足迹是否停稳，见 Arrival。
        return receipt_evidence(before, after)[0] == ARRIVED
