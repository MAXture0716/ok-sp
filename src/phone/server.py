"""网络这一层。助手以管理员身份运行，所以没有配对过的一律拒绝。

谁都能打开的只有网页本身，没有密钥时它是空的。别的网页发来的请求按来源和访问的地址拒绝。
密钥放在请求头里，不用 Cookie：同一台电脑上别的端口的网页，浏览器也会替它带上 Cookie。
"""
import asyncio
import json
import logging
import socket
import threading
import time

from src.phone import addresses, files

log = logging.getLogger('ok')
MAX_BODY = 4 * 1024
MAX_CONNECTIONS = 48
PATIENCE = 25  # 没有变化时，最多等这么多秒再回答
FORGOTTEN = 401, {'ok': False, 'forgotten': True, 'error': '电脑不认识这个设备，请重新配对。'}


def text_of(seconds):
    """电脑时钟上的一刻，带时区，精确到秒。"""
    moment = time.localtime(seconds)
    zone = time.strftime('%z', moment)
    return time.strftime('%Y-%m-%dT%H:%M:%S', moment) + f'{zone[:3]}:{zone[3:]}'


def now_text():
    return text_of(time.time())


class TooLarge(Exception):
    pass


def problem(address, port):
    """现在能不能在这个地址上监听：能就是 None，不能就是原因。"""
    try:
        socket.create_server((address, port)).close()
    except OSError as error:
        return error
    return None


class PhoneServer:
    """backend 提供 feed（状态）、picture()（画面）和 name。places 是 addresses.find 的结果。"""

    def __init__(self, backend, pairing, places, port, allowed=addresses.allowed):
        self.backend, self.pairing, self.allowed = backend, pairing, allowed
        self.files = files.load()
        self.places, self.failed, self._sockets, self._hosts = [], [], [], {}
        self._closing = threading.Event()
        for kind, address in places:
            try:
                listening = socket.create_server((address, port))
            except OSError as error:
                self.failed.append((kind, address, error))
                continue
            port = listening.getsockname()[1]  # 测试用 0，让系统挑一个，几个地址用同一个
            self._sockets.append(listening)
            self.places.append((kind, address))
            self._hosts[address] = {f'{address}:{port}', *([f'localhost:{port}'] if kind == addresses.LOCAL else ())}
        self.port, self._server, self._thread = port, None, None
        if not self._sockets:
            raise self.failed[0][2] if self.failed else OSError('没有可以监听的地址')
        import uvicorn
        # log_config=None：uvicorn 自带的日志配置会关掉助手原有的日志。
        self._server = uvicorn.Server(uvicorn.Config(
            self._app, interface='asgi3', log_config=None, access_log=False, lifespan='off', server_header=False,
            limit_concurrency=MAX_CONNECTIONS, timeout_graceful_shutdown=2))
        self._thread = threading.Thread(target=self._serve, name='PhoneServer', daemon=True)
        self._thread.start()

    @property
    def urls(self):
        return [(kind, f'http://{address}:{self.port}') for kind, address in self.places]

    def _serve(self):
        async def main():
            asyncio.get_running_loop().set_exception_handler(_quiet)
            await self._server.serve(sockets=self._sockets)
        try:
            asyncio.run(main())
        except Exception as error:
            log.error('手机远程的服务停了：%s', type(error).__name__)
        finally:
            for one in self._sockets:
                one.close()

    def close(self):
        self._closing.set()
        self.backend.feed.wake()
        self._server.should_exit = True
        self._thread.join(4)

    async def _app(self, scope, receive, send):
        from starlette.requests import Request
        if scope['type'] != 'http':
            return
        request, own = Request(scope, receive), (scope.get('server') or ('',))[0]
        hosts, host = self._hosts.get(own, ()), request.headers.get('host')
        client = request.client.host if request.client else ''
        if not self.allowed(own, client) or host not in hosts or request.headers.get('origin', f'http://{host}') != f'http://{host}':
            await _answer(send, 403, {'ok': False})
            return
        if request.method == 'GET' and (file := self.files.get(request.url.path)):
            await _answer_file(send, file, request.headers.get('if-none-match'))
            return
        try:
            status, reply = await self._handle(request)
        except TooLarge:
            status, reply = 413, {'ok': False}
        except Exception as error:
            log.error('手机远程的请求出错：%s', type(error).__name__)
            status, reply = 500, {'ok': False, 'error': '电脑没能处理这个请求。'}
        await _answer(send, status, reply)

    async def _handle(self, request):
        route = request.method, request.url.path
        if route == ('POST', '/v1/pair'):
            body = await _body(request)
            key, problem = self.pairing.pair(body.get('code', ''), body.get('name', ''), body.get('device', ''))
            return 200, {'ok': True, 'key': key, 'name': self.backend.name} if key else {'ok': False, 'error': problem}
        device = self._device(request)
        if device is None:
            return FORGOTTEN
        if route == ('GET', '/v1/state'):
            rev, snapshot = await asyncio.to_thread(self.backend.feed.wait, request.query_params.get('after', ''), PATIENCE,
                                                    lambda: self._closing.is_set() or self._device(request) is None)
            if self._device(request) is None:  # 等的时候被移除了，马上告诉它
                return FORGOTTEN
            moment = now_text()
            reply = {'ok': True, 'time': moment, 'rev': rev}
            return 200, {**reply, 'snapshot': {'time': moment, **snapshot}} if snapshot is not None else reply
        if route == ('GET', '/v1/picture'):
            try:
                reply = {'ok': True, **await asyncio.to_thread(self.backend.picture)}
            except ValueError as error:  # 游戏没开、UID 没遮住：说明原因，不发画面
                reply = {'ok': False, 'error': str(error)}
            return (200, reply) if self._device(request) is not None else FORGOTTEN  # 取画面的时候被移除了，什么也不发
        if route == ('POST', '/v1/leave'):
            self.pairing.remove(device['id'])
            return 200, {'ok': True}
        return 404, {'ok': False}

    def _device(self, request):
        scheme, _, key = request.headers.get('authorization', '').partition(' ')
        return self.pairing.find(key) if scheme == 'Bearer' else None


def _quiet(loop, context):
    """浏览器突然断开是常事，不往助手的日志里写一长串。"""
    if not isinstance(context.get('exception'), ConnectionError):
        loop.default_exception_handler(context)


async def _body(request):
    parts, size = [], 0
    async for part in request.stream():
        size += len(part)
        if size > MAX_BODY:
            raise TooLarge
        parts.append(part)
    try:
        value = json.loads(b''.join(parts) or b'{}')
    except (ValueError, RecursionError):
        value = {}
    return value if isinstance(value, dict) else {}


async def _answer_file(send, file, known):
    kind, content, mark = file
    same = known == mark
    await send({'type': 'http.response.start', 'status': 304 if same else 200, 'headers': [
        *files.HEADERS, (b'etag', mark.encode()), (b'x-content-type-options', b'nosniff'),
        *([] if same else [(b'content-type', kind.encode()), (b'content-length', str(len(content)).encode())])]})
    await send({'type': 'http.response.body', 'body': b'' if same else content})


async def _answer(send, status, reply):
    body = json.dumps(reply, ensure_ascii=False, default=str).encode()
    await send({'type': 'http.response.start', 'status': status, 'headers': [
        (b'content-type', b'application/json; charset=utf-8'), (b'content-length', str(len(body)).encode()),
        (b'cache-control', b'no-store'), (b'x-content-type-options', b'nosniff')]})
    await send({'type': 'http.response.body', 'body': body})
