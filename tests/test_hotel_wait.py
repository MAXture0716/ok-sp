"""#442 旅馆过门前后对照。走门替身的 w 代表走一趟，F 用来开战。"""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

from src.daily_flow import key_runtime, ocr, window_retry
from src.daily_flow.modules import hotel, hotel_walk
from tests import test_hotel_flow as flow, test_hotel_walk as walk
from tests.test_hotel_flow import scene


DOOR = scene('door', (2, 12), 'I')
START = scene('start', (3, 12), 'I')
BLANK = scene('unknown')
WRONG = scene('unknown', (6, 12), 'I')
GAP = [DOOR]*4 + [scene('dim')]
SAME = [scene('unknown', (2, 12), 'I')]*251
END = [scene('paid')]*3  # 让已接回的流程停在固定的替身页面
STOP = '非免费，停止'
CONFLICT = '房号或总数与已确认进度不符，未继续输入。'
LOADING = '等待房间进度，房间=(2, 12)，难度=未读到'
STILL = '等待页面稳定，房间=(2, 12)，难度=I'
REENTER = '走门后没有进入下一间，已按 Esc 准备保留进度并续订重进（第 1/1 次）'
SAVED = '已点击「保留进度」，等待返回旅馆界面'


class DoorWaitTests(unittest.TestCase):
    def test_deadlines(self):
        run = hotel.HotelProgress()
        wait = hotel.DoorWait(run)
        run.room = (2, 12)
        run.door_walked = True
        wait.walked(hotel_walk.GONE)
        for raw, limit in ((None, 75.), (run.room, 30.)):
            with self.subTest(raw=raw):
                wait.observe(raw, None)
                self.assertFalse(wait.step(lambda: limit, raw, 0, raw is None, self.fail, self.fail).timeout)
                self.assertTrue(wait.step(lambda: limit+.01, raw, 0, raw is None, self.fail, self.fail).timeout)
        wait.wait_by_hand(flow.NO_DOOR)
        self.assertEqual(wait.step(lambda: 179.99, run.room, 0, False, lambda: False, self.fail).delay, .12)
        self.assertEqual(wait.step(lambda: 180., run.room, 0, False, lambda: False, self.fail).stop, flow.NO_DOOR)

    def test_frames(self):
        cases = (
            ('加载三帧', GAP + [BLANK]*3 + [START]*4, ['w', 'f'], .89, [LOADING]),
            ('误读一次', GAP + [WRONG] + [START]*4, ['w', 'f'], .65, []),
            ('只见一次新房号又回原房', GAP + [START] + GAP + [START]*4, ['w', 'w', 'f'], 1.74, []),
            ('走门时见过新房号', [DOOR]*4 + [BLANK]*2 + [START]*3, ['w', 'f'], .53, []),
            ('进门就开打', GAP + [scene('battle')]*3, ['w', 'combat'], .53, []),
        )
        for name, frames, actions, elapsed, status in cases:
            with self.subTest(name):
                game = flow.HotelFlowTests()
                self.assertEqual(game.simulate(frames + END, count=1), (STOP, actions))
                self.assertEqual(game.rooms(), ['2/12', '3/12'])
                self.assertEqual(game.told('旅馆复核'), status)
                self.assertAlmostEqual(game.taken[-1]-game.walked[0], elapsed)
                self.assertIs(game.walkers[0], game.walkers[-1])  # 原房号回来时接着走同一趟

    def test_timeout_and_reentry(self):
        pause = [scene('pause')]*5
        back = pause + [scene('renew')]*5
        self.enterContext(patch.object(hotel.hotel_special, 'pause_save_action', new=lambda f, *a:
                                       ('保留进度', (210, 898)) if f[0] == 'pause' else None))
        self.enterContext(patch.object(hotel.hotel_entry, 'renew_action', new=lambda f, *a, **kw:
                                       ('续订客房', (1742, 988)) if f[0] == 'renew' else None))
        cases = (
            ('连续两次错房', GAP + [WRONG]*2, [], .12, CONFLICT, [], []),
            ('一直读不到房号', GAP + [BLANK]*700, [('esc', 75.12), ('esc', 78.67)], 82.17,
             '未检测到暂停菜单，无法保留进度重进，已停止输入。', [LOADING], [REENTER]),
            ('原房停住后续订', GAP + SAME + back + [START]*6,
             [('esc', 30.), ('hotel_保留进度', 30.7), ('hotel_续订客房', 31.51), ('f', 33.35)], 33.79, STOP, [STILL],
             [REENTER, SAVED, '已点击「续订客房」，等待回到房间', '已重新进入 3/12，重新开始寻路']),
            ('保留后一直加载', GAP + SAME + pause + [BLANK]*600, [('esc', 30.), ('hotel_保留进度', 30.7)], 120.79,
             '保留进度重进超时，已停止输入。', [STILL], [REENTER, SAVED]),
            ('末房', [scene('door', (11, 12), 'I')]*4 + [scene('dim')] + [scene('unknown', (12, 12), 'I')]*260,
             [], 30.12, '已读到末房，未核实成功结算或领奖。请检查当前界面。', ['等待页面稳定，房间=(12, 12)，难度=I'], []),
        )
        for name, frames, sent, elapsed, stop, status, reentry in cases:
            with self.subTest(name):
                game = flow.HotelFlowTests()
                message, actions = game.simulate(frames + END, count=1)
                self.assertEqual((message, game.told('旅馆停止')), (stop, [stop]))
                self.assertEqual(game.told('旅馆复核'), status)
                self.assertEqual(game.told('旅馆重进'), reentry)
                self.assertEqual(actions, ['w'] + [a for a, _ in sent])
                self.assertEqual([round(t-game.walked[0], 2) for t in game.sent_at[1:]], [t for _, t in sent])
                self.assertAlmostEqual(game.taken[-1]-game.walked[0], elapsed)

    def test_by_hand(self):
        cases = (
            ('松手后继续', [START]*15, STOP, ['f'], 1.97),
            ('原房等满三分钟', [DOOR]*1600, flow.NO_DOOR, [], 180.),
            ('进门但一直按键', [START]*1600, '检测到手动按键，停止活动输入。', [], 180.24),
        )
        for name, frames, stop, sent, elapsed in cases:
            with self.subTest(name):
                game = flow.HotelFlowTests()
                game.holding = lambda now: name == '进门但一直按键' or now-game.walked[-1] < .4
                self.assertEqual(game.by_hand(*frames, *END), (stop, sent))
                self.assertEqual(game.told()[-2:] if sent else game.told()[-1:],
                                 [game.ASK, game.GO_ON] if sent else [game.ASK])
                self.assertAlmostEqual(game.taken[-1]-game.walked[-1], elapsed)
                if sent:
                    self.assertAlmostEqual(game.sent_at[-1]-game.walked[-1], 1.53)

    def test_ocr_and_release(self):
        # 用真实走门和持键函数。房号消失后松开方向键，后面的新画面走原来的局部 OCR。
        for event in ('游戏窗口不在前台', '按下 F10，停止本次前台操作', '检测到按键或鼠标按下，停止输入。', None):
            with self.subTest(event):
                self.check_walk(event)

    def check_walk(self, event):
        game = walk.InputTest()
        game.setUp()
        native = game.native
        native.hwnd_window, native.target, native.size = NS(hwnd=17), 17, (1920, 1080)
        native.check = lambda: None
        executor = NS(feature_set=None, method=NS(hwnd_window=native.hwnd_window), check_enabled=lambda **kw: None)
        now, calls, rooms = 0., [], []
        numbers = [2, 2, 2, None, None, None, 3, 3, 6, 6]

        def sleep(seconds):
            nonlocal now
            now += seconds

        def check():
            if event and len(calls) == 6:
                if event == '游戏窗口不在前台':
                    raise window_retry.blocked(event)
                raise window_retry.hard_stop(event)

        def capture():
            self.assertFalse(game.keyboard.down)
            calls.append(0)
            self.assertLessEqual(len(calls), len(numbers))
            return np.full((1080, 1920, 3), len(calls), np.uint8)

        def read(frame, **kwargs):
            calls[-1] += 1
            n = numbers[len(calls)-1]
            if n and frame.shape[:2] == (346, 730):
                return [NS(name=f'进度{n}/12'), NS(name='辉煌岁月层级难度III')]
            if n == 2 and frame.shape[:2] == (110, 980):
                return [NS(name=hotel.hotel_door.PROMPT)]
            return []

        def eyes(capture, task, *, shop=None, ahead=None):
            looks = game.ahead('战斗门')
            if not ahead:
                see = lambda: next(looks)
                see.shop = False
                return see
            return game.feed([next(looks), next(looks)] + [hotel_walk.Look(n*.13, n, here=False) for n in range(3, 7)])

        task = NS(config={'旅馆难度': '难度 III'}, executor=executor, next_frame=capture, sleep=sleep, ocr=read,
                  check_exit_policy=check, info_set=lambda k, v: rooms.append(v) if k == '旅馆房间' else None)
        with (patch.object(hotel, 'monotonic', new=lambda: now),
              patch.object(key_runtime, 'monotonic', new=lambda: now), patch.object(key_runtime, 'sleep', new=sleep),
              patch.object(ocr, '_kept', (None, {}, {})),
              patch.object(window_retry, 'INTERRUPTIONS', window_retry.InterruptionLog()),
              patch.object(hotel, 'FrameGate', new=lambda: NS(accept=lambda f, *a, **kw: f)),
              patch.object(hotel, 'DoorEyes', new=eyes),
              patch.object(hotel, 'walk_through', new=lambda *a: hotel_walk.walk_through(*a, wait=sleep)),
              patch.object(hotel.hotel_team.Team, 'entered_room', new=lambda *a: None),
              patch.object(hotel.hotel_fight.RoomPlayer, 'step', new=lambda *a: {'page': 'unknown'}),
              patch.object(hotel.fight_icon, 'visible', new=lambda f: False)):
            args = task, native, NS(assert_valid=lambda: None), NS(assert_clear=lambda: None)
            if event:
                with self.assertRaises(RuntimeError) as caught:
                    hotel.run_hotel(*args)
                self.assertEqual(str(caught.exception), event)
            else:
                self.assertEqual(hotel.run_hotel(*args), CONFLICT)
        self.assertEqual(rooms, ['2/12'] if event else ['2/12', '3/12'])
        self.assertEqual((game.keyboard.presses, game.keyboard.down), (1, set()))
        self.assertEqual(game.held, [False, True, True, False, False, False])
        self.assertEqual(calls, [5, 6, 6, 5, 5, 5] + ([] if event else [5, 12, 5, 1]))
