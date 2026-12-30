"""红藤首次出现「观察竞秘者」引导时的识别、单次空白点击、等亮续局与停手测试。"""
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from src.daily_flow import activities, failure
from src.daily_flow.actions import acquire_window_lease
from src.daily_flow.modules import vine
from src.resolution import normalize_frame

GUIDE_LABEL = '观察竞秘者引导'
CENTER = (960, 540)
SIZES = ((1920, 1080), (2560, 1440), (3840, 2160))
REPO_ROOT = Path(__file__).resolve().parents[1]


def _banner_frame():
    """合成红藤「点击此处可以观察竞秘者」聚光引导页（1080p）。"""
    frame = np.full((1080, 1920, 3), (26, 34, 42), np.uint8)
    # 右上深底横幅与上下金边（BGR，与实机截图一致）。
    frame[91:152, 1450:1770] = (20, 20, 22)
    frame[91:93, 1435:1780] = (169, 196, 211)
    frame[151:153, 1450:1780] = (199, 227, 241)
    return frame


def _texts(banner='点击此处可以观察竞秘者', prompt='点击任意处继续'):
    mapping = {
        (1462, 96, 1758, 146): banner,
        (1515, 166, 1710, 196): prompt,
    }
    return lambda frame, task, box: mapping.get(box, '')


def _simulate_vine(views, *, clock=None):
    window = NS(hwnd=5)
    native = NS(hwnd_window=window, target=5, size=(1920, 1080), check=Mock(),
                point=None, activity_keys=Mock())
    executor = NS(method=NS(hwnd_window=window), feature_set=Mock(), _last_frame_time=0)
    it = iter(views)

    def next_frame():
        executor._last_frame_time += 1
        return np.zeros((1080, 1920, 3), np.uint8)

    def sleep(dt):
        if clock is not None:
            clock.now += dt

    def click_client(key, point, guard):
        native.point = point
        try:
            guard()
        finally:
            native.point = None

    native.click_client = Mock(side_effect=click_client)
    config = {'总超时（秒）': 120, '末关额外次数': 0, '当前关为末关': False, '通关后进入下一关': False}
    task = NS(executor=executor, next_frame=next_frame, config=config,
              info_set=Mock(), sleep=Mock(side_effect=sleep))
    player = NS(
        receipts=0, skipped_rounds=0,
        incomplete_hand=lambda *_: False, half_seen=lambda *_: False,
        step=lambda *_: next(it),
    )
    journal = NS(assert_clear=Mock(), has_pending=lambda: False)
    with acquire_window_lease() as lease:
        status = activities.run_activity(task, native, lease, journal, 'vine', lambda: player, ())
    return native, status


def _table_hit(key, *args, **kwargs):
    # 遮罩下仍可见牌数、排序和弃牌按钮，但读不出牌面。
    return {'vine_size': (960, 1013), 'vine_order': (356, 899), 'vine_discard': (671, 689)}.get(key)


class VineObserveTutorialTests(unittest.TestCase):
    def _guide(self, frame):
        with patch.object(vine, '_text', new=_texts()):
            state = vine.Player().step(frame, NS(ocr=lambda **_: []), _table_hit)
        self.assertEqual(state, {'page': 'tutorial', 'click': CENTER, 'label': GUIDE_LABEL})
        return state

    def test_recognised_at_1080p_2k_4k_and_clicks_empty_center(self):
        base = _banner_frame()
        task = NS(ocr=lambda **_: [])
        unread = vine.Player().step(base, task, _table_hit)
        self.assertEqual(unread['page'], 'unknown')
        self.assertEqual(unread['reason'], '手牌未读全')
        self.assertNotIn('click', unread)

        for size in SIZES:
            with self.subTest(size=size):
                raw = base if size == (1920, 1080) else cv2.resize(base, size, interpolation=cv2.INTER_CUBIC)
                frame = normalize_frame(raw)
                self._guide(frame)
        self.assertTrue(activities.point_allowed('vine', 'tutorial', CENTER))
        for forbidden in ((1850, 115), (601, 692), (1117, 692), (960, 880), (1315, 988)):
            self.assertFalse(activities.point_allowed('vine', 'tutorial', forbidden))

    def test_dark_screen_alone_or_incomplete_evidence_never_clicks(self):
        task = NS(ocr=lambda **_: [])
        frame = _banner_frame()
        self._guide(frame)  # 先确认对照画面可以识别，再逐项去掉证据。
        # 防御检查：无 OCR、无画面、错误尺寸或灰度图。
        self.assertEqual(vine.observe_tutorial(frame, None), '')
        self.assertEqual(vine.observe_tutorial(frame, object()), '')
        self.assertEqual(vine.observe_tutorial(None, task), '')
        self.assertEqual(vine.observe_tutorial(np.zeros((720, 1280, 3), np.uint8), task), '')
        self.assertEqual(vine.observe_tutorial(np.zeros((1080, 1920), np.uint8), task), '')

        # 纯黑、纯暗屏、暗灰屏均不触发。
        for fill in (0, 20, 35, 60):
            dark = np.full((1080, 1920, 3), fill, np.uint8)
            with patch.object(vine, '_text', new=_texts()):
                self.assertEqual(vine.observe_tutorial(dark, task), '')
                self.assertNotIn('click', vine.Player().step(dark, task, lambda *a, **kw: None))

        # 缺上金边、缺下金边、横幅内非深底均不触发。
        for region in (
            (slice(85, 98), slice(1465, 1735), 20),
            (slice(145, 158), slice(1465, 1755), 20),
            (slice(97, 146), slice(1475, 1735), 180),
        ):
            broken = _banner_frame()
            broken[region[0], region[1]] = region[2]
            with patch.object(vine, '_text', new=_texts()):
                self.assertNotIn('click', vine.Player().step(broken, task, lambda *a, **kw: None))

        # 两句引导语缺任一句或文案不对均不触发。
        for banner, prompt in (
            ('', '点击任意处继续'),
            ('观察竞秘者', '点击任意处继续'),
            ('点击此处可以查看规则', '点击任意处继续'),
            ('点击此处可以观察竞秘者', ''),
            ('点击此处可以观察竞秘者', '点击空白处继续'),
            ('点击此处可以观察竞秘者', '取消'),
        ):
            with patch.object(vine, '_text', new=_texts(banner, prompt)):
                self.assertNotIn('click', vine.Player().step(frame, task, lambda *a, **kw: None))

        # 存在确认弹窗或处于付费重挑结算页时，绝不点引导。
        with patch.object(vine, '_text', new=_texts()):
            notice_state = vine.Player().step(
                frame, task, lambda key, *a, **kw: (960, 412) if key == 'vine_notice' else None,
            )
            self.assertEqual(notice_state['page'], 'stuck')
            self.assertNotIn('click', notice_state)

            paid = vine.Player()
            paid.retry_won = True
            paid_state = paid.step(frame, task, lambda *a, **kw: None)
            self.assertEqual(paid_state['page'], 'stuck')
            self.assertNotIn('click', paid_state)

    def test_no_repo_image_is_mistaken_for_observe_tutorial(self):
        task = NS(ocr=lambda **_: [])
        images = [
            p for p in REPO_ROOT.rglob('*')
            if '.git' not in p.parts and p.suffix.lower() in ('.png', '.jpg', '.jpeg', '.webp')
        ]
        self.assertGreater(len(images), 50)
        with patch.object(vine, '_text', new=_texts()):
            for path in images:
                img = cv2.imread(str(path))
                if img is None:
                    continue
                frame = img if img.shape[:2] == (1080, 1920) else cv2.resize(img, (1920, 1080))
                state = vine.Player().step(frame, task, lambda *a, **kw: None)
                self.assertNotEqual(state.get('label'), GUIDE_LABEL, str(path.relative_to(REPO_ROOT)))

    def test_single_click_waits_for_bright_table_then_continues_round(self):
        guide = self._guide(_banner_frame())
        dim_unread = {'page': 'unknown', 'reason': '手牌未读全'}
        cards = ('aB', 'qB', '9Y', '8B', '8G', '3Y', '3R', '2G')
        hand = {
            'page': 'hand', 'label': '选择第1张', 'click': (569, 965),
            'cards': cards, 'selected': (), 'plays': 4, 'discards': 4, 'action': 'play',
        }
        done = {'page': 'stuck', 'label': '结束'}
        clock = NS(now=0.0)
        # 2 帧稳定 + 1 帧点击前复核 → 点 1 次；随后 4 帧过渡暗桌（手牌未读全）等待不点；亮起后正常选牌。
        views = [guide, guide, guide, dim_unread, dim_unread, dim_unread, dim_unread, hand, hand, hand, done]
        with patch('src.daily_flow.activities.monotonic', side_effect=lambda: clock.now):
            native, status = _simulate_vine(views, clock=clock)
        self.assertEqual(status, '结束')
        self.assertEqual(
            [call.args[:2] for call in native.click_client.call_args_list],
            [('activity_tutorial', CENTER), ('activity_hand', (569, 965))],
        )

    def test_still_present_after_click_stops_once_naming_tutorial(self):
        guide = self._guide(_banner_frame())
        clock = NS(now=0.0)
        with patch('src.daily_flow.activities.monotonic', side_effect=lambda: clock.now):
            native, status = _simulate_vine([guide] * 250, clock=clock)
        native.click_client.assert_called_once()
        self.assertEqual(native.click_client.call_args.args[:2], ('activity_tutorial', CENTER))
        self.assertIn(GUIDE_LABEL, status)
        self.assertEqual(status, f'「{GUIDE_LABEL}」后界面未变化，已停止')
        # 即使中间闪过一帧未知画面，也不会第二次点击，依然指名该引导停手。
        clock = NS(now=0.0)
        flicker = [guide, guide, guide, {'page': 'unknown'}] + [guide] * 250
        with patch('src.daily_flow.activities.monotonic', side_effect=lambda: clock.now):
            native, status = _simulate_vine(flicker, clock=clock)
        native.click_client.assert_called_once()
        self.assertIn(GUIDE_LABEL, status)
        # 失败说明能正常归类并保留引导名称。
        cause = failure.known_cause(status)
        self.assertIsNotNone(cause)
        self.assertEqual(cause.kind, failure.Kind.TIMEOUT)
        self.assertIn(GUIDE_LABEL, cause.step)

    def test_pre_click_recheck_aborts_if_tutorial_disappears(self):
        guide = self._guide(_banner_frame())
        # 前两帧稳定，落位复核帧已切走：中止点击。
        views = [guide, guide, {'page': 'unknown'}]
        with self.assertRaisesRegex(RuntimeError, '红藤点击前复核未通过'):
            _simulate_vine(views)


if __name__ == '__main__':
    unittest.main()
