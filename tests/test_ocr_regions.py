"""局部读字：同一张画面同一处只读一次，和上一张一模一样的地方不重读，有一点变化就重读。"""
import unittest
from types import SimpleNamespace

import numpy as np

from src.daily_flow import ocr


class RegionTests(unittest.TestCase):
    def setUp(self):
        self.calls = 0
        self.addCleanup(ocr.keep, None)

    def read(self, frame, area=(10, 10, 60, 40)):
        def words(**_):
            self.calls += 1
            return [SimpleNamespace(name=f'第{self.calls}次')]
        return ocr.read_region_words(frame, SimpleNamespace(ocr=words), *area)

    def test_same_pixels_are_read_once(self):
        first = ocr.keep(np.zeros((100, 100, 3), np.uint8))
        self.assertEqual([self.read(first), self.read(first)], [('第1次',)]*2)
        self.assertEqual(self.read(first, (0, 0, 50, 30)), ('第2次',))        # 换个位置要读
        second = ocr.keep(first.copy())
        self.assertEqual(self.read(second), ('第1次',))                       # 下一张画面，这一块没变
        third = first.copy()
        third[20, 20] = 1
        self.assertEqual(self.read(ocr.keep(third)), ('第3次',))              # 只变了一个点也重读
        self.assertEqual(self.read(ocr.keep(first.copy())), ('第4次',))       # 只和紧挨着的上一张比

    def test_reused_buffer_is_not_mistaken_for_the_old_picture(self):
        frame = ocr.keep(np.zeros((100, 100, 3), np.uint8))
        self.read(frame)
        frame[20, 20] = 9                                                     # 截图程序把新画面写进了同一块内存
        self.assertEqual(self.read(ocr.keep(frame)), ('第2次',))

    def test_other_pictures_are_always_read(self):
        ocr.keep(np.zeros((100, 100, 3), np.uint8))
        frame = np.zeros((100, 100, 3), np.uint8)
        self.assertEqual([self.read(frame), self.read(frame)], [('第1次',), ('第2次',)])


if __name__ == '__main__':
    unittest.main()
