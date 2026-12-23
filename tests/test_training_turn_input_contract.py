"""训练/历练视角只能使用 training_turn，不得重新接入周本右键连续拖动。"""
import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'src/daily_flow/modules/training_run.py'


class TrainingTurnInputContract(unittest.TestCase):
    def test_training_never_routes_to_weekly_right_drag(self):
        tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
        attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        self.assertNotIn('weekly_scan_turn', attributes)
        self.assertFalse(names & {'_reward_turn', '_smooth_turn_units', 'SMOOTH_TURN_UNITS'})

        training_turns = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and node.attr == 'training_turn'
        ]
        self.assertGreaterEqual(len(training_turns), 3)


if __name__ == '__main__':
    unittest.main()
