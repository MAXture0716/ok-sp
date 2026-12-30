"""手机远程谁能进来、能看到什么：配对码、密钥、地址、来源。只在本机开一个临时端口，不碰游戏。"""
import importlib.util
import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace as NS

from src.phone import addresses, files
from src.phone.pairing import CODE_LIFETIME, DEVICES, MAX_ATTEMPTS, Pairing


class PairingTests(unittest.TestCase):
    def setUp(self):
        self.now, self.config = 100, {}
        self.pairing = Pairing(self.config, lambda: self.now)

    def test_a_code_works_once_and_only_the_hash_is_kept(self):
        key, problem = self.pairing.pair(self.pairing.new_code(), '书房平板', 'a')
        self.assertFalse(problem)
        self.assertEqual(self.pairing.find(key)['name'], '书房平板')
        self.assertNotIn(key, json.dumps(self.config))
        self.assertIsNone(self.pairing.current_code())
        self.assertIsNone(self.pairing.pair('000000', 'x')[0])

    def test_a_code_ends_with_time_and_with_wrong_tries(self):
        code = self.pairing.new_code()
        self.now += CODE_LIFETIME
        self.assertIsNone(self.pairing.pair(code, 'x')[0])
        code = self.pairing.new_code()
        wrong = '000000' if code != '000000' else '111111'
        for _ in range(MAX_ATTEMPTS):
            self.assertIsNone(self.pairing.pair(wrong, 'x')[0])
        self.assertIsNone(self.pairing.pair(code, 'x')[0])

    def test_pairing_again_replaces_and_removing_shuts_out(self):
        first = self.pairing.pair(self.pairing.new_code(), 'x', 'same')[0]
        second = self.pairing.pair(self.pairing.new_code(), 'x', 'same')[0]
        self.assertIsNone(self.pairing.find(first))
        self.assertEqual(len(self.config[DEVICES]), 1)
        self.pairing.remove(self.pairing.find(second)['id'])
        self.assertIsNone(self.pairing.find(second))
        for nonsense in ('', None, 'x' * 500):
            self.assertIsNone(self.pairing.find(nonsense))


class AddressTests(unittest.TestCase):
    ADAPTERS = [('以太网', '203.0.113.7'), ('以太网', '192.168.1.5'), ('Tailscale', '100.64.0.1'), ('宽带', '100.64.9.9'),
                ('vEthernet (WSL)', '172.20.0.1'), ('Loopback', '127.0.0.1')]

    def test_only_this_pc_and_tailscale_are_listened_on(self):
        self.assertEqual(addresses.find(self.ADAPTERS), [(addresses.LOCAL, '127.0.0.1'), (addresses.TAILSCALE, '100.64.0.1')])

    def test_only_neighbours_are_answered(self):
        self.assertTrue(addresses.allowed('100.64.0.1', '100.100.1.1'))
        self.assertTrue(addresses.allowed('127.0.0.1', '127.0.0.1'))
        for own, client in (('100.64.0.1', '192.168.1.9'), ('192.168.1.5', '192.168.1.9'), ('127.0.0.1', '100.64.0.2'), ('203.0.113.7', '203.0.113.7'), ('', '')):
            self.assertFalse(addresses.allowed(own, client), (own, client))


class Feed:
    def wait(self, after, _patience, _over):
        return '1.1', None if after == '1.1' else {'pc': {'name': '电脑'}}

    def wake(self):
        pass


class Backend:
    name, feed = '电脑', Feed()

    def __init__(self):
        self.pictures, self.refuses = 0, ''

    def picture(self):
        self.pictures += 1
        self.meanwhile()
        if self.refuses:
            raise ValueError(self.refuses)
        return {'at': 'x', 'image': 'data:image/jpeg;base64,'}

    def meanwhile(self):
        """取画面的时候，电脑上发生的事。"""


@unittest.skipUnless(all(importlib.util.find_spec(name) for name in ('uvicorn', 'starlette')), '需要助手自带的网络库')
class ServerTests(unittest.TestCase):
    def setUp(self):
        from src.phone.server import PhoneServer
        self.backend, self.pairing = Backend(), Pairing({})
        self.server = PhoneServer(self.backend, self.pairing, [(addresses.LOCAL, '127.0.0.1')], 0)
        self.addCleanup(self.server.close)
        self.host = f'127.0.0.1:{self.server.port}'

    def ask(self, method, path, body=None, key=None, **headers):
        line = HTTPConnection('127.0.0.1', self.server.port, timeout=10)
        self.addCleanup(line.close)
        line.putrequest(method, path, skip_host='Host' in headers)
        content = b'' if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
        for name, value in {**headers, **({'Authorization': f'Bearer {key}'} if key else {}), 'Content-Length': str(len(content))}.items():
            line.putheader(name, value)
        line.endheaders(content)
        reply = line.getresponse()
        return reply.status, reply.read(), reply.headers

    def paired(self):
        status, body, _ = self.ask('POST', '/v1/pair', {'code': self.pairing.new_code(), 'name': '平板'})
        self.assertEqual(status, 200)
        return json.loads(body)['key']

    def test_nothing_is_told_without_a_key(self):
        for method, path in (('GET', '/v1/state'), ('GET', '/v1/picture'), ('POST', '/v1/leave')):
            for key in (None, 'f' * 64):
                status, body, _ = self.ask(method, path, {}, key)
                self.assertEqual(status, 401)
                self.assertTrue(json.loads(body)['forgotten'])
        self.assertFalse(self.backend.pictures)

    def test_a_paired_device_sees_until_it_leaves(self):
        key = self.paired()
        self.assertEqual(json.loads(self.ask('GET', '/v1/state?after=', key=key)[1])['snapshot']['pc']['name'], '电脑')
        self.assertNotIn('snapshot', json.loads(self.ask('GET', '/v1/state?after=1.1', key=key)[1]))
        self.assertTrue(json.loads(self.ask('GET', '/v1/picture', key=key)[1])['image'])
        self.backend.refuses = '没能遮住 UID，这张画面不发。'
        self.assertEqual(json.loads(self.ask('GET', '/v1/picture', key=key)[1]), {'ok': False, 'error': self.backend.refuses})
        self.ask('POST', '/v1/leave', {}, key)
        self.assertEqual(self.ask('GET', '/v1/state', key=key)[0], 401)

    def test_a_device_removed_while_it_waits_is_told_at_once(self):
        waiting = threading.Event()

        def wait(_after, _patience, over):
            waiting.set()
            end = time.monotonic() + 5
            while not over() and time.monotonic() < end:
                time.sleep(.01)
            return '1.2', {'pc': {'name': '电脑'}}
        self.backend.feed = NS(wait=wait, wake=lambda: None)
        key, began = self.paired(), time.monotonic()
        threading.Thread(target=lambda: (waiting.wait(5), self.pairing.remove(self.pairing.find(key)['id']))).start()
        status, body, _ = self.ask('GET', '/v1/state?after=1.1', key=key)
        self.assertEqual((status, json.loads(body)['forgotten']), (401, True))
        self.assertNotIn('snapshot', json.loads(body))
        self.assertLess(time.monotonic() - began, 2)

    def test_a_device_removed_while_its_picture_is_taken_gets_none(self):
        for self.backend.refuses in ('', '这一帧没能遮住 UID'):  # 没取成的原因也不告诉它
            key, before = self.paired(), self.backend.pictures
            self.backend.meanwhile = lambda: self.pairing.remove(self.pairing.find(key)['id'])
            status, body, _ = self.ask('GET', '/v1/picture', key=key)
            self.assertEqual((status, self.backend.pictures - before), (401, 1))
            self.assertTrue(json.loads(body)['forgotten'])
            self.assertNotIn('image', json.loads(body))
            self.assertNotIn(self.backend.refuses or 'image', body.decode())

    def test_there_is_nothing_to_operate_the_pc_with(self):
        key = self.paired()
        for method, path in (('POST', '/v1/command'), ('POST', '/v1/state'), ('POST', '/v1/picture'), ('PUT', '/v1/state'), ('DELETE', '/v1/leave')):
            self.assertEqual(self.ask(method, path, {'cmd': 'run'}, key)[0], 404, (method, path))
        self.assertFalse(self.backend.pictures)

    def test_other_pages_and_borrowed_names_are_refused(self):
        key = self.paired()
        for headers in ({'Origin': 'https://example.com'}, {'Origin': f'http://127.0.0.1:{self.server.port + 1}'}, {'Origin': 'null'}, {'Host': 'example.com'},
                        {'Host': f'example.com:{self.server.port}'}):
            self.assertEqual(self.ask('GET', '/v1/picture', key=key, **headers)[0], 403, headers)
        self.assertFalse(self.backend.pictures)
        self.assertEqual(self.ask('GET', '/v1/picture', key=key, Origin=f'http://{self.host}')[0], 200)

    def test_strange_bodies_and_paths_do_no_harm(self):
        self.assertEqual(self.ask('POST', '/v1/pair', b'x' * 5000)[0], 413)
        for body in (b'[]', b'\xff\xfe', b'[' * 2000, b'{"code": null, "name": [], "device": {}}'):
            self.assertFalse(json.loads(self.ask('POST', '/v1/pair', body)[1])['ok'])
        key = self.paired()
        for path in ('/../configs/x.json', '/%2e%2e/main.py', '/src/../../main.py', '/src/app.js.bak', '/nope'):
            self.assertIn(self.ask('GET', path, key=key)[0], (401, 404), path)

    def test_the_page_may_not_be_framed_and_takes_nothing_from_outside(self):
        status, body, headers = self.ask('GET', '/')
        self.assertEqual(status, 200)
        self.assertIn("frame-ancestors 'none'", headers['Content-Security-Policy'])
        self.assertIn("default-src 'self'", headers['Content-Security-Policy'])
        self.assertNotIn(b'http://', body)
        self.assertEqual(self.ask('GET', '/', **{'If-None-Match': headers['ETag']})[0], 304)

    def test_closing_ends_the_thread_and_frees_the_port(self):
        from src.phone.server import PhoneServer
        port = self.server.port
        self.server.close()
        self.assertFalse(any(thread.name == 'PhoneServer' for thread in threading.enumerate()))
        again = PhoneServer(self.backend, self.pairing, [(addresses.LOCAL, '127.0.0.1')], port)
        self.addCleanup(again.close)
        self.assertEqual(again.port, port)


if __name__ == '__main__':
    unittest.main()

@unittest.skipUnless(shutil.which('node'), '需要 Node.js')
class PageTests(unittest.TestCase):
    def test_late_answers_of_an_old_pairing_count_for_nothing(self):
        """不开浏览器，用 Node 跑网页自己的脚本，由 phone_web.mjs 决定每个请求什么时候回答。"""
        with tempfile.TemporaryDirectory() as folder:
            shutil.copytree(files.FOLDER / 'src', Path(folder, 'src'))
            Path(folder, 'package.json').write_text('{"type": "module"}', encoding='utf-8')
            run = subprocess.run([shutil.which('node'), str(Path(__file__).with_name('phone_web.mjs')), folder],
                                 capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn('pass 7', run.stdout)
