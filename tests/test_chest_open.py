"""#189 单个宝箱的目标跟踪、一次操作和结果核验。

网关、待核验记录、租约、取帧检查和持键都是真实实现；只替换画面识别结果和键盘。
画面内容全部是假设的输入，不代表游戏里的样子。
"""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from src.daily_flow import key_runtime
from src.daily_flow.actions import ActionGateway, WindowLeaseManager
from src.daily_flow.journal import ActionJournal, PendingOperationError, list_pending_records
from src.daily_flow.modules.exploration import chest_open as co
from src.daily_flow.modules.exploration.chest_open import Chest, Prompt, State, View, open_once
from src.daily_flow.window_retry import INTERRUPTIONS, WindowTemporarilyBlocked, blocked, hard_stop

ROOT = Path(__file__).resolve().parents[1]
XS = (300, 420, 540)  # 三个相邻目标，间距 120、宽 100
MIDDLE = (470, 440)


class Stopped(Exception):
    """模拟 OK 停止任务时抛出的异常。"""


def view(*states, owner=1, dx=0, xs=XS, page=co.WORLD, reward=co.NONE, reward_owner=None, **prompt):
    chests = tuple(Chest((x + dx, 400, 100, 80), state) for x, state in zip(xs, states or (State.UNOPENED,) * 3))
    fields = {'owner': owner, 'opens_chest': True, 'key': 'f', 'free': True, **prompt}
    return View(page, chests, Prompt(**fields), reward, reward_owner)


U, O, R, X = State.UNOPENED, State.OPENED, State.RESTRICTED, State.UNKNOWN
READY = view()
PANS = (10, 60, 81, 100, 110, 115, 125, 140, 159, 165)  # 间距 120


def after(*states, reward=co.NONE, owner=1, **kwargs):
    """操作后的画面：没有提示。"""
    seen = view(*(states or (U, O, U)), reward=reward, reward_owner=owner, **kwargs)
    return View(seen.page, seen.chests, None, seen.reward, seen.reward_owner)


def panned(pixels, *states, **kwargs):
    """镜头平移 pixels，同时一个箱子移出、另一个移入：画面里仍是三个，序号 1 已是旁边那个。"""
    return view(*states, xs=tuple(x - pixels + 120 for x in XS), **kwargs)


class Keyboard:
    def __init__(self):
        self.events, self.on_press = [], None

    def press(self, code):
        self.events.append(('down', code))
        if self.on_press:
            self.on_press()

    def release(self, code):
        self.events.append(('up', code))


class Driver:
    """用真实 hold_keys 按键；guard 与实机输入一样在持键期间反复检查。"""
    pending = None
    size = (1920, 1080)

    def __init__(self, scene):
        self.scene, self.boxes = scene, []

    def send(self, action, boxes):
        self.scene.record_at_send = json.loads(self.scene.journal.path.read_text(encoding='utf8'))
        self.boxes.append(tuple(boxes))
        self.scene.sent = True
        with patch.object(key_runtime, 'sleep', new=lambda seconds: None):
            key_runtime.hold_keys(lambda key: (self.scene.keyboard, key), (action,), .001, self.scene.check)


class Scene(unittest.TestCase):
    def setUp(self):
        INTERRUPTIONS.clear()
        self.addCleanup(INTERRUPTIONS.clear)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.journal = ActionJournal(Path(folder.name) / 'daily-pending.json', Path(folder.name) / 'estate-pending.txt')
        self.leases = WindowLeaseManager()
        self.lease = self.leases.acquire()
        self.addCleanup(self.lease.release)
        self.keyboard, self.sent, self.fault, self.record_at_send = Keyboard(), False, None, None
        self.reads = self.reads_after = 0
        self.sleeps, self.shape = [], (1080, 1920, 3)

    def check(self):
        if self.fault:
            raise self.fault()

    def play(self, before, afterwards=(), *, target_id='box-2', at=MIDDLE, key='f', on_read=None, repeat=False):
        """before 为操作前的画面，afterwards 为操作后的画面，各自放完后停在最后一张。"""
        queues = {False: list(before), True: list(afterwards)}
        executor = NS(_last_frame_time=100.0)
        self.sent, cached = False, NS(shape=self.shape)

        def next_frame():
            executor._last_frame_time += 1
            return cached if repeat else NS(shape=self.shape)

        def recognise(frame):
            self.reads += 1
            self.reads_after += self.sent
            queue = queues[self.sent]
            seen = queue.pop(0) if len(queue) > 1 else queue[0]
            if on_read:
                on_read(self)
            return seen
        task = NS(next_frame=next_frame, executor=executor, sleep=self.sleeps.append,
                  check_runtime=lambda: None)
        self.driver = Driver(self)
        self.gateway = ActionGateway(task, self.journal)
        return open_once(task, self.gateway, self.lease, self.driver, recognise,
                         target_id=target_id, at=at, key=key, check=self.check)

    @property
    def presses(self):
        return [code for kind, code in self.keyboard.events if kind == 'down']

    def assert_released(self):
        self.assertEqual(self.keyboard.events, [('down', 'f'), ('up', 'f')])

    def assert_untouched(self, result):
        self.assertEqual(self.keyboard.events, [])
        self.assertFalse(result.pressed or result.opened or result.pending)
        self.assertFalse(self.journal.has_pending())


class BeforePressTests(Scene):
    def test_confirmed_target_is_pressed_once_with_record_written_first(self):
        result = self.play([READY], [after(reward=co.RECEIVED)])
        self.assert_released()
        self.assertEqual((result.target_id, result.pressed, result.opened, result.reward, result.pending),
                         ('box-2', True, True, co.RECEIVED, False))
        self.assertEqual(self.record_at_send['action_id'], 'open-box-2')
        self.assertEqual(self.driver.boxes, [((420, 400, 100, 80),)])
        self.assertFalse(self.journal.has_pending())

    def test_each_missing_or_conflicting_fact_blocks_the_press(self):
        cases = {
            '默认全部未知': View(),
            '目标状态未知': view(U, X, U),
            '提示归属未知': view(owner=None),
            '提示属于左邻': view(owner=0),
            '提示属于右邻': view(owner=2),
            '归属序号越界': view(owner=7),
            '通用提示、NPC、采集物、传送点或解谜': view(opens_chest=False),
            '没有提示': after(U, U, U),
            '按键不符': view(key='e'),
            '付费或费用未知': view(free=False),
            '战斗': view(page='battle'),
            '误开菜单': view(page='menu'),
            '页面未知': view(page='unknown'),
            '已有奖励反馈': view(reward=co.SHOWN),
            '奖励反馈读不出': view(reward=co.UNKNOWN),
        }
        for name, seen in cases.items():
            with self.subTest(name):
                self.assert_untouched(self.play([seen], [after(reward=co.RECEIVED)]))
                if seen.chests:  # 对照：同一画面补齐证据后确实会按
                    self.play([seen, READY], [after(reward=co.RECEIVED)])
                    self.assert_released()
                    self.keyboard.events.clear()

    def test_defaults_are_unknown(self):
        self.assertEqual(Chest((0, 0, 1, 1)).state, State.UNKNOWN)
        self.assertEqual(Prompt(), Prompt(None, False, '', False))
        self.assertEqual(View(), View('unknown', (), None, co.UNKNOWN, None))

    def test_opened_or_restricted_target_is_reported_without_press(self):
        self.assertIn('已开', self.play([view(U, O, U)]).reason)
        self.assertIn('受限', self.play([view(U, R, U)]).reason)
        self.assertEqual(self.keyboard.events, [])

    def test_flickering_evidence_never_reaches_two_frames_in_a_row(self):
        flicker = [READY, view(owner=None)] * co.CONFIRM_BUDGET
        self.assert_untouched(self.play(flicker))

    def test_position_must_match_exactly_one_target(self):
        self.assert_untouched(self.play([READY], at=(10, 10)))
        for owner in (0, 1):
            self.assert_untouched(self.play([view(xs=(300, 380, 540), owner=owner)], at=(390, 440)))

    def test_target_lost_while_confirming_does_not_fall_back_to_a_neighbour(self):
        for pixels in PANS:
            with self.subTest(pixels):
                seen = panned(pixels)
                self.assert_untouched(self.play([READY, seen, seen, seen], [after(reward=co.RECEIVED)]))

    def test_camera_must_stay_within_a_few_pixels_of_the_first_frame(self):
        self.assert_untouched(self.play([READY, view(owner=None, dx=3), view(owner=None, dx=6), view(dx=6)]))
        self.assert_untouched(self.play([READY, View(co.WORLD, tuple(
            Chest((x, 400, 100, 90), U) for x in XS), READY.prompt, co.NONE)]))
        self.assertTrue(self.play([READY, view(dx=4)], [after(reward=co.RECEIVED)]).opened)

    def test_any_change_around_the_target_means_lost(self):
        for name, seen in {'少了一个': view(U, U, xs=XS[:2]), '多了一个': view(U, U, U, U, xs=XS + (900,)),
                           '次序变了': view(xs=(420, 300, 540)), '旁边变成已开': view(U, U, O),
                           '旁边读不出': view(X, U, U)}.items():
            with self.subTest(name):
                self.assert_untouched(self.play([READY, seen, READY]))

    def test_known_limit_exact_one_spacing_pan_needs_a_neighbour_difference(self):
        # 仅凭位置分不清：平移量与间距相差几个像素以内、间距和大小相同、状态也相同。接入前须有画面证据补上。
        self.assertTrue(self.play([READY, panned(120)], [panned(120, U, O, U, reward=co.RECEIVED, reward_owner=1)]).pressed)
        self.keyboard.events.clear()
        self.assert_untouched(self.play([view(O, U, U), panned(120, U, U, U)]))

    def test_last_fresh_frame_must_still_show_the_same_target_and_prompt(self):
        for name, last in {'提示换到旁边': view(owner=2), '提示消失': after(U, U, U), '平移到旁边': panned(100), '旁边变了': view(U, U, O),
                           '少了一个': view(U, U, xs=XS[:2]), '误开菜单': view(page='menu'), '刚变成已开': view(U, O, U),
                           '内容变了': view(opens_chest=False), '按键变了': view(key='e')}.items():
            with self.subTest(name):
                with self.assertRaisesRegex(RuntimeError, '本次未发送'):
                    self.play([READY, READY, last], [after(reward=co.RECEIVED)])
                self.assertEqual(self.keyboard.events, [])
                self.assertFalse(self.journal.has_pending())

    def test_pan_between_confirmation_and_the_last_frame_is_refused(self):
        for pixels in PANS:
            with self.subTest(pixels), self.assertRaisesRegex(RuntimeError, '本次未发送'):
                self.play([READY, READY, panned(pixels)], [after(reward=co.RECEIVED)])
            self.assertEqual((self.keyboard.events, self.journal.has_pending()), ([], False))

    def slow(self, seconds):
        now = [0.]

        def on_read(scene):
            scene.gateway.clock = lambda: now[0]
            now[0] += seconds if scene.reads == 3 else 0
        self.reads = 0
        return self.play([READY], [after(reward=co.RECEIVED)], on_read=on_read)

    def test_stale_last_frame_is_not_acted_on(self):
        with self.assertRaisesRegex(RuntimeError, '动作超时，未发送'):
            self.slow(1.2)
        self.assertEqual((self.keyboard.events, self.journal.has_pending()), ([], False))
        self.assertTrue(self.slow(.5).opened)

    def test_two_confirmations_and_one_last_frame_spaced_in_time(self):
        self.play([READY], [after(reward=co.RECEIVED)])
        self.assertEqual(self.reads - self.reads_after, 3)
        self.assertEqual(self.sleeps, [.15] * 3)  # 两张确认之间一次，核验两次

    def test_position_on_the_edge(self):
        self.assert_untouched(self.play([READY], at=(520, 440)))
        self.assert_untouched(self.play([READY], at=(470, 480)))
        self.assertTrue(self.play([READY], [after(reward=co.RECEIVED)], at=(420, 400)).pressed)

    def test_empty_or_non_text_key_is_refused(self):
        for bad in ('', ' ', None, 70):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.play([view(key=bad)], key=bad)
        self.assertEqual((self.keyboard.events, self.reads), ([], 0))

    def test_only_true_counts_as_a_confirmed_fact(self):
        for bad in ('unknown', 1, None):
            for fact in ('free', 'opens_chest'):
                with self.subTest(fact, value=bad):
                    self.assert_untouched(self.play([view(**{fact: bad})]))

    def test_frame_must_match_the_bound_client_size(self):
        self.shape = (720, 1280, 3)
        with self.assertRaisesRegex(RuntimeError, '与绑定客户区'):
            self.play([READY])
        self.assertEqual((self.keyboard.events, self.reads), ([], 0))

    def test_repeated_frame_object_is_not_a_second_confirmation(self):
        with self.assertRaisesRegex(RuntimeError, '重复画面对象'):
            self.play([READY], repeat=True)
        self.assertEqual(self.keyboard.events, [])

    def test_identifier_that_could_not_be_reviewed_later_is_refused(self):
        for bad in ('', '宝箱', 'a' * 40, 'box-123456', 'a/b'):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.play([READY], target_id=bad)
        self.assertEqual((self.keyboard.events, self.reads), ([], 0))


class ResultTests(Scene):
    def assert_kept(self, result, *, opened, reward):
        self.assertEqual((result.pressed, result.opened, result.reward, result.pending), (True, opened, reward, True))
        self.assert_released()
        record, = list_pending_records(self.journal)
        self.assertEqual(record.operation, 'exploration:open-box-2')
        self.assertTrue(record.archivable)
        self.assertIn('结果不明', record.status)

    def test_nothing_weaker_than_the_same_target_opened_counts(self):
        gone = View(co.WORLD, tuple(Chest((x, 400, 100, 80), U) for x in (300, 540)), None, co.NONE, None)
        for name, seen in {'只有提示消失': after(U, U, U), '目标状态读不出': after(U, X, U),
                           '旁边的变成已开': after(O, U, O), '目标消失': gone, '误开菜单': after(page='menu'),
                           '奖励归属未知': after(U, X, U, reward=co.RECEIVED, owner=None),
                           '奖励属于旁边': after(U, X, U, reward=co.RECEIVED, owner=0),
                           '误开的页面上出现奖励': after(U, X, U, page='reward', reward=co.RECEIVED),
                           '全部未知': View()}.items():
            with self.subTest(name):
                self.assert_kept(self.play([READY], [seen]), opened=False, reward=co.UNKNOWN)
                self.keyboard.events.clear()
                self.journal.path.unlink()

    def test_opened_and_reward_are_reported_separately(self):
        for name, seen, opened, reward in (
                ('已开，没有奖励证据', after(), True, co.UNKNOWN),
                ('已开，只看到奖励展示', after(reward=co.SHOWN), True, co.SHOWN),
                ('奖励到账，箱子读不出', after(U, X, U, reward=co.RECEIVED), False, co.RECEIVED)):
            with self.subTest(name):
                self.assert_kept(self.play([READY], [seen]), opened=opened, reward=reward)
                self.keyboard.events.clear()
                self.journal.path.unlink()

    def test_pan_onto_an_open_neighbour_after_the_press_is_not_success(self):
        for pixels in PANS:
            with self.subTest(pixels):
                seen = panned(pixels, U, O, U, reward=co.RECEIVED, reward_owner=1)
                self.assert_kept(self.play([view(U, U, O)], [seen]), opened=False, reward=co.UNKNOWN)
                self.assert_kept_and_reset()

    def test_neighbour_that_was_already_open_proves_nothing(self):
        self.assert_kept(self.play([view(O, U, U)], [after(O, X, U)]), opened=False, reward=co.UNKNOWN)

    def test_changed_surroundings_after_the_press_are_not_success(self):
        for name, seen in {'旁边也变了': after(U, O, O, reward=co.RECEIVED),
                           '正好平移一个间距': panned(120, U, O, U, reward=co.RECEIVED, reward_owner=1)}.items():
            with self.subTest(name):
                self.assert_kept(self.play([view(U, U, O) if '平移' in name else READY], [seen]),
                                 opened=False, reward=co.UNKNOWN)
                self.assert_kept_and_reset()

    def assert_kept_and_reset(self):
        self.keyboard.events.clear()
        self.journal.path.unlink()

    def test_received_is_not_downgraded_by_a_later_display(self):
        got, shown = after(U, X, U, reward=co.RECEIVED), after(U, X, U, reward=co.SHOWN)
        self.assert_kept(self.play([READY], [got, got, shown]), opened=False, reward=co.RECEIVED)

    def test_single_frame_of_evidence_is_not_enough(self):
        self.assert_kept(self.play([READY], [after(reward=co.RECEIVED), after(U, X, U)]), opened=False,
                         reward=co.UNKNOWN)

    def test_evidence_must_be_consecutive(self):
        flicker = [after(reward=co.RECEIVED), after(U, X, U)] * co.VERIFY_BUDGET
        self.assert_kept(self.play([READY], flicker), opened=False, reward=co.UNKNOWN)

    def test_opened_then_unopened_is_a_contradiction(self):
        self.assert_kept(self.play([READY], [after(), after(), after(U, U, U)]), opened=False, reward=co.UNKNOWN)

    def test_restricted_after_the_press_is_a_contradiction(self):
        # 操作前确认是可直接打开的箱子，操作后却读成受限：读数互相矛盾，不能清除记录。
        got = dict(reward=co.RECEIVED)
        for name, frames in {
                '看似已开之后': [after(), after(), after(U, R, U, **got), after(U, R, U, **got)],
                '已开之前': [after(U, R, U), after(**got), after(**got)],
                '只出现一帧': [after(), after(), after(U, R, U), after(**got), after(**got)]}.items():
            with self.subTest(name):
                self.keyboard = Keyboard()
                self.journal.path.unlink(missing_ok=True)
                result = self.play([READY], frames)
                self.assert_released()
                self.assertEqual((result.opened, result.pending), (False, True))
                self.assertTrue(self.journal.has_pending())

    def test_opened_survives_later_loss_of_tracking(self):
        self.assert_kept(self.play([READY], [after(), after(), View()]), opened=True, reward=co.UNKNOWN)

    def test_verification_is_bounded_and_never_resends(self):
        self.play([READY], [view()])  # 提示一直还在，也不再按
        self.assertEqual(self.reads_after, co.VERIFY_BUDGET)
        self.assert_released()

    def test_unknown_result_blocks_every_later_target(self):
        self.play([READY], [after(U, X, U)])
        kept = self.journal.path.read_bytes()
        for target, at in (('box-2', MIDDLE), ('box-3', (590, 440))):
            with self.assertRaises(PendingOperationError):
                self.play([view(owner=2)], target_id=target, at=at)
        self.assert_released()
        self.assertEqual(self.journal.path.read_bytes(), kept)

    def test_three_neighbours_one_after_another(self):
        states = [U, U, U]
        for index, x in enumerate(XS):
            before = view(*states, owner=index)
            states[index] = O
            result = self.play([before], [after(*states, reward=co.RECEIVED, owner=index)],
                               target_id=f'box-{index}', at=(x + 50, 440))
            self.assertEqual((result.target_id, result.opened, result.pending), (f'box-{index}', True, False))
            self.assertEqual(self.driver.boxes, [((x, 400, 100, 80),)])
        self.assertEqual(self.presses, ['f'] * 3)
        # 已处理的那个：提示还指着它也不再按。
        self.assertIn('已开', self.play([view(*states)]).reason)
        self.assertEqual(self.presses, ['f'] * 3)


class InterruptionTests(Scene):
    FAULTS = {'F10 或用户接管': (lambda: hard_stop('按下 F10，停止本次前台操作'), RuntimeError),
              '失焦': (lambda: blocked('所选窗口不在前台，已停止输入。'), WindowTemporarilyBlocked),
              '任务停止': (lambda: Stopped('停止'), Stopped)}

    def each(self):
        for name, (fault, kind) in self.FAULTS.items():
            with self.subTest(name):
                self.fault = None
                self.keyboard = Keyboard()
                self.journal.path.unlink(missing_ok=True)
                yield fault, kind

    def test_before_the_press_nothing_is_sent_or_recorded(self):
        for fault, kind in self.each():
            for stop_at in (1, 2, 3):  # 首次读取、连续确认、发送前复读
                self.fault, self.reads = None, 0
                with self.assertRaises(kind):
                    self.play([READY], on_read=lambda s: setattr(s, 'fault', fault if s.reads == stop_at else None))
                self.assertEqual((self.keyboard.events, self.journal.has_pending()), ([], False))

    def test_while_holding_the_key_is_released_and_the_record_kept(self):
        for fault, kind in self.each():
            self.keyboard.on_press = lambda: setattr(self, 'fault', fault)
            with self.assertRaises(kind):
                self.play([READY], [after(reward=co.RECEIVED)])
            self.assert_released()
            self.assertEqual(self.reads_after, 0)
            self.assertIn('发送异常', json.loads(self.journal.path.read_text(encoding='utf8'))['uncertain'])

    def test_while_verifying_the_record_is_kept_and_evidence_not_used(self):
        for fault, kind in self.each():
            with self.assertRaises(kind):
                self.play([READY], [after(reward=co.RECEIVED)],
                          on_read=lambda s: setattr(s, 'fault', fault if s.sent else None))
            self.assert_released()
            self.assertIn('核验中断', json.loads(self.journal.path.read_text(encoding='utf8'))['uncertain'])

    def test_stop_before_the_first_frame_reads_nothing(self):
        self.fault = Stopped
        with self.assertRaises(Stopped):
            self.play([READY])
        self.assertEqual((self.reads, self.keyboard.events), (0, []))

    def test_run_ending_after_the_press_keeps_the_record(self):
        def cancel():
            raise Stopped
        for name, end in {'总超时': lambda s: setattr(s.gateway, 'deadline', 0),
                          '租约失效': lambda s: s.lease.release(),
                          '任务停止': lambda s: setattr(s.gateway.task, 'check_runtime', cancel)}.items():
            with self.subTest(name):
                self.keyboard, self.reads_after = Keyboard(), 0
                self.lease.release()
                self.lease = self.leases.acquire()
                self.addCleanup(self.lease.release)
                self.journal.path.unlink(missing_ok=True)
                with self.assertRaises((RuntimeError, Stopped)):
                    self.play([READY], [after(reward=co.RECEIVED)], on_read=lambda s: s.sent and end(s))
                self.assert_released()
                self.assertEqual(self.reads_after, 1)
                self.assertIn('核验中断', json.loads(self.journal.path.read_text(encoding='utf8'))['uncertain'])

    def test_run_ending_while_the_deciding_frame_is_recognised_keeps_the_record(self):
        # 第二张证据帧还在识别时任务停止、租约失效或超时：这张证据不能用来清除记录。
        def cancel():
            raise Stopped
        for name, end in {'总超时': lambda s: setattr(s.gateway, 'deadline', 0),
                          '租约失效': lambda s: s.lease.release(),
                          '任务停止': lambda s: setattr(s.gateway.task, 'check_runtime', cancel)}.items():
            with self.subTest(name):
                self.keyboard, self.reads_after = Keyboard(), 0
                self.lease.release()
                self.lease = self.leases.acquire()
                self.addCleanup(self.lease.release)
                self.journal.path.unlink(missing_ok=True)
                with self.assertRaises((RuntimeError, Stopped)):
                    self.play([READY], [after(reward=co.RECEIVED)], on_read=lambda s: s.reads_after == 2 and end(s))
                self.assert_released()
                self.assertEqual(self.reads_after, 2)
                self.assertIn('核验中断', json.loads(self.journal.path.read_text(encoding='utf8'))['uncertain'])

    def test_lost_lease_or_expired_run_stops_before_the_press(self):
        self.lease.release()
        with self.assertRaisesRegex(RuntimeError, '租约已失效'):
            self.play([READY])
        self.lease = self.leases.acquire()
        self.addCleanup(self.lease.release)
        with self.assertRaisesRegex(RuntimeError, '总超时'):
            self.play([READY], on_read=lambda s: setattr(s.gateway, 'deadline', 0))
        self.assertEqual((self.keyboard.events, self.journal.has_pending()), ([], False))


class NotWiredTests(unittest.TestCase):
    @staticmethod
    def mentions(word):
        files = [ROOT / 'main.py', *(ROOT / 'src').rglob('*.py')]
        return {path.name for path in files if word in path.read_text(encoding='utf8')} - {word + '.py'}

    def test_nothing_in_the_app_refers_to_the_module(self):
        self.assertIn('pc_cycle.py', self.mentions('roam_paging'))  # 对照：同样的查找能发现已接入的模块
        self.assertEqual(self.mentions('chest_open'), set())


if __name__ == '__main__':
    unittest.main()
