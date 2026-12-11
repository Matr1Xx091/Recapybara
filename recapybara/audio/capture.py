import ctypes
import math
import queue
import threading
import time
from dataclasses import dataclass

import numpy as np
import pyaudiowpatch as pyaudio
import soxr
from PySide6.QtCore import QThread, Signal

TARGET_RATE = 16000
LOOPBACK = "loopback"
MIC = "mic"
LOOPBACK_SUFFIX = " [Loopback]"


@dataclass
class Device:
    name: str
    index: int
    is_default: bool
    channels: int
    rate: int


def _enumerate(pa) -> tuple[list[Device], list[Device]]:
    wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
    default_out = wasapi.get("defaultOutputDevice", -1)
    default_in = wasapi.get("defaultInputDevice", -1)
    loopbacks = {d["name"]: d for d in pa.get_loopback_device_info_generator()}
    outputs, inputs = [], []
    for i in range(wasapi["deviceCount"]):
        d = pa.get_device_info_by_host_api_device_index(wasapi["index"], i)
        if d.get("isLoopbackDevice"):
            continue
        if d["maxOutputChannels"] > 0:
            lb = loopbacks.get(d["name"] + LOOPBACK_SUFFIX)
            if lb is not None:
                outputs.append(Device(d["name"], lb["index"], d["index"] == default_out,
                                      max(1, lb["maxInputChannels"]), int(lb["defaultSampleRate"])))
        elif d["maxInputChannels"] > 0:
            inputs.append(Device(d["name"], d["index"], d["index"] == default_in,
                                 d["maxInputChannels"], int(d["defaultSampleRate"])))
    return outputs, inputs


# PortAudio is not thread-safe for init/open/close, and its device list only refreshes
# after the last instance is terminated, so one shared, ref-counted instance is used.
_pa_lock = threading.RLock()
_pa = None
_pa_users = 0


def _acquire():
    global _pa, _pa_users
    with _pa_lock:
        if _pa is None:
            _pa = pyaudio.PyAudio()
        _pa_users += 1
        return _pa


def _release() -> None:
    global _pa, _pa_users
    with _pa_lock:
        _pa_users -= 1
        if _pa_users <= 0 and _pa is not None:
            _pa.terminate()
            _pa, _pa_users = None, 0


def list_devices() -> tuple[list[Device], list[Device]]:
    pa = _acquire()
    try:
        with _pa_lock:
            return _enumerate(pa)
    finally:
        _release()


def pick_device(devices: list[Device], name: str) -> tuple[Device | None, bool]:
    """Returns (device, found). Empty name means the Windows default."""
    if name:
        for d in devices:
            if d.name == name:
                return d, True
    default = next((d for d in devices if d.is_default), devices[0] if devices else None)
    return default, not name


def level_from_rms(rms: float) -> float:
    db = 20 * math.log10(rms + 1e-9)
    return min(1.0, max(0.0, (db + 60) / 60))


class AudioCapture(QThread):
    """Captures one source, converts to 16 kHz mono float32 and passes it to `sink`.

    `sink` must provide feed(samples), idle(ms) and reset(); it is called from this thread.
    """

    level = Signal(float)
    opened = Signal(str)
    warning = Signal(str)
    error = Signal(str)

    RETRY_SEC = 2.0

    def __init__(self, kind: str, device_name: str, sink=None, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.device_name = device_name
        self.sink = sink
        self.paused = False
        self._stop = threading.Event()
        self._warned_missing = False

    def stop(self) -> None:
        self._stop.set()
        self.wait(3000)

    def run(self) -> None:
        ctypes.windll.ole32.CoInitializeEx(None, 0)  # WASAPI needs COM in every thread that opens streams
        try:
            self._run()
        finally:
            ctypes.windll.ole32.CoUninitialize()

    def _run(self) -> None:
        idle = False
        while not self._stop.is_set():
            if self.paused:
                # muted or paused: the device is closed, so Windows stops showing «the microphone is in use»
                if not idle:
                    idle = True
                    self.level.emit(0.0)
                    if self.sink is not None:
                        self.sink.reset()
                if self._stop.wait(0.1):
                    break
                continue
            idle = False
            try:
                self._capture()
                continue  # returned on its own: paused, the device is closed until sound is wanted again
            except Exception as e:  # noqa: BLE001 - device errors must never kill the app
                self.level.emit(0.0)
                self.error.emit(f"{self._title()}: {self._describe(e)}. Пробую переподключиться… "
                                "Если подключили другое устройство: Настройки → Обновить список.")
            if self._stop.wait(self.RETRY_SEC):
                break
        self.level.emit(0.0)

    def _title(self) -> str:
        return "Звук компьютера" if self.kind == LOOPBACK else "Микрофон"

    @staticmethod
    def _describe(e: Exception) -> str:
        text = str(e) or type(e).__name__
        if "Invalid device" in text or "Unanticipated host error" in text or "-9996" in text or "-9999" in text:
            return "устройство недоступно"
        return text

    def _open(self, pa, buf: queue.Queue):
        outputs, inputs = _enumerate(pa)
        devices = outputs if self.kind == LOOPBACK else inputs
        dev, found = pick_device(devices, self.device_name)
        if dev is None:
            raise RuntimeError("нет ни одного подходящего устройства")
        if not found and not self._warned_missing:
            self._warned_missing = True
            self.warning.emit(f"{self._title()}: «{self.device_name}» не найдено, использую «{dev.name}»")

        def callback(data, frames, info, status):
            try:
                buf.put_nowait(data)
            except queue.Full:
                pass
            return None, pyaudio.paContinue

        for channels in dict.fromkeys((dev.channels, 2, 1)):
            if channels > dev.channels:
                continue
            try:
                stream = pa.open(format=pyaudio.paFloat32, channels=channels, rate=dev.rate, input=True,
                                 input_device_index=dev.index, frames_per_buffer=dev.rate // 50,
                                 stream_callback=callback)
                stream.start_stream()
                return stream, dev, channels
            except OSError:
                if channels == 1:
                    raise
        raise RuntimeError("не удалось открыть устройство")

    def _capture(self) -> None:
        pa = _acquire()
        stream = None
        try:
            buf: queue.Queue[bytes] = queue.Queue(maxsize=500)
            with _pa_lock:
                stream, dev, channels = self._open(pa, buf)
            self.opened.emit(dev.name)
            self._loop(stream, buf, channels, dev.rate)
        finally:
            if stream is not None:
                with _pa_lock:
                    try:
                        stream.stop_stream()
                        stream.close()
                    except Exception:  # noqa: BLE001
                        pass
            _release()

    def _loop(self, stream, buf: queue.Queue, channels: int, rate: int) -> None:
        resampler = soxr.ResampleStream(rate, TARGET_RATE, 1, dtype="float32", quality="HQ")
        last_level = 0.0
        last_data = time.monotonic()
        while not self._stop.is_set():
            if self.paused:
                return
            try:
                data = buf.get(timeout=0.2)
            except queue.Empty:
                now = time.monotonic()
                if now - last_data > 1.0 and not stream.is_active():
                    raise RuntimeError("устройство отключено")
                if self.sink is not None and not self.paused:
                    self.sink.idle(200)
                if now - last_level > 0.2:
                    self.level.emit(0.0)
                    last_level = now
                continue
            last_data = time.monotonic()

            if self.paused:
                return  # _run closes the stream and waits until the sound is wanted again

            x = np.frombuffer(data, dtype=np.float32)
            if channels > 1:
                x = x.reshape(-1, channels).mean(axis=1)
            now = time.monotonic()
            if now - last_level > 0.06:
                self.level.emit(level_from_rms(float(np.sqrt(np.mean(x * x))) if x.size else 0.0))
                last_level = now
            if self.sink is not None:
                y = resampler.resample_chunk(np.ascontiguousarray(x, dtype=np.float32))
                if y.size:
                    self.sink.feed(y)
