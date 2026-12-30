from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily_flow import click_policy
from src.daily_flow.modules.training_nav import navigation_scene, prepare
from src.daily_flow.modules.training_run import ALLOW, RATE, SINGLE, Scene

try:
    import numpy as np
except ModuleNotFoundError:
    np = None


def _box(text, cx, cy, width=60, height=34):
    # navigation_scene 裁切顶栏 (240, 190, 1680, 280)，盒坐标相对裁图左上角。
    return SimpleNamespace(name=text, x=cx - 240 - width / 2, y=cy - 190 - height / 2, width=width, height=height)


class TrainingNavTest(unittest.TestCase):
    def run_path(self, pages, enabled=True):
        self.sent = []
        task = SimpleNamespace(config={ALLOW:enabled, RATE:SINGLE}, sleep=lambda _: None, info_set=Mock())
        scenes = iter(pages)
        current = next(scenes)
        def send(key, point, guard):
            nonlocal current
            guard()
            self.sent.append(key)
            current = next(scenes)
        driver = SimpleNamespace(send_reward_esc=lambda check:send('esc',None,check),
                                 send_reward_point=send)
        with patch('src.daily_flow.battle_mode.ensure_simple'):
            prepare(task,driver,SimpleNamespace(assert_valid=Mock()),SimpleNamespace(assert_clear=Mock()),
                    lambda:current,lambda:None)

    def test_stable_world_or_menu_to_training(self):
        menu = Scene('menu', (559,481))
        training = Scene('list', (872,458), 240)
        self.run_path([Scene('world'),menu,Scene('roam',(669,240)),training])
        self.assertEqual(self.sent,['esc','roam_entry','training_tab'])
        self.run_path([menu,training])
        self.assertEqual(self.sent,['roam_entry'])
        self.run_path([Scene('battle')],False)
        self.assertEqual(self.sent,[])

    def test_locked_menu_skips_before_click(self):
        from src.daily_flow.modules.training_entry import TrainingSkip
        with self.assertRaisesRegex(TrainingSkip, '「待办事项」未解锁'):
            self.run_path([Scene('world'), Scene('menu')])
        self.assertEqual(self.sent, ['esc'])

    def test_not_allowed_from_menu_sends_nothing(self):
        with self.assertRaises(RuntimeError):
            self.run_path([Scene('menu',(559,481))],False)
        self.assertEqual(self.sent,[])

    def test_roam_small_ocr_jitter_stabilizes_and_large_jump_stops(self):
        sent = []
        task = SimpleNamespace(config={ALLOW: True, RATE: SINGLE}, sleep=lambda _: None, info_set=Mock())
        frames = iter([Scene('roam', (662, 238)), Scene('roam', (664, 239)),
                       Scene('roam', (663, 238)), Scene('list', (872, 458), 240), Scene('list', (872, 458), 240)])
        driver = SimpleNamespace(send_reward_esc=Mock(),
                                 send_reward_point=lambda action, point, check: (check(), sent.append((action, point))))
        with patch('src.daily_flow.battle_mode.ensure_simple'):
            prepare(task, driver, SimpleNamespace(assert_valid=Mock()), SimpleNamespace(assert_clear=Mock()),
                    lambda: next(frames), lambda: None)
        self.assertEqual(sent, [('training_tab', (663, 238))])

        jumped = iter([Scene('roam', (662, 238)), Scene('roam', (662, 238)), Scene('roam', (680, 238))])
        with patch('src.daily_flow.battle_mode.ensure_simple'), self.assertRaisesRegex(RuntimeError, '页面已切换'):
            prepare(task, driver, SimpleNamespace(assert_valid=Mock()), SimpleNamespace(assert_clear=Mock()),
                    lambda: next(jumped), lambda: None)

        # 非坐标字段变化即使坐标在 4px 内也不能算同一画面。
        drifted = iter([Scene('roam', (662, 238), energy=120), Scene('roam', (662, 238), energy=120),
                        Scene('roam', (663, 238), energy=90)])
        with patch('src.daily_flow.battle_mode.ensure_simple'), self.assertRaisesRegex(RuntimeError, '页面已切换'):
            prepare(task, driver, SimpleNamespace(assert_valid=Mock()), SimpleNamespace(assert_clear=Mock()),
                    lambda: next(drifted), lambda: None)


@unittest.skipIf(np is None, '需要 NumPy')
class TrainingNavOcrFallbackTest(unittest.TestCase):
    def roam_frame(self, channels=3, *, roam_bright=True, training_bright=False, sibling_x=None):
        frame = np.full((1080, 1920, channels), 25, dtype=np.uint8)
        if roam_bright:
            frame[225:255, 251:295, :3] = 190
            frame[220:260, 320:470, :3] = 190
        if training_bright:
            frame[225:255, 540:600, :3] = 190
            frame[220:260, 610:730, :3] = 190
        if sibling_x is not None:
            frame[220:260, sibling_x - 80:sibling_x + 80, :3] = 190
        return frame

    def test_template_fast_path_skips_ocr(self):
        frame = self.roam_frame()
        ocr = Mock(side_effect=AssertionError('模板命中时不应调用 OCR'))
        hits = {'roam': (398, 240), 'training_nav_tab': (669, 239), 'foot': (285, 813)}
        view = navigation_scene(frame, SimpleNamespace(ocr=ocr), None, lambda name, *a: hits.get(name))
        self.assertEqual(view, Scene('roam', (669, 239)))
        ocr.assert_not_called()

    def test_ocr_fallback_recovers_all_template_dip_paths_and_bgra(self):
        boxes = [_box('城中漫游', 398, 240), _box('●历练', 669, 239)]
        for channels in (3, 4):
            for hits in ({'roam': (398, 240), 'foot': (285, 813)},
                         {'roam': (398, 240), 'training_nav_tab': (669, 239)},
                         {}):
                with self.subTest(channels=channels, hits=sorted(hits)):
                    frame = self.roam_frame(channels)
                    task = SimpleNamespace(ocr=lambda **kw: boxes)
                    view = navigation_scene(frame, task, None, lambda name, *a: hits.get(name))
                    self.assertEqual(view, Scene('roam', (669, 239)))
                    self.assertEqual(click_policy.check_reward('training_tab', view.point), (669, 239))

    def test_ocr_fallback_allows_other_bright_todo_sibling_tab(self):
        frame = self.roam_frame(roam_bright=False, sibling_x=1180)
        boxes = [_box('历练·', 670, 239), _box('希尔伯特旅馆•', 1180, 239)]
        view = navigation_scene(frame, SimpleNamespace(ocr=lambda **kw: boxes), None, lambda *a: None)
        self.assertEqual(view, Scene('roam', (670, 239)))
        # 右上角红点（·/•）容忍，不影响同行与目标页签识别。
        roam_frame = self.roam_frame()
        for t_text, s_text in (('历练•', '城中漫游·'), ('●历练·', '城中漫游')):
            boxes = [_box(s_text, 398, 240), _box(t_text, 669, 239)]
            self.assertEqual(navigation_scene(roam_frame, SimpleNamespace(ocr=lambda **kw: boxes),
                                              None, lambda *a: None), Scene('roam', (669, 239)))

    def test_rejects_selected_training_dimmed_modal_and_false_positives(self):
        good_boxes = [_box('城中漫游', 398, 240), _box('历练', 669, 239)]
        # 已在历练页或被弹窗压暗时，亮度门直接拦下，连 OCR 都不调用。
        for name, frame in (
            ('selected_training', self.roam_frame(roam_bright=False, training_bright=True)),
            ('both_bright', self.roam_frame(roam_bright=True, training_bright=True)),
            ('dimmed_overlay', self.roam_frame(roam_bright=False, training_bright=False)),
        ):
            with self.subTest(name=name):
                ocr = Mock(return_value=good_boxes)
                self.assertEqual(navigation_scene(frame, SimpleNamespace(ocr=ocr), None, lambda *a: None), Scene())
                ocr.assert_not_called()

        frame = self.roam_frame()
        bad_cases = [
            ('no_sibling', [_box('历练', 669, 239)]),
            ('duplicate_training', [_box('城中漫游', 398, 240), _box('历练', 669, 239), _box('历练', 920, 239)]),
            ('multi_word_prefix', [_box('城中漫游', 398, 240), _box('日常历练', 669, 239)]),
            ('sibling_cjk_prefix', [_box('日常城中漫游', 398, 240), _box('历练', 669, 239)]),
            ('suffix_word', [_box('城中漫游', 398, 240), _box('历练任务', 669, 239)]),
            ('body_y', [_box('城中漫游', 398, 240), _box('历练', 669, 450)]),
            ('left_of_policy', [_box('城中漫游', 398, 240), _box('历练', 546, 239)]),
            ('right_of_policy', [_box('城中漫游', 398, 240), _box('历练', 775, 239)]),
            ('above_policy', [_box('城中漫游', 398, 240), _box('历练', 669, 199)]),
            ('below_policy', [_box('城中漫游', 398, 240), _box('历练', 669, 276)]),
            ('none_and_nan', [SimpleNamespace(name=None, x=400, y=40, width=50, height=30),
                              SimpleNamespace(name='历练', x=float('nan'), y=40, width=50, height=30)]),
        ]
        for label, boxes in bad_cases:
            with self.subTest(label=label):
                task = SimpleNamespace(ocr=lambda **kw: boxes)
                self.assertEqual(navigation_scene(frame, task, None, lambda *a: None), Scene())

        # 白名单边界内角点合法且不触发 click_policy 越界异常。
        for pt in ((547, 200), (774, 275)):
            boxes = [_box('城中漫游', 398, 240), _box('历练', pt[0], pt[1], width=40, height=20)]
            view = navigation_scene(frame, SimpleNamespace(ocr=lambda **kw: boxes), None, lambda *a: None)
            self.assertEqual(view, Scene('roam', pt))
            self.assertEqual(click_policy.check_reward('training_tab', view.point), pt)

        # 空任务、缺 ocr 属性、空帧均安全返回未知页。
        self.assertEqual(navigation_scene(frame, None, None, lambda *a: None), Scene())
        self.assertEqual(navigation_scene(frame, SimpleNamespace(), None, lambda *a: None), Scene())
        self.assertEqual(navigation_scene(None, SimpleNamespace(ocr=lambda **kw: good_boxes), None, lambda *a: None), Scene())

        # training_return 经由 navigation_scene 识别时，压暗弹窗绝不会被误判为可按 Esc 退出的列表页。
        from src.daily_flow.modules import training_return
        dimmed = self.roam_frame(roam_bright=False, training_bright=False)
        self.assertIsNone(training_return.recognize(dimmed, SimpleNamespace(ocr=lambda **kw: good_boxes),
                                                    None, lambda *a: None))
