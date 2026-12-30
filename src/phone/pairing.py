"""一次性配对码，和配对后发给设备的密钥。电脑上只存密钥的哈希值。"""
import hashlib
import hmac
import secrets
import threading
import time

CODE_LIFETIME = 5 * 60
MAX_ATTEMPTS = 5
DEVICES = '已配对的设备'


def _hash(key):
    return hashlib.sha256(key.encode()).hexdigest()


def _same(a, b):
    return hmac.compare_digest(a.encode(), b.encode())


class Pairing:
    def __init__(self, config, clock=time.monotonic):
        self._config, self._clock, self._lock = config, clock, threading.Lock()
        self._code, self._made_at, self._left_tries = None, 0, 0

    @property
    def devices(self):
        return list(self._config.get(DEVICES) or [])

    def new_code(self):
        with self._lock:
            self._code = f'{secrets.randbelow(1_000_000):06d}'
            self._made_at, self._left_tries = self._clock(), MAX_ATTEMPTS
            return self._code

    def current_code(self):
        """(配对码, 还剩几秒)；没有时为 None。"""
        with self._lock:
            left = self._left()
            return (self._code, left) if self._code and left > 0 else None

    def _left(self):
        return CODE_LIFETIME - (self._clock() - self._made_at)

    def pair(self, code, name, device=''):
        """返回 (密钥, '')，或 (None, 给用户看的原因)。"""
        with self._lock:
            if not self._code or self._left() <= 0:
                return None, '现在没有可用的配对码。请在电脑上点「显示配对码」。'
            if not _same(str(code), self._code):
                self._left_tries -= 1
                if self._left_tries > 0:
                    return None, f'配对码不对，还可以试 {self._left_tries} 次。'
                self._code = None
                return None, '错太多次了。请在电脑上重新显示一个配对码。'
            self._code = None
            key = secrets.token_hex(32)
            name = ''.join(char for char in str(name) if char.isprintable())[:40].strip()
            device = str(device or '')[:64]
            # 同一部设备再配对一次，换掉原来的密钥。
            others = [one for one in self.devices if not device or one.get('device') != device]
            self._config[DEVICES] = others + [{'id': secrets.token_hex(8), 'name': name or '没有名字的设备', 'device': device,
                                               'key': _hash(key), 'added': time.strftime('%Y-%m-%d %H:%M')}]
            return key, ''

    def find(self, key):
        if not key or len(key) > 128:
            return None
        digest = _hash(key)
        return next((one for one in self.devices if _same(str(one.get('key', '')), digest)), None)

    def remove(self, device_id):
        with self._lock:
            self._config[DEVICES] = [one for one in self.devices if one.get('id') != device_id]
