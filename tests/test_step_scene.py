"""#190 把一张画面读成行走要的现场。画面用随包模板和代码拼出，不代表真实画面里能认得这样准。

装有 OK 时大世界判断走真实的 BaseSPTask 和模板；没有时只核对其余识别和规则。文字识别的结果由用例给出。
"""
from dataclasses import dataclass, fields
from pathlib import Path
from types import SimpleNamespace as NS
import unittest

try:
    import cv2
    import numpy as np
except ImportError:
    raise unittest.SkipTest('需要 OpenCV 和 NumPy')

from src.daily_flow.modules import story, street_vision
from src.daily_flow.modules.combat import DONE_MARKS
from src.daily_flow.modules.exploration.locate import Matcher, Tracker
from src.daily_flow.modules.exploration.replay import Look, render, synthetic_map
from src.daily_flow.modules.exploration.route import MapResourceRef
from src.daily_flow.modules.exploration.step_scene import CENTER, SPEC, StepScene, minimap, read_scene
from tests import test_finisher, test_map_travel  # 只借它们画的提示和弹窗
from tests.test_chest_read import CHEST, KEY, Task as Words, word
from tests.test_qte import disc

try:
    from ok import Box
    from ok.feature.FeatureSet import FeatureSet
    from src.tasks.BaseSPTask import BaseSPTask
except ImportError:
    Box = FeatureSet = BaseSPTask = None

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / 'assets'
MAP = MapResourceRef('synthetic', region_id='test')
GROUND = synthetic_map(42, 640, 512)
OTHER = word('交谈', 1058, 563)
WANT = dict(stop_id='box', key='f', resource=MAP, floor='ground')


@dataclass(frozen=True)
class StepView:
    """#821 里 StepView 的字段。那个 PR 合入后可直接换成真的。"""
    crop: object
    resource: object = None
    floor: object = None
    clear: bool = False
    target: object = None


def put(frame, name, point=None):
    path, = (ASSETS / 'templates').glob(f'sp_auto_{name}_1920x1080_*.png')
    x, y = point or map(int, path.stem.split('_')[-2:])
    image = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
    frame[y:y + image.shape[0], x:x + image.shape[1]] = image


def world(pose=(300, 250, 90), corner='hud_alt', line=(205, 215, 220), seed=3):
    """大世界：街景、小地图和它的细圈，加上 H、Tab 和右上角的键帽。"""
    rng = np.random.default_rng(seed)
    frame = cv2.resize(rng.integers(40, 130, (68, 120, 3), dtype=np.uint8), (1920, 1080), interpolation=cv2.INTER_CUBIC)
    crop = render(GROUND, SPEC, pose, Look(noise=1, icons=0), rng)
    half, (x, y) = len(crop) // 2, CENTER
    disc = np.hypot(*np.mgrid[-half:half + 1, -half:half + 1]) <= 78
    frame[y-half:y+half+1, x-half:x+half+1][disc] = crop[disc][:, None]
    if line:
        cv2.circle(frame, (190, 142), 81, line, 2, cv2.LINE_AA)
    for name in ('hud_h', 'hud_tab', corner):
        put(frame, name)
    return frame


class Task(Words):
    """OK 任务的替身。大世界判断在装有 OK 时用真实代码，否则由 home 给出。"""
    features = FeatureSet and FeatureSet(False, str(ASSETS / 'features.json'), 0, 0, template_folder=str(ASSETS / 'templates'))

    def __init__(self, *words, home=True, notice='', percent=None, hud=()):
        super().__init__(*words)
        self.home, self.notice, self.hud = home, notice, hud
        rows = [(percent, .98)] if percent else []
        self.executor = NS(feature_set=self.features, ocr_lib=lambda name='default': NS(ocr=lambda image, det=True: [rows]))
        self.info_set = lambda *args: None

    def ocr(self, *, frame, threshold, log=True, screenshot=False):
        if frame.shape[:2] == (190, 520):  # 提示那一块
            return super().ocr(frame=frame, threshold=threshold, log=log, screenshot=screenshot)
        text = self.notice if frame.shape[:2] == (96, 476) else ''
        if frame.shape[:2] in ((180, 254), (116, 230)) and self.hud:  # 大世界的备用识别：左上角、右上角
            text = self.hud[frame.shape[:2] == (116, 230)]
        return [(Box or NS)(x=0, y=0, width=9, height=9, confidence=.99, name=text)] if text else []

    def main_page(self, frame, mode):
        return BaseSPTask.main_page(self, frame, mode)

    def in_world(self, frame, mode='roam'):
        return BaseSPTask.in_world(self, frame, mode) if BaseSPTask else self.home


class SceneTests(unittest.TestCase):
    def look(self, frame=None, *words, task=None, **changes):
        frame = world() if frame is None else frame
        before = frame.copy() if isinstance(frame, np.ndarray) else None
        found = read_scene(frame, task or Task(*words), **{**WANT, **changes})
        if before is not None:
            np.testing.assert_array_equal(frame, before)
        return found

    def refuse(self, frame, reason, *words, **options):
        found = self.look(frame, *words, **options)
        self.assertEqual((found.clear, found.target), (False, None))
        self.assertIn(reason, found.reason)
        self.assertIs(found.unsure, found.reason == '提示读不准')  # 其余原因都要立即停下
        return found

    def test_open_world_without_prompt(self):
        for corner in ('hud_alt', 'hud_esc'):
            found = self.look(world(corner=corner))
            self.assertEqual((found.clear, found.target, found.reason), (True, None, ''))
            self.assertFalse(found.unsure)
            self.assertIs(found.resource, MAP)
            self.assertEqual(found.floor, 'ground')

    def test_floor_and_resource_are_never_guessed(self):
        found = read_scene(world(), Task())
        self.assertEqual((found.clear, found.resource, found.floor), (True, None, 'unknown'))
        self.assertEqual((StepScene().clear, StepScene().floor, StepScene().unsure), (False, 'unknown', False))
        marker = object()
        self.assertIs(self.look(resource=marker, floor=marker).floor, marker)
        self.assertIs(self.look(np.zeros((1080, 1920, 3), np.uint8), resource=marker).resource, marker)

    def test_only_the_expected_prompt_gives_the_stop(self):
        found = self.look(None, KEY, CHEST)
        self.assertEqual((found.clear, found.target), (True, 'box'))
        self.refuse(None, '预期', word('G', 937, 564, 953), CHEST)
        self.refuse(None, '预期', KEY, CHEST, stop_id=None)
        self.refuse(None, '别的交互', KEY, OTHER)
        for unsure in ((CHEST,), (KEY, CHEST, word('拾取', 1058, 606)), (KEY, word('开启宝箱', 1058, 563, sure=.5))):
            self.refuse(None, '读不准', *unsure)

    def test_key_without_readable_text_is_not_no_prompt(self):
        frame = world()
        put(frame, 'training_reward_f')
        self.assertTrue(self.refuse(frame, '读不准').unsure)
        self.assertEqual(self.look(frame, KEY, CHEST).target, 'box')
        put(frame, 'fight_icon')
        self.assertFalse(self.refuse(frame, '战斗').unsure)

    def test_blocking_sign_wins_over_an_unreadable_prompt(self):
        self.assertTrue(self.refuse(None, '读不准', CHEST).unsure)
        fight = world()
        put(fight, 'fight_icon')
        dialog = world()
        dialog[696:756, 660:920], dialog[696:756, 1004:1260] = 20, (110, 190, 220)
        for frame, reason in ((fight, '战斗'), (dialog, '弹窗'), (world(line=None), '没有小地图'),
                              ((world() * .5).astype(np.uint8), '常驻按键')):
            self.assertFalse(self.refuse(frame, reason, CHEST).unsure)

    def test_stop_needs_its_key(self):
        for options in ({'key': None}, {'key': ''}, {'stop_id': ''}, {'stop_id': 7}):
            with self.assertRaises(ValueError):
                self.look(**options)

    def test_prompt_is_not_reported_outside_the_world(self):
        self.refuse(world(line=None), '没有小地图', KEY, CHEST)

    def test_no_minimap(self):
        menu = np.random.default_rng(1).integers(0, 255, (1080, 1920, 3), dtype=np.uint8)
        for frame in (np.zeros((1080, 1920, 3), np.uint8), np.full((1080, 1920, 3), 255, np.uint8), menu, world(line=None)):
            self.assertIsNone(self.refuse(frame, '没有小地图').crop)

    def test_red_ring(self):
        frame = world()
        cv2.circle(frame, (190, 142), 86, (45, 45, 210), 6)
        self.refuse(frame, '变红')

    def test_dimmed_or_washed_out_keys_are_not_clear(self):
        for white, share in ((0, .2), (0, .6), (0, .8), (255, .2), (255, .6)):
            frame = (world() * (1 - share) + white * share).astype(np.uint8)
            self.refuse(frame, '常驻按键' if share < .8 else '', KEY, CHEST)
        for x, y, r, b in self.KEYS:  # 只有一处被盖淡也不行
            for white in (0, 255):
                frame = world()
                frame[y:b, x:r] = frame[y:b, x:r] * .8 + white * .2
                self.refuse(frame, '常驻按键')

    def test_strong_texture_is_not_a_key(self):
        for x, y, r, b in self.KEYS:
            frame = world()
            noise = np.random.default_rng(5).normal(0, 70, (b - y, r - x, 1))
            frame[y:b, x:r] = np.clip(frame[y:b, x:r] + noise, 0, 255)
            self.refuse(frame, '常驻按键')

    KEYS = (310, 25, 365, 88), (1780, 1008, 1895, 1069), (1780, 77, 1895, 135)

    def test_every_key_must_be_in_its_place(self):
        """缺哪一个都不行，即使文字识别读到了 H 和 Alt，或左侧的任务图标还在。"""
        for x, y, r, b in self.KEYS:
            frame = world()
            frame[y:b, x:r] = 200
            put(frame, 'hud_j')
            self.refuse(frame, '常驻按键', task=Task(hud=('H', 'ALT')))

    def test_riding(self):
        for rim in (0, 4):  # 键帽外沿透出背景时也一样
            frame = world()
            back = frame[960:1000, 1800:1880].copy()
            cap = frame[1026:1049, 1822:1863].copy()
            frame[1008:1069, 1780:1895] = back[0, 0]
            frame[984+rim:1007-rim, 1822+rim:1863-rim] = cap[rim:23-rim, rim:41-rim]
            self.refuse(frame, '常驻按键', KEY, CHEST)

    @unittest.skipIf(BaseSPTask is None, '需要 OK 运行库')
    def test_page_with_an_overlay(self):
        frame = world()
        put(frame, 'obtained')
        put(frame, 'close_text')
        self.refuse(frame, '大世界页面', KEY, CHEST)

    def test_page_answer_is_used(self):
        if BaseSPTask is None:
            self.refuse(None, '大世界页面', task=Task(KEY, CHEST, home=False))

    def test_fight(self):
        for name in ('fight_icon', 'combat_e_key', 'fight_simple'):
            frame = world()
            put(frame, name)
            self.refuse(frame, '战斗', KEY, CHEST)
        frame = world()
        frame[500:620, 740:860] = test_finisher.FinisherTest().prompt()[500:620, 740:860]
        self.refuse(frame, '战斗')

    @unittest.skipIf(BaseSPTask is None, '需要 OK 运行库')
    def test_fight_marks_alone(self):
        done = next(key for key in DONE_MARKS if list((ASSETS / 'templates').glob(f'sp_auto_combat_{key}_1920x1080_*.png')))
        for names in (('clock',), (done,), ('single_done',), ('parry_icon', 'parry_text'), ('dodge_key', 'dodge_text')):
            with self.subTest(names):
                frame = world()
                for name in names:
                    put(frame, 'combat_' + name)
                self.refuse(frame, '战斗')

    def test_watching_a_passer_by(self):
        for name in (street_vision.AIM, street_vision.LOCK, street_vision.EXPOSE):
            frame, (file, _) = world(), street_vision.GLYPHS[name]
            x, y = map(int, file[:-4].split('_')[-2:])
            glyph = street_vision._glyph(name)
            frame[y:y+glyph.shape[0], x:x+glyph.shape[1]] = glyph[..., None]
            self.refuse(frame, '观察')

    def test_dialog_buttons_at_any_known_height(self):
        for row in (606, 680, 726, 762, 840, 894):
            frame = world()
            frame[row-28:row+28, 660:920], frame[row-28:row+28, 1004:1260] = 20, (110, 190, 220)
            self.refuse(frame, '弹窗')

    def test_other_pages_over_the_world(self):
        maps = test_map_travel.MapTravelTests()
        frames = {name: world() for name in ('option', 'skip', 'panel', 'confirm', 'qte')}
        put(frames['option'], 'ride_nav_key', (1100, 600))
        frames['skip'][62:94, 1820:1860][story.SKIP_MASK > 0] = 255
        frames['panel'][140:1000, 1300:1340] = maps.panel(button=None)[140:1000, 1300:1340]
        maps.stamp(frames['confirm'], '提示', (1048, 530))
        frames['qte'][640:800, 520:680] = disc()[640:800, 520:680]
        for name, frame in frames.items():
            with self.subTest(name):
                self.refuse(frame, '弹窗')

    def test_reconnecting_and_loading(self):
        frame = (world(line=(255, 255, 255)) * .38).astype(np.uint8)
        frame[630:653, 865:1055:5] = 180
        self.refuse(frame, '重连', task=Task(notice='网络重新连接中…'))
        frame = world()
        frame[955:1016, 1819:1880] = 0
        cv2.circle(frame, (1849, 985), 23, (110, 188, 238), 3)
        self.refuse(frame, '加载', task=Task(percent='65%'))

    def test_bad_frames(self):
        self.assertIn('尺寸或格式', read_scene(None, Task(), **WANT).reason)
        for frame in ('x', np.zeros((720, 1280, 3), np.uint8), np.zeros((1080, 1920), np.uint8),
                      world().astype(np.float32), world()[..., :2]):
            self.refuse(frame, '尺寸或格式')
        extra = np.dstack([world(), np.zeros((1080, 1920), np.uint8)])
        self.assertTrue(self.look(extra).clear)

    def test_failing_recognition_is_raised(self):
        task = Task()
        task.ocr = lambda **kwargs: 1 / 0
        with self.assertRaises(ZeroDivisionError):
            self.look(task=task)

    def test_crop_fits_the_locator(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        frame[143, 190] = 255
        crop = minimap(frame)
        self.assertEqual((crop.shape, crop.dtype, crop[74, 74], int(crop.sum())), ((149, 149), np.uint8, 255, 255))
        self.assertFalse(np.may_share_memory(crop, frame))
        self.assertEqual((SPEC.rotates, SPEC.rotation_means), (True, 'camera'))
        tracker = Tracker(Matcher(GROUND, SPEC))
        for i, x in enumerate((300, 300, 300, 304)):
            found = self.look(world((x, 250, 90), seed=i))
            self.assertTrue(found.clear)
            fix = tracker.observe(found.crop, 1 + i / 10, floor=found.floor)
        self.assertTrue(fix.confirmed)
        self.assertLess(np.hypot(fix.position[0] - 304, fix.position[1] - 250), 1.)
        self.assertLess(abs(fix.camera_heading - 90), 2.)

    def test_hand_over_to_the_walker(self):
        found = self.look(None, KEY, CHEST)
        view = found.to(StepView)
        self.assertEqual([getattr(view, f.name) for f in fields(StepView)],
                         [getattr(found, f.name) for f in fields(StepScene)][:5])

    def test_not_wired(self):
        users = {p.name for p in (ROOT / 'src').rglob('*.py') if 'step_scene' in p.read_text(encoding='utf8')}
        self.assertEqual(users, set())


if __name__ == '__main__':
    unittest.main()
