"""手机远程显示什么：任务怎么停下的、现在是不是在等人、画面有没有遮住 UID、网页文件齐不齐。全用替身。"""
import importlib.util
import re
import socket
import threading
import time
import unittest
from http.client import HTTPConnection
from types import SimpleNamespace as NS
from unittest.mock import patch

from src.phone.runs import NOT_IN, Runs, ending
from src.phone.server import text_of
from src.phone.state import StateFeed

HAS_OK = importlib.util.find_spec('ok') is not None
HEADLINE = '希尔伯特旅馆 · 找门｜没看清：等不到画面｜建议：重新开始'


def job(name, cls='HotelTask', **more):
    return type(cls, (), {})(), {'name': name, 'start_time': 0, 'running': False, 'enabled': False, 'paused': False, 'info': {}, **more}


class EndingTests(unittest.TestCase):
    def test_the_own_words_of_the_task_come_first(self):
        self.assertEqual(ending(NS(info={'结果': HEADLINE}), 'Timeout'), HEADLINE)
        self.assertEqual(ending(NS(info={'结论': '一键日常 · 邮件｜失败：x', '结果': '抓到 3 个'})), '一键日常 · 邮件｜失败：x')

    def test_without_them_the_way_it_ended_is_said(self):
        self.assertEqual(ending(NS(info={'结果': '抓到 3 个'})), '抓到 3 个')
        self.assertEqual(ending(NS(info={'结果': '抓到 3 个'}), '等不到画面'), '等不到画面')
        self.assertEqual(ending(NS(info={'结果': '抓到 3 个'}), None), '停下了。抓到 3 个')
        self.assertEqual(ending(NS(info=None)), '做完了。')


@unittest.skipUnless(HAS_OK, '需要 OK')
class RunsTests(unittest.TestCase):
    def setUp(self):
        self.tasks = []
        for name, cls in (('希尔伯特旅馆', 'HotelTask'), ('启动白银之城', 'LauncherTask')):
            task, values = job(name, cls)
            vars(task).update(values)
            self.tasks.append(task)
        self.hotel, self.launcher = self.tasks
        self.executor, self.controller = NS(onetime_tasks=self.tasks, current_task=None), NS(is_task_pending=lambda task: task in self.pending)
        self.pending = []
        self.enterContext(patch('ok.og.executor', self.executor, create=True))
        self.enterContext(patch('ok.og.app', NS(start_controller=self.controller), create=True))
        self.runs = Runs()

    def start(self, task, at):
        vars(task).update(start_time=at, running=True, enabled=True, info={})
        self.executor.current_task = task
        self.runs.tick()

    def stop(self, task):
        vars(task).update(running=False, enabled=False)
        self.executor.current_task = None

    def test_a_run_is_followed_to_its_end(self):
        self.runs.tick()
        self.assertIsNone(self.runs.last())
        self.start(self.hotel, 10)
        self.assertIs(self.runs.running(), self.hotel)
        self.assertIsNone(self.runs.last())
        self.stop(self.hotel)
        self.runs.told('等不到画面', '希尔伯特旅馆', True)
        self.runs.tick()
        self.assertEqual((self.runs.running(), self.runs.last()[0], self.runs.last()[2]), (None, self.hotel, '等不到画面'))
        self.start(self.hotel, 20)  # 上一次的出错原因不会算到这一次头上
        self.stop(self.hotel)
        self.runs.tick()
        self.assertEqual(self.runs.last()[2], '做完了。')

    def test_what_ended_before_it_was_switched_on_does_not_count(self):
        self.hotel.start_time = 5
        self.runs.tick()
        self.assertIsNone(self.runs.last())

    def test_a_task_that_only_just_starts_has_not_ended(self):
        self.runs.tick()
        vars(self.hotel).update(start_time=10, enabled=True)
        self.runs.tick()
        self.assertIsNone(self.runs.last())

    def test_entering_the_game_only_counts_when_it_fails(self):
        self.runs.tick()
        self.start(self.launcher, 10)
        self.assertEqual((self.runs.running(), self.runs.launching()), (None, True))
        self.stop(self.launcher)
        self.assertFalse(self.runs.launching())  # OK 没有发「启动结束」也一样
        self.pending.append(self.hotel)
        self.assertTrue(self.runs.launching())
        self.runs.tick()
        self.assertIsNone(self.runs.last())
        self.runs.told('Stopped', '启动白银之城')
        self.assertEqual((self.runs.last()[0], self.runs.last()[2]), (None, NOT_IN))
        self.runs.failed('等待白银之城超时')
        self.runs.told('Stopped', '启动白银之城')
        self.assertEqual(self.runs.last()[2], '等待白银之城超时')

    def launch(self, *alerts, stopped=True):
        """开始启动，画面上依次出现这些提醒，然后没有进入游戏就结束了。"""
        from src import log_overlay
        self.pending.append(self.hotel)
        self.runs.tick()
        for lines in alerts:
            log_overlay.alert(lines, 20.)
            self.runs.tick()
        self.pending.clear()
        if stopped:
            self.runs.told('Stopped', '启动白银之城')
        self.runs.tick()

    def test_a_wrong_window_size_stays_as_the_reason(self):
        from src import log_overlay
        from src.startup_resize import AGAIN, wrong
        self.enterContext(patch.object(log_overlay, '_alert', ((), 0.)))
        waits, parting = ((*wrong((800, 600)), (log_overlay.INFO, f'「分辨率」选 1920×1080，{then}')) for then in ('改好会自动继续', AGAIN))
        for stopped in (True, False):  # OK 不一定发「已停止」
            self.runs = Runs()
            self.launch(waits, parting, stopped=stopped)
            log_overlay.alert((), 0.)  # 电脑上的提醒收起来以后，原因还在
            self.runs.tick()
            self.assertEqual(self.runs.last()[0], None)
            self.assertEqual(self.runs.last()[2], '分辨率不对：现在是 800×600，只认 16:9｜「分辨率」选 1920×1080，' + AGAIN)
        self.runs = Runs()
        self.launch(waits)  # 等的时候自己取消的，不会再自动继续
        self.assertEqual(self.runs.last()[2], '分辨率不对：现在是 800×600，只认 16:9｜' + NOT_IN)

    def test_a_window_put_right_or_an_old_warning_is_no_reason(self):
        from src import log_overlay
        from src.startup_resize import fixed, wrong
        self.enterContext(patch.object(log_overlay, '_alert', ((), 0.)))
        self.launch(wrong((800, 600)), fixed((1920, 1080)), stopped=False)
        self.assertIsNone(self.runs.last())
        log_overlay.alert(wrong((800, 600)), 20.)  # 上一次留在画面上的
        self.launch(stopped=False)
        self.assertIsNone(self.runs.last())


@unittest.skipUnless(HAS_OK, '需要 OK')
class NeedTests(unittest.TestCase):
    def setUp(self):
        from src.phone.service import PhoneService
        self.service = PhoneService.__new__(PhoneService)
        self.running = object()
        self.service.runs = NS(running=lambda: self.running)
        vars(self.service).update(launch=None, launched_at=None, locked=False)

    def test_what_the_task_asks_for_is_passed_on(self):
        from src import log_overlay
        with patch.object(log_overlay, 'alerting', lambda: ((log_overlay.WARN, '请手动走进下一扇门'), (log_overlay.INFO, '进门后松手'))):
            self.assertEqual(self.service._need(), {'title': '请手动走进下一扇门', 'text': '进门后松手'})
            self.running = None
            self.assertIsNone(self.service._need())
        self.running = object()
        with patch.object(log_overlay, 'alerting', lambda: ((log_overlay.GOOD, '已进门'),)):
            self.assertIsNone(self.service._need())

    def test_a_wrong_window_size_is_told_before_any_task_runs(self):
        from src import log_overlay
        from src.startup_resize import wrong
        lines = (*wrong((800, 600)), (log_overlay.INFO, '请在游戏里改'))
        self.running = None
        with patch.object(log_overlay, 'alerting', lambda: lines), patch('src.phone.service.game_open', lambda: True):
            for launched_at in (None, time.monotonic(), time.monotonic() - 60):  # 启动很久了也先说这个
                self.service.launched_at = launched_at
                self.assertEqual(self.service._need(), {'title': '分辨率不对：现在是 800×600，只认 16:9', 'text': '请在游戏里改'}, launched_at)

    def test_a_locked_pc_only_matters_during_a_run(self):
        self.service.locked = True
        self.assertIn('锁屏', self.service._need()['title'])
        self.running = None
        self.assertIsNone(self.service._need())

    def test_a_slow_start_is_told_with_the_words_of_the_launcher(self):
        self.running = None
        vars(self.service).update(launched_at=time.monotonic(), launch='等待登录')
        with patch('src.phone.service.game_open', lambda: False):
            self.assertIsNone(self.service._need())
            self.service.launched_at -= 60
            self.assertEqual(self.service._need()['text'], '等待登录')
        with patch('src.phone.service.game_open', lambda: True):
            self.assertEqual(self.service._need()['title'], '还没进入游戏')


@unittest.skipUnless(HAS_OK, '需要 OK')
class SwitchTests(unittest.TestCase):
    def test_switching_on_while_it_still_closes_is_not_lost(self):
        from src.phone import service
        opened, closing = [], threading.Event()

        class Server:
            failed = []

            def __init__(self, *_more):
                opened.append(self)

            def close(self):
                closing.set()
                time.sleep(.2)

        def wait(what):
            end = time.monotonic() + 5
            while not what() and time.monotonic() < end:
                time.sleep(.01)
            self.assertTrue(what())

        self.enterContext(patch.object(service, 'PhoneServer', Server))
        self.enterContext(patch.object(service.PhoneService, '_tick', lambda _self: None))
        phone = service.PhoneService(threading.Event(), {service.ON: False}, lambda: [])
        phone.apply()
        self.assertIsNone(phone._thread)
        phone.set_on(True)
        wait(lambda: len(opened) == 1)
        phone.set_on(False)
        self.assertTrue(closing.wait(5))
        phone.set_on(True)
        wait(lambda: len(opened) == 2)
        phone.set_on(False)
        wait(lambda: phone._thread is None)
        self.assertIsNone(phone.server)


@unittest.skipUnless(HAS_OK and importlib.util.find_spec('uvicorn'), '需要 OK 和助手自带的网络库')
class RetryTests(unittest.TestCase):
    """Tailscale 的地址用 127.0.0.2 代替，端口先被别人占着。"""

    def setUp(self):
        from src.phone import addresses, service
        self.phone = service.PhoneService(threading.Event(), {service.ON: True}, lambda: list(self.places), addresses.allowed, 0)
        self.places, self.limit = [(addresses.LOCAL, '127.0.0.1'), (addresses.TAILSCALE, '127.0.0.2')], service.RETRIES
        self.other = socket.create_server(('127.0.0.2', 0))
        self.phone._port = self.other.getsockname()[1]
        self.addCleanup(self.other.close)
        self.addCleanup(self.phone._close)
        self.phone._follow_addresses()

    def reachable(self):
        return [address for _, address in self.places if self.answers(address)]

    def answers(self, address):
        try:
            line = HTTPConnection(address, self.phone._port, timeout=5)
            line.request('GET', '/')
            return line.getresponse().status == 200
        except OSError:
            return False
        finally:
            line.close()

    def test_an_address_that_failed_is_tried_again_until_it_opens(self):
        server = self.phone.server
        self.assertEqual([kind for kind, _ in server.urls], ['这台电脑'])
        self.assertIn('Tailscale 127.0.0.2 没能打开', self.phone.status)
        self.assertIn('正在重试', self.phone.status)
        self.phone._follow_addresses()
        self.assertIs(self.phone.server, server)  # 还打不开时，连着的网页不受影响
        self.assertTrue(self.answers('127.0.0.1'))
        self.other.close()
        self.phone._follow_addresses()
        self.assertEqual((self.reachable(), self.phone.status), (['127.0.0.1', '127.0.0.2'], ''))
        server = self.phone.server
        self.phone._follow_addresses()
        self.assertIs(self.phone.server, server)

    def test_it_gives_up_after_a_while_and_says_so(self):
        from src.phone import service
        tried = []
        with patch.object(service, 'problem', lambda *where: tried.append(where) or OSError(10048, '')):
            for _ in range(self.limit + 5):
                self.phone._follow_addresses()
        self.assertEqual(len(tried), self.limit)
        self.assertIn('不再重试', self.phone.status)
        self.assertNotIn('正在重试', self.phone.status)
        self.other.close()
        self.phone._follow_addresses()
        self.assertEqual(self.reachable(), ['127.0.0.1'])
        self.places.pop()  # 地址变了，重新开始算
        self.phone._follow_addresses()
        self.assertIn('Tailscale 没有连接', self.phone.status)

    def test_nothing_is_open_when_every_address_fails_and_it_recovers(self):
        self.places[:] = self.places[1:]
        self.phone._follow_addresses()
        self.assertIsNone(self.phone.server)
        self.assertIn('没能打开', self.phone.status)
        self.other.close()
        self.phone._follow_addresses()
        self.assertEqual((self.reachable(), self.phone.status), (['127.0.0.2'], ''))


class FeedTests(unittest.TestCase):
    def test_waiting_ends_with_the_next_change(self):
        state = {'n': 1}
        feed = StateFeed(lambda: dict(state), again=.05)
        rev, first = feed.wait('', 1, bool)
        self.assertEqual(first, {'n': 1})
        self.assertIsNone(feed.wait(rev, .15, bool)[1])
        threading.Timer(.1, lambda: (state.update(n=2), feed.wake())).start()
        began = time.monotonic()
        after, second = feed.wait(rev, 5, bool)
        self.assertEqual((second, after != rev), ({'n': 2}, True))
        self.assertIsNone(feed.wait(after, 5, lambda: True)[1])  # 设备被移除、服务要关
        self.assertLess(time.monotonic() - began, 1)


@unittest.skipUnless(all(importlib.util.find_spec(name) for name in ('ok', 'cv2', 'numpy')), '需要 OK 和 OpenCV')
class PictureTests(unittest.TestCase):
    def setUp(self):
        import numpy as np
        self.frame = np.zeros((1080, 1920, 3), np.uint8)
        self.frame[1050:1076, 40:235] = 255  # 左下角的 UID

    def test_the_account_number_is_never_on_a_picture(self):
        import cv2
        import numpy as np
        from src.config import build_config
        from src.phone import picture
        self.enterContext(patch('ok.og.config', build_config('SilverPalaceClient-Win64-Shipping.exe', 'UnrealWindow'), create=True))
        seen = cv2.imdecode(np.frombuffer(picture.jpeg(self.frame), np.uint8), cv2.IMREAD_COLOR)
        self.assertLess(int(seen[-40:, :220].max()), 60)
        self.assertTrue(self.frame[1060, 100].all())  # 不改原来那张，任务还在用

    def test_a_large_frame_is_shrunk_before_the_uid_is_covered(self):
        """4K/2K 先缩到发送尺寸再遮：遮挡只处理缩过的画面，UID 同样遮住，原图不被改动。"""
        import cv2
        import numpy as np
        from src.config import build_config
        from src.phone import picture
        from ok.util import blur
        self.enterContext(patch('ok.og.config', build_config('SilverPalaceClient-Win64-Shipping.exe', 'UnrealWindow'), create=True))
        seen_sizes = []
        cover = blur.apply_blur_areas
        def recording(frame, area, algorithm):
            seen_sizes.append(frame.shape[1])
            return cover(frame, area, algorithm)
        self.enterContext(patch('ok.util.blur.apply_blur_areas', recording))
        for width, height in ((2560, 1440), (3840, 2160), (1366, 768)):
            with self.subTest(size=(width, height)):
                frame = np.zeros((height, width, 3), np.uint8)
                k = width / 1920
                frame[int(1050*k):int(1076*k), int(40*k):int(235*k)] = 255  # 左下角的 UID
                seen = cv2.imdecode(np.frombuffer(picture.jpeg(frame), np.uint8), cv2.IMREAD_COLOR)
                self.assertEqual(seen.shape[1], min(width, picture.WIDTH))
                self.assertLess(int(seen[-40:, :220].max()), 60)
                self.assertTrue(frame[int(1060*k), int(100*k)].all())
        self.assertEqual(seen_sizes, [picture.WIDTH, picture.WIDTH, picture.WIDTH])

    def test_the_full_original_uid_box_including_its_edges_is_hidden(self):
        import numpy as np
        from ok.util.blur import get_blur_rects
        from src.config import blur_area
        from src.phone import picture

        self.enterContext(patch('ok.og.config', {'blur_area': blur_area}, create=True))
        self.enterContext(patch('ok.og.global_config', None, create=True))
        # 高度和宽度分开换算。1366 宽时左边界也会混色，1600 宽时底边也会。
        for width, height in ((1280, 720), (1366, 768), (1600, 900), (1920, 1080), (2560, 1440), (3840, 2160)):
            with self.subTest(width=width):
                frame = np.zeros((height, width, 4), np.uint8)
                baseline = picture.jpeg(frame)
                (x, y, w, h), = get_blur_rects(blur_area, width, height)
                frame[y:y+h, x:x+w, :3] = 255
                self.assertTrue(picture.jpeg(frame) == baseline, '遮挡区域的像素影响了发送画面')
                self.assertTrue(frame[y:y+h, x:x+w, :3].all())

    def test_invalid_frame_or_mask_is_not_encoded(self):
        import numpy as np
        from src.phone import picture

        with patch('cv2.imencode') as encode:
            for frame in (None, np.zeros((0, 20, 3), np.uint8), np.zeros((20, 20), np.uint8),
                          np.zeros((8, 12, 2), np.uint8), np.zeros((8, 12, 3), np.float32)):
                with self.assertRaises(picture.NoPicture):
                    picture.jpeg(frame)
            for x in (float('nan'), float('inf'), 2100):
                area = lambda w, h: NS(x=x, y=100, width=12, height=8)
                with patch('ok.og.config', {'blur_area': area}, create=True), self.assertRaises(picture.NoPicture):
                    picture.jpeg(self.frame)
            encode.assert_not_called()

    def test_without_the_cover_there_is_no_picture(self):
        from src.phone import picture

        def broken(_width, _height):
            raise RuntimeError
        for area in (None, broken, lambda _width, _height: []):
            with patch('ok.og.config', {'blur_area': area}, create=True), self.assertRaises(picture.NoPicture):
                picture.jpeg(self.frame)


@unittest.skipUnless(HAS_OK, '需要 OK')
class PictureTimeTests(unittest.TestCase):
    def setUp(self):
        from src.phone.service import PhoneService
        self.taken = []
        method = NS(connected=lambda: True, get_frame=lambda busy_wait=0: self.taken.append(1) or 'fresh')
        self.executor = NS(_last_frame='kept', _last_frame_time=1000.)
        self.enterContext(patch('ok.og.executor', self.executor, create=True))
        self.enterContext(patch('ok.og.device_manager', NS(capture_method=method), create=True))
        self.enterContext(patch('src.phone.picture.jpeg', str.encode))
        self.running, self.service = object(), PhoneService.__new__(PhoneService)
        self.service.runs = NS(running=lambda: self.running, launching=lambda: False)

    def test_a_kept_picture_keeps_the_time_it_was_taken(self):
        first = self.service.picture()
        with patch('time.time', lambda: 5000.):  # 任务暂停了很久，画面没有换过
            self.assertEqual(self.service.picture(), first)
        self.assertEqual(first['at'], text_of(1000.))
        self.executor._last_frame_time = 1003.
        self.assertEqual(self.service.picture()['at'], text_of(1003.))
        self.assertFalse(self.taken)  # 没有为此多截一张

    def test_an_unknown_time_is_not_made_up(self):
        for value in (0, None):
            self.executor._last_frame_time = value
            self.assertIsNone(self.service.picture()['at'])
        del self.executor._last_frame_time
        self.assertIsNone(self.service.picture()['at'])

    def test_without_a_task_a_new_one_is_taken_and_timed(self):
        self.running = None
        with patch('time.time', lambda: 5000.):
            self.assertEqual(self.service.picture()['at'], text_of(5000.))
        self.assertEqual(len(self.taken), 1)


class PageTests(unittest.TestCase):
    def test_every_part_of_the_page_is_there_and_none_comes_from_outside(self):
        from src.phone import files
        served = files.load(files.FOLDER)
        self.assertIn('/', served)
        for path in files.FOLDER.rglob('*.js'):
            for name in re.findall(r"""(?:from|import) '([^']+)'""", path.read_text(encoding='utf-8')):
                found = (path.parent / name).resolve()
                self.assertTrue(name.startswith('.') and found.is_file(), (path.name, name))
        for path, (_, content, _) in served.items():
            outside = re.findall(r'https?://(?!www\.w3\.org/)\S+', content.decode())
            self.assertFalse(outside, path)
        page = served['/index.html'][1].decode()
        for name in re.findall(r'(?:src|href)="([^"]+)"', page):
            self.assertIn('/' + name, served)


if __name__ == '__main__':
    unittest.main()
