"""验证鼠标按住时停手、松键和拖动保护；这里只调用假控制器。"""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from src.daily_flow.modules import atlas_drag


class DragTests(TestCase):
    def test_bounds(self):
        for delta in [(4000, -5000), (-6000, 20), (100, 10), (0, 8000)]:
            start, end = atlas_drag._stroke(delta)
            for x,y in [start, end]:
                self.assertTrue(110 <= x < 1250 and 200 <= y < 930)
            self.assertGreater(sum((b-a)*n for a,b,n in zip(start,end,delta)),0)
        for delta in [(1,1), (float('nan'), 20)]:
            with self.assertRaises(RuntimeError):
                atlas_drag._stroke(delta)

    def test_window_swap(self):
        native = Mock(size=(1920,1080), is_child_session=False, is_background=False)
        with patch.object(atlas_drag, 'check_key_runtime'):
            with self.assertRaisesRegex(RuntimeError,'窗口'):
                atlas_drag.drag(Mock(),native,Mock(spec=["assert_valid"]),(500,20),Mock())
        native.drag_map.assert_not_called()

    def test_f10_while_held(self):
        from src.estate_live import LiveInput
        from pynput import mouse
        fake = SimpleNamespace(is_background=False, size=(1920,1080), check=Mock(),
                               _any_input_held=Mock(return_value=False), _target_screen=lambda p:p,
                               _cursor_near=lambda *a:True, _cursor_tol=lambda:4, point=None, acting=False)
        with patch.object(mouse,'Controller') as cls, patch('src.estate_live.time.sleep'):
            instance = cls.return_value
            def check():
                if instance.press.called:
                    raise RuntimeError('F10')
            with self.assertRaisesRegex(RuntimeError,'F10'):
                LiveInput.drag_map(fake,(720,450),(500,460),Mock(),check)
            instance.release.assert_called_once_with(mouse.Button.left)
            self.assertFalse(fake.acting)
            self.assertIsNone(fake.point)

    def test_focus_lost_before_press(self):
        from src.estate_live import LiveInput
        from pynput import mouse
        fake = SimpleNamespace(is_background=False, size=(1920,1080), check=Mock(),
                               _any_input_held=Mock(return_value=False), _target_screen=lambda p:p,
                               _cursor_near=lambda *a:True, _cursor_tol=lambda:4, point=None, acting=False)
        with patch.object(mouse,'Controller') as cls, patch('src.estate_live.time.sleep'):
            with self.assertRaisesRegex(RuntimeError,'失焦'):
                LiveInput.drag_map(fake,(720,450),(500,460),Mock(side_effect=[None,RuntimeError('失焦')]),Mock())
            cls.return_value.press.assert_not_called()
