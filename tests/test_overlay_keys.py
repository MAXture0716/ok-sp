import unittest

from src.overlay_keys import KeyLogic


class KeyLogicTests(unittest.TestCase):
    def play(self, *steps):
        """(持续秒数, F10, F8, 正在运行, 前台有效)，每 0.05 秒一步。"""
        logic, now, found = KeyLogic(), 100., []
        for seconds, *state in steps:
            for _ in range(round(seconds/.05)):
                now += .05
                action = logic.step(now, *state)
                if action:
                    found.append(action)
        return found

    def test_hold_starts_once_after_release(self):
        self.assertEqual(self.play((1, 1, 0, 0, 1)), [])  # 还按着：不启动，否则任务会立刻被 F10 停掉
        self.assertEqual(self.play((1, 1, 0, 0, 1), (1, 0, 0, 0, 1)), ['start'])

    def test_tap_or_background_does_nothing(self):
        self.assertEqual(self.play((.2, 1, 0, 0, 1), (1, 0, 0, 0, 1)), [])
        self.assertEqual(self.play((1, 1, 1, 0, 0), (1, 0, 0, 0, 0)), [])

    def test_stopping_does_not_start_again(self):
        self.assertEqual(self.play((1, 0, 0, 1, 1), (.3, 1, 0, 1, 1), (2, 1, 0, 0, 1), (1, 0, 0, 0, 1)), ['stop'])
        # 任务自己刚好结束时才按下
        self.assertEqual(self.play((1, 0, 0, 1, 1), (.3, 0, 0, 0, 1), (1, 1, 0, 0, 1), (1, 0, 0, 0, 1)), [])

    def test_f8_toggles_once_per_press(self):
        self.assertEqual(self.play((1, 0, 1, 1, 1), (.2, 0, 0, 1, 1), (.2, 0, 1, 0, 1)), ['toggle', 'toggle'])


if __name__ == '__main__':
    unittest.main()
