"""邮件领奖入口。"""
from src.daily_flow.modules.mail_reader import (
    replace, words_from_boxes, read_mail_crops, _TITLE, _ASSET, _SINGLE, _ALL, unique_hit,
    parse_mail, read_mail_snapshot,
)
from src.daily_flow.modules.reward_types import MAIL, Snapshot, Target
from src.daily_flow.modules.reward_cycle import RewardModule


class MailModule(RewardModule):
    module_id, title, config_key, order = 'mail', '邮件', '邮件', 30
    mode, page, claim_key = 'mail', MAIL, 'mail_claim'

    def decision(self, before):
        if len(before.payload) != 3:
            return 'unknown'
        if before.payload[0] == 'done':
            return 'skip'  # only current opened attachment, NOT all mail
        return 'claim' if before.payload[0] == 'ready' and before.target(self.claim_key) else 'unknown'

    def verified(self, before, after):
        # Visual continuity only, not a persistent message ID. No list traversal.
        return (after.page == MAIL and len(before.payload) == 3 and
                before.payload[0] == 'ready' and
                after.payload == ('done', *before.payload[1:]))
