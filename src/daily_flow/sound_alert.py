"""经典模式进程音频预警监听（WASAPI Process Loopback + 纯 NumPy FFT 匹配）。

只捕获目标游戏进程树的渲染音频，不混入其他软件声音；不依赖 scipy/librosa，
仅使用标准库 wave、comtypes 与 numpy。

参考 ok-nte / ZZZSoundTrigger 的进程回环与高通互相关思路：
- 模板目录：仅从用户 configs/sounds/ 加载；不随包分发游戏内录音。
- 命名约定：parry*.wav 对应化解（右键），dodge*.wav 对应闪避（Shift）。
- 若未提供对应 wav 模板，监听安全降级为空，不阻塞战斗循环。
"""
from __future__ import annotations

import ctypes
import logging
import math
import sys
import threading
import time
import wave
from collections import deque
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

logger = logging.getLogger(__name__)

SAMPLE_RATE = 48000
CHANNELS = 2
WINDOW_SECONDS = 0.20
STEP_SECONDS = 0.025
HIGHPASS_HZ = 1800.0
MIN_RMS = 0.015
DEFAULT_PARRY_THRESHOLD = 0.52
DEFAULT_DODGE_THRESHOLD = 0.58
COOLDOWN_SECONDS = 0.55

# Windows WASAPI process loopback constants (Windows 10 Build 19041+)
_AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK = 1
_PROCESS_LOOPBACK_MODE_INCLUDE_TREE = 0
_VT_BLOB = 65
_VIRTUAL_AUDIO_DEVICE = 'VAD\\Process_Loopback'
_AUDCLNT_SHAREMODE_SHARED = 0
_AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
_AUDCLNT_STREAMFLAGS_EVENTCALLBACK = 0x00040000
_AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM = 0x80000000
_INIT_FLAGS = (
    _AUDCLNT_STREAMFLAGS_LOOPBACK
    | _AUDCLNT_STREAMFLAGS_EVENTCALLBACK
    | _AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM
)
_AUDCLNT_BUFFERFLAGS_SILENT = 0x2
_WAVE_FORMAT_IEEE_FLOAT = 0x0003


@dataclass(frozen=True)
class SoundHit:
    kind: str       # 'parry' | 'dodge'
    score: float
    template: str
    at: float


def highpass_fft(samples: np.ndarray, sample_rate: int = SAMPLE_RATE, cutoff_hz: float = HIGHPASS_HZ) -> np.ndarray:
    """用纯 NumPy FFT 做平滑一阶高通滤波，去除低频背景音乐和打击轰鸣。"""
    arr = np.asarray(samples, dtype=np.float32)
    n = arr.shape[0]
    if n < 8:
        return arr.copy()
    freqs = np.fft.rfftfreq(n, d=1.0 / sample_rate)
    # 2 阶巴特沃斯幅频响应，零相位（等效 filtfilt）
    ratio = freqs / max(cutoff_hz, 1.0)
    gain = (ratio ** 4) / (1.0 + ratio ** 4)
    spec = np.fft.rfft(arr) * gain.astype(np.float32)
    return np.fft.irfft(spec, n=n).astype(np.float32)


def normalize_wave(samples: np.ndarray) -> np.ndarray:
    arr = np.asarray(samples, dtype=np.float32)
    if arr.size == 0:
        return arr
    arr = arr - float(arr.mean())
    std = float(arr.std())
    if std < 1e-7:
        return np.zeros_like(arr)
    return (arr / std).astype(np.float32)


def resample_linear(samples: np.ndarray, src_rate: int, dst_rate: int = SAMPLE_RATE) -> np.ndarray:
    if src_rate == dst_rate or samples.size == 0:
        return np.asarray(samples, dtype=np.float32)
    dst_len = max(1, int(round(samples.shape[0] * dst_rate / src_rate)))
    x_old = np.linspace(0.0, 1.0, samples.shape[0], dtype=np.float32)
    x_new = np.linspace(0.0, 1.0, dst_len, dtype=np.float32)
    return np.interp(x_new, x_old, samples).astype(np.float32)


def load_wav_mono(path: Path, target_rate: int = SAMPLE_RATE) -> np.ndarray:
    """读取 16-bit / 8-bit / 32-bit PCM WAV 并转为单声道 float32。"""
    with wave.open(str(path), 'rb') as wf:
        channels = wf.getnchannels()
        width = wf.getsampwidth()
        rate = wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    if width == 2:
        data = np.frombuffer(raw, dtype='<i2').astype(np.float32) / 32768.0
    elif width == 1:
        data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif width == 4:
        data = np.frombuffer(raw, dtype='<i4').astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f'不支持的 WAV 位深: {width * 8} bit ({path.name})')
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return resample_linear(data, rate, target_rate)


def save_wav_mono(path: Path, samples: np.ndarray, sample_rate: int = SAMPLE_RATE) -> Path:
    """保存单声道 16-bit PCM WAV，供实机采样沉淀预警模板。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    clipped = np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0)
    pcm = (clipped * 32767.0).astype('<i2')
    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return path


def correlate_peak(stream_norm: np.ndarray, template_norm: np.ndarray) -> float:
    """归一化 FFT 互相关峰值（0..1 区间为主，完全一致时为 1.0）。"""
    n_stream = stream_norm.shape[0]
    n_tpl = template_norm.shape[0]
    if n_stream < n_tpl or n_tpl < 8:
        return 0.0
    fft_len = 1 << int(math.ceil(math.log2(n_stream + n_tpl - 1)))
    fa = np.fft.rfft(stream_norm, n=fft_len)
    fb = np.fft.rfft(template_norm[::-1], n=fft_len)
    corr = np.fft.irfft(fa * fb, n=fft_len)
    valid = corr[n_tpl - 1:n_stream]
    if valid.size == 0:
        return 0.0
    return float(np.max(np.abs(valid))) / float(n_tpl)


class SoundMatcher:
    """离线/在线共用的音频预警匹配器。"""

    def __init__(
        self,
        *,
        sample_rate: int = SAMPLE_RATE,
        parry_threshold: float = DEFAULT_PARRY_THRESHOLD,
        dodge_threshold: float = DEFAULT_DODGE_THRESHOLD,
        min_rms: float = MIN_RMS,
    ):
        self.sample_rate = sample_rate
        self.parry_threshold = parry_threshold
        self.dodge_threshold = dodge_threshold
        self.min_rms = min_rms
        self.templates: dict[str, list[tuple[str, np.ndarray]]] = {'parry': [], 'dodge': []}

    def add_template(self, kind: str, name: str, samples: np.ndarray) -> None:
        if kind not in self.templates:
            raise ValueError(f'未知音效类型: {kind}')
        filtered = highpass_fft(samples, self.sample_rate)
        norm = normalize_wave(filtered)
        if np.any(norm):
            self.templates[kind].append((name, norm))

    def load_directory(self, folder: Path) -> int:
        """从目录加载 parry*.wav 和 dodge*.wav。返回加载数量。"""
        if not folder or not folder.is_dir():
            return 0
        loaded = 0
        for kind in ('parry', 'dodge'):
            for wav_file in sorted(folder.glob(f'{kind}*.wav')):
                try:
                    samples = load_wav_mono(wav_file, self.sample_rate)
                    self.add_template(kind, wav_file.stem, samples)
                    loaded += 1
                except Exception as exc:
                    logger.warning('跳过无效音效模板 %s: %s', wav_file, exc)
        return loaded

    @property
    def ready(self) -> bool:
        return bool(self.templates['parry'] or self.templates['dodge'])

    def match(self, window: np.ndarray, now: float | None = None) -> SoundHit | None:
        arr = np.asarray(window, dtype=np.float32)
        if arr.size < 32:
            return None
        rms = float(np.sqrt(np.mean(arr * arr)))
        if rms < self.min_rms:
            return None
        norm_stream = normalize_wave(highpass_fft(arr, self.sample_rate))
        if not np.any(norm_stream):
            return None

        best: SoundHit | None = None
        stamp = time.monotonic() if now is None else now
        for kind, threshold in (('parry', self.parry_threshold), ('dodge', self.dodge_threshold)):
            for name, tpl in self.templates[kind]:
                score = correlate_peak(norm_stream, tpl)
                if score >= threshold and (best is None or score > best.score):
                    best = SoundHit(kind=kind, score=score, template=name, at=stamp)
        return best


def default_sound_dirs(root: Path | None = None) -> tuple[Path, ...]:
    base = root or Path(__file__).resolve().parents[2]
    return (base / 'configs' / 'sounds',)


def _is_win_loopback_supported() -> bool:
    if sys.platform != 'win32':
        return False
    ver = sys.getwindowsversion()
    return ver.major > 10 or (ver.major == 10 and ver.build >= 19041)


class ProcessAudioCapture:
    """Windows WASAPI 进程级回环捕获（纯 ctypes + comtypes，零外部依赖）。"""

    def __init__(self, pid: int, on_chunk: Callable[[np.ndarray], None], *, sample_rate: int = SAMPLE_RATE):
        self.pid = int(pid)
        self.on_chunk = on_chunk
        self.sample_rate = sample_rate
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.error: Exception | None = None

    def start(self) -> bool:
        if not _is_win_loopback_supported() or self.pid <= 0:
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name='SPProcessAudio', daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None

    def _run(self) -> None:
        try:
            import comtypes
            from comtypes import COMMETHOD, GUID, COMObject, IUnknown
            from comtypes.hresult import S_OK
        except Exception as exc:
            self.error = exc
            return

        class _LoopbackParams(ctypes.Structure):
            _fields_ = [('TargetProcessId', wintypes.DWORD), ('ProcessLoopbackMode', ctypes.c_int)]

        class _APUnion(ctypes.Union):
            _fields_ = [('ProcessLoopbackParams', _LoopbackParams)]

        class _ActivationParams(ctypes.Structure):
            _anonymous_ = ('u',)
            _fields_ = [('ActivationType', ctypes.c_int), ('u', _APUnion)]

        class _BLOB(ctypes.Structure):
            _fields_ = [('cbSize', wintypes.ULONG), ('pBlobData', ctypes.c_void_p)]

        class _PROPVARIANT(ctypes.Structure):
            _fields_ = [
                ('vt', wintypes.USHORT),
                ('wReserved1', wintypes.USHORT),
                ('wReserved2', wintypes.USHORT),
                ('wReserved3', wintypes.USHORT),
                ('blob', _BLOB),
            ]

        class _WAVEFORMATEX(ctypes.Structure):
            _fields_ = [
                ('wFormatTag', wintypes.WORD),
                ('nChannels', wintypes.WORD),
                ('nSamplesPerSec', wintypes.DWORD),
                ('nAvgBytesPerSec', wintypes.DWORD),
                ('nBlockAlign', wintypes.WORD),
                ('wBitsPerSample', wintypes.WORD),
                ('cbSize', wintypes.WORD),
            ]

        IID_IAudioClient = GUID('{1CB9AD4C-DBFA-4c32-B178-C2F568A703B2}')
        IID_IAudioCaptureClient = GUID('{C8ADBD64-E71E-48a0-A4DE-185C395CD317}')
        IID_IActivateOp = GUID('{72A22D78-CDE4-431D-B8CC-843A71199B6D}')
        IID_IActivateHandler = GUID('{41D949AB-9862-444A-80F6-C261334DA5EB}')
        IID_IAgileObject = GUID('{94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90}')

        class IAgileObject(IUnknown):
            _iid_ = IID_IAgileObject
            _methods_ = []

        class IActivateAudioInterfaceAsyncOperation(IUnknown):
            _iid_ = IID_IActivateOp
            _methods_ = [
                COMMETHOD([], ctypes.HRESULT, 'GetActivateResult',
                          (['out'], ctypes.POINTER(ctypes.c_int), 'activateResult'),
                          (['out'], ctypes.POINTER(ctypes.POINTER(IUnknown)), 'activatedInterface')),
            ]

        class IActivateAudioInterfaceCompletionHandler(IUnknown):
            _iid_ = IID_IActivateHandler
            _methods_ = [
                COMMETHOD([], ctypes.HRESULT, 'ActivateCompleted',
                          (['in'], ctypes.POINTER(IActivateAudioInterfaceAsyncOperation), 'operation')),
            ]

        class IAudioCaptureClient(IUnknown):
            _iid_ = IID_IAudioCaptureClient
            _methods_ = [
                COMMETHOD([], ctypes.HRESULT, 'GetBuffer',
                          (['out'], ctypes.POINTER(ctypes.c_void_p), 'ppData'),
                          (['out'], ctypes.POINTER(wintypes.UINT), 'pNumFramesToRead'),
                          (['out'], ctypes.POINTER(wintypes.DWORD), 'pdwFlags'),
                          (['out'], ctypes.POINTER(ctypes.c_uint64), 'pu64DevicePosition'),
                          (['out'], ctypes.POINTER(ctypes.c_uint64), 'pu64QPCPosition')),
                COMMETHOD([], ctypes.HRESULT, 'ReleaseBuffer', (['in'], wintypes.UINT, 'NumFramesRead')),
                COMMETHOD([], ctypes.HRESULT, 'GetNextPacketSize',
                          (['out'], ctypes.POINTER(wintypes.UINT), 'pNumFramesInNextPacket')),
            ]

        class IAudioClient(IUnknown):
            _iid_ = IID_IAudioClient
            _methods_ = [
                COMMETHOD([], ctypes.HRESULT, 'Initialize',
                          (['in'], ctypes.c_int, 'ShareMode'),
                          (['in'], wintypes.DWORD, 'StreamFlags'),
                          (['in'], ctypes.c_longlong, 'hnsBufferDuration'),
                          (['in'], ctypes.c_longlong, 'hnsPeriodicity'),
                          (['in'], ctypes.POINTER(_WAVEFORMATEX), 'pFormat'),
                          (['in'], ctypes.c_void_p, 'AudioSessionGuid')),
                COMMETHOD([], ctypes.HRESULT, 'GetBufferSize', (['out'], ctypes.POINTER(wintypes.UINT), 'pNumBufferFrames')),
                COMMETHOD([], ctypes.HRESULT, 'GetStreamLatency', (['out'], ctypes.POINTER(ctypes.c_longlong), 'phnsLatency')),
                COMMETHOD([], ctypes.HRESULT, 'GetCurrentPadding', (['out'], ctypes.POINTER(wintypes.UINT), 'pNumPaddingFrames')),
                COMMETHOD([], ctypes.HRESULT, 'IsFormatSupported',
                          (['in'], ctypes.c_int, 'ShareMode'),
                          (['in'], ctypes.POINTER(_WAVEFORMATEX), 'pFormat'),
                          (['out'], ctypes.POINTER(ctypes.POINTER(_WAVEFORMATEX)), 'ppClosestMatch')),
                COMMETHOD([], ctypes.HRESULT, 'GetMixFormat', (['out'], ctypes.POINTER(ctypes.POINTER(_WAVEFORMATEX)), 'ppDeviceFormat')),
                COMMETHOD([], ctypes.HRESULT, 'GetDevicePeriod',
                          (['out'], ctypes.POINTER(ctypes.c_longlong), 'phnsDefaultDevicePeriod'),
                          (['out'], ctypes.POINTER(ctypes.c_longlong), 'phnsMinimumDevicePeriod')),
                COMMETHOD([], ctypes.HRESULT, 'Start'),
                COMMETHOD([], ctypes.HRESULT, 'Stop'),
                COMMETHOD([], ctypes.HRESULT, 'Reset'),
                COMMETHOD([], ctypes.HRESULT, 'SetEventHandle', (['in'], wintypes.HANDLE, 'eventHandle')),
                COMMETHOD([], ctypes.HRESULT, 'GetService',
                          (['in'], ctypes.POINTER(GUID), 'riid'),
                          (['out'], ctypes.POINTER(ctypes.POINTER(IAudioCaptureClient)), 'ppv')),
            ]

        ready = threading.Event()
        holder: dict[str, object] = {}

        class _Handler(COMObject):
            _com_interfaces_ = [IActivateAudioInterfaceCompletionHandler, IAgileObject]

            def ActivateCompleted(self, operation):
                try:
                    hr, iface = operation.GetActivateResult()
                    holder['hr'] = hr
                    holder['iface'] = iface
                except Exception as exc:
                    holder['exc'] = exc
                finally:
                    ready.set()
                return S_OK

        com_inited = False
        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
            com_inited = True
        except OSError as exc:
            # RPC_E_CHANGED_MODE (-2147417850 / 0x80010106): 线程已由 comtypes 初始化 COM，继续使用即可
            if getattr(exc, 'winerror', None) != -2147417850:
                self.error = exc
                return
        event_handle = None
        client = None
        try:
            mmdevapi = ctypes.OleDLL('mmdevapi.dll')
            mmdevapi.ActivateAudioInterfaceAsync.argtypes = [
                wintypes.LPCWSTR,
                ctypes.POINTER(GUID),
                ctypes.POINTER(_PROPVARIANT),
                ctypes.POINTER(IActivateAudioInterfaceCompletionHandler),
                ctypes.POINTER(ctypes.POINTER(IActivateAudioInterfaceAsyncOperation)),
            ]
            mmdevapi.ActivateAudioInterfaceAsync.restype = ctypes.HRESULT

            params = _ActivationParams()
            params.ActivationType = _AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK
            params.ProcessLoopbackParams.TargetProcessId = self.pid
            params.ProcessLoopbackParams.ProcessLoopbackMode = _PROCESS_LOOPBACK_MODE_INCLUDE_TREE

            prop = _PROPVARIANT()
            prop.vt = _VT_BLOB
            prop.blob.cbSize = ctypes.sizeof(params)
            prop.blob.pBlobData = ctypes.addressof(params)

            handler = _Handler()
            op = ctypes.POINTER(IActivateAudioInterfaceAsyncOperation)()
            hr = mmdevapi.ActivateAudioInterfaceAsync(
                _VIRTUAL_AUDIO_DEVICE,
                ctypes.byref(IID_IAudioClient),
                ctypes.byref(prop),
                handler.QueryInterface(IActivateAudioInterfaceCompletionHandler),
                ctypes.byref(op),
            )
            if hr != S_OK or not ready.wait(3.0):
                raise RuntimeError(f'WASAPI ActivateAudioInterfaceAsync 失败: hr={hr:#x}')
            if 'exc' in holder:
                raise holder['exc']
            if holder.get('hr') != S_OK or not holder.get('iface'):
                raise RuntimeError(f'WASAPI 进程音频激活失败: hr={holder.get("hr")}')

            client = holder['iface'].QueryInterface(IAudioClient)
            fmt = _WAVEFORMATEX()
            fmt.wFormatTag = _WAVE_FORMAT_IEEE_FLOAT
            fmt.nChannels = CHANNELS
            fmt.nSamplesPerSec = self.sample_rate
            fmt.wBitsPerSample = 32
            fmt.nBlockAlign = fmt.nChannels * (fmt.wBitsPerSample // 8)
            fmt.nAvgBytesPerSec = fmt.nSamplesPerSec * fmt.nBlockAlign
            fmt.cbSize = 0

            client.Initialize(_AUDCLNT_SHAREMODE_SHARED, _INIT_FLAGS, 100_000, 0, ctypes.byref(fmt), None)
            kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
            event_handle = kernel32.CreateEventW(None, False, False, None)
            client.SetEventHandle(event_handle)
            capture = client.GetService(ctypes.byref(IID_IAudioCaptureClient))

            client.Start()
            while not self._stop.is_set():
                kernel32.WaitForSingleObject(event_handle, 50)
                if self._stop.is_set():
                    break
                while True:
                    packet = capture.GetNextPacketSize()
                    if packet == 0:
                        break
                    data_ptr, frames, flags, _, _ = capture.GetBuffer()
                    try:
                        if frames > 0:
                            if flags & _AUDCLNT_BUFFERFLAGS_SILENT:
                                mono = np.zeros(frames, dtype=np.float32)
                            else:
                                raw = np.ctypeslib.as_array(
                                    ctypes.cast(data_ptr, ctypes.POINTER(ctypes.c_float)),
                                    shape=(frames * CHANNELS,),
                                )
                                mono = raw.reshape(frames, CHANNELS).mean(axis=1).copy()
                            self.on_chunk(mono)
                    finally:
                        capture.ReleaseBuffer(frames)
        except Exception as exc:
            self.error = exc
            logger.debug('WASAPI 进程音频捕获停止: %s', exc)
        finally:
            if client is not None:
                try:
                    client.Stop()
                except Exception:
                    pass
            if event_handle:
                ctypes.WinDLL('kernel32').CloseHandle(event_handle)
            if com_inited:
                comtypes.CoUninitialize()


class SoundAlertListener:
    """后台监听游戏进程音频，缓存最近一次化解/闪避命中，供战斗循环轮询读取。"""

    def __init__(
        self,
        matcher: SoundMatcher | None = None,
        *,
        sound_dirs: tuple[Path, ...] | None = None,
        window_seconds: float = WINDOW_SECONDS,
        cooldown: float = COOLDOWN_SECONDS,
        ring_seconds: float = 2.0,
    ):
        self.matcher = matcher or SoundMatcher()
        if matcher is None:
            for folder in (default_sound_dirs() if sound_dirs is None else sound_dirs):
                self.matcher.load_directory(folder)
        self.window_samples = int(round(self.matcher.sample_rate * window_seconds))
        self.ring_samples = int(round(self.matcher.sample_rate * max(ring_seconds, window_seconds)))
        self.cooldown = cooldown
        self._lock = threading.Lock()
        self._ring: deque[np.ndarray] = deque()
        self._ring_len = 0
        self._capture: ProcessAudioCapture | None = None
        self._generation = 0
        self._last_hit: SoundHit | None = None
        self._last_fire_at: dict[str, float] = {'parry': -1e9, 'dodge': -1e9}

    @property
    def ready(self) -> bool:
        return self.matcher.ready

    def start(self, pid: int) -> bool:
        if pid <= 0:
            return False
        self.stop()
        if not self.ready:
            return False
        self._capture = ProcessAudioCapture(pid, self.feed, sample_rate=self.matcher.sample_rate)
        return self._capture.start()

    def stop(self) -> None:
        if self._capture is not None:
            self._capture.stop()
            self._capture = None
        self.reset()

    def feed(self, chunk: np.ndarray, now: float | None = None) -> SoundHit | None:
        """注入音频分片（线上由 WASAPI 回调，离线单测可直接调用）。"""
        arr = np.asarray(chunk, dtype=np.float32).reshape(-1)
        if arr.size == 0:
            return None
        stamp = time.monotonic() if now is None else now
        with self._lock:
            generation = self._generation
            self._ring.append(arr)
            self._ring_len += arr.size
            while self._ring_len - self._ring[0].size >= self.ring_samples:
                self._ring_len -= self._ring.popleft().size
            if self._ring_len < self.window_samples or not self.matcher.ready:
                return None
            window = self._tail_locked(self.window_samples)
        hit = self.matcher.match(window, now=stamp)
        if hit is None:
            return None
        with self._lock:
            if generation != self._generation or hit.at - self._last_fire_at[hit.kind] < self.cooldown:
                return None
            self._last_fire_at[hit.kind] = hit.at
            self._last_hit = hit
            return hit

    def _tail_locked(self, count: int) -> np.ndarray:
        if self._ring_len == 0:
            return np.zeros(0, dtype=np.float32)
        joined = np.concatenate(tuple(self._ring)) if len(self._ring) > 1 else self._ring[0]
        return joined[-count:] if joined.shape[0] > count else joined

    def recent_audio(self, seconds: float = 0.4) -> np.ndarray:
        """取出最近 N 秒音频，用于实机一键采样保存模板。"""
        count = int(round(self.matcher.sample_rate * seconds))
        with self._lock:
            return self._tail_locked(count).copy()

    def poll(self, now: float | None = None, *, max_age: float = 0.18, consume: bool = False) -> SoundHit | None:
        """读取有效期内最近一次音效命中；consume=True 时原子消费。"""
        stamp = time.monotonic() if now is None else now
        with self._lock:
            hit = self._last_hit
            if hit is None or not 0 <= stamp - hit.at <= max_age:
                return None
            if consume:
                self._last_hit = None
            return hit

    def clear(self, hit: SoundHit | None = None) -> None:
        with self._lock:
            if hit is None or self._last_hit is hit:
                self._last_hit = None

    def reset(self) -> None:
        with self._lock:
            self._generation += 1
            self._ring.clear()
            self._ring_len = 0
            self._last_hit = None
            self._last_fire_at = {'parry': -1e9, 'dodge': -1e9}
