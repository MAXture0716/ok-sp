"""检查领奖模块之间的导入，含函数内导入和相对导入。"""
import ast
from collections import Counter
import unittest

from tests.test_architecture import MODULES, ROOT, imports

FOLDER = ROOT / 'src/daily_flow/modules'
# 只允许保留已有引用。拆掉一处，就从这里删掉对应的名字。
ALLOWED = {
    'detective': 'reward_cycle.RewardModule pc_ui._red pc_ui.page',
    'mail': 'reward_cycle.RewardModule',
    'pc_cycle': ('detective.verified detective.weekly_refused roam_paging '
                 'roam.Arrival roam.ReceiptWatch roam.recheck_reason roam.receipt_same '
                 'signin.readable signin.recheck signin.template_loaded signin.unread_note'),
    'pc_ui': 'detective roam.read_roam',
    'reward_cycle': ('reward_ui.Profile reward_ui.NativeReader reward_ui.NativeRewardDriver '
                     'reward_ui.required_features pc_cycle.run_pc pc_cycle.recover_pc pc_ui.templates'),
    'reward_ui': 'pc_ui.read_pc signin.parse_sign mail.read_mail_snapshot',
    'roam': 'pc_ui._red pc_ui.page reward_cycle.RewardModule roam_paging',
    'roam_paging': '',
    'signin': 'reward_cycle.RewardModule',
}


def references(name):
    tree = ast.parse((FOLDER / (name + '.py')).read_text(encoding='utf-8-sig'))
    return imports(tree, MODULES)


class RewardImportTests(unittest.TestCase):
    def test_remaining_imports(self):
        for name, allowed in ALLOWED.items():
            found = Counter()
            for line, target in references(name):
                target = target.removeprefix(MODULES + '.')
                if target.split('.')[0] in ALLOWED:
                    print(f'{name}.py:{line} -> {target}')
                    found[target] += 1
            with self.subTest(name=name):
                self.assertEqual(found - Counter(allowed.split()), {})

    def test_shared_definitions_only_need_dataclasses(self):
        self.assertEqual([target for _, target in references('reward_types')], ['dataclasses.dataclass'])

    def test_old_names_are_the_same_objects(self):
        from src.daily_flow.modules import detective, pc_ui, reward_cycle, reward_types, reward_ui, signin
        for source, names in (
            (reward_ui, 'Snapshot Target HOME MENU EVENTS SIGN MAIL OVERLAY UNKNOWN ESC CLOSE '
                        'LOCKED OBSERVE_SIGNIN SINGLE_CLAIM_MANUAL_DISMISS FULL PC ROAM'),
            (reward_cycle, 'FlowError UnstableEvidence PRESEND_REJECTED'),
            (pc_ui, 'ENTRY TODO_TRAINING'),
            (signin, 'READY DONE WAIT'),
            (detective, 'TRACK TASKS'),
        ):
            for name in names.split():
                with self.subTest(source=source.__name__, name=name):
                    self.assertIs(getattr(source, name), getattr(reward_types, name))
