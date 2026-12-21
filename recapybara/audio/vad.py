import collections
import threading
import time

import numpy as np
import webrtcvad

RATE = 16000
FRAME_MS = 30
FRAME = RATE * FRAME_MS // 1000


class Segmenter:
    """Splits a 16 kHz stream into phrases with webrtcvad.

    on_partial(seg_id, audio, started_at) fires periodically while a phrase is in progress,
    on_final(seg_id, audio | None, started_at) when it ends (None = discard the partial).
    """

    def __init__(self, on_partial, on_final, aggressiveness: int = 2, silence_ms: int = 800,
                 max_ms: int = 15000, partial_ms: int = 1000, preroll_ms: int = 300,
                 min_speech_ms: int = 250, energy_gate: float = 0.004):
        self.on_partial = on_partial
        self.on_final = on_final
        self.vad = webrtcvad.Vad(aggressiveness)
        self.silence_frames = silence_ms // FRAME_MS
        self.max_frames = max_ms // FRAME_MS
        self.partial_frames = partial_ms // FRAME_MS
        self.min_speech_frames = min_speech_ms // FRAME_MS
        self.energy_gate = energy_gate
        self.default_max_frames = self.max_frames
        self.soft_frames = 0       # after this long a short pause already ends the phrase (0 = off)
        self.cut_silence_frames = 240 // FRAME_MS
        self.ring = collections.deque(maxlen=preroll_ms // FRAME_MS)
        self.seg_id = 0
        self._lock = threading.Lock()
        self._pending = np.zeros(0, dtype=np.float32)
        self._clear()

    def _clear(self) -> None:
        self.triggered = False
        self.started_at = 0.0
        self.frames: list[np.ndarray] = []
        self.speech_count = 0
        self.silence_run = 0
        self.last_partial = 0
        self.ring.clear()

    def feed(self, samples: np.ndarray) -> None:
        with self._lock:
            data = np.concatenate([self._pending, samples]) if self._pending.size else samples
            n = len(data) // FRAME * FRAME
            for i in range(0, n, FRAME):
                self._frame(data[i:i + FRAME])
            self._pending = data[n:].copy()

    def idle(self, ms: int) -> None:
        """Called when the device delivers nothing (WASAPI loopback is silent during silence)."""
        if self.triggered:
            self.feed(np.zeros(RATE * ms // 1000, dtype=np.float32))

    def reset(self) -> None:
        with self._lock:
            if self.triggered:
                self.on_final(self.seg_id, None, self.started_at)
            self._pending = np.zeros(0, dtype=np.float32)
            self._clear()

    def flush(self) -> None:
        """The sound goes elsewhere now: the phrase being spoken is recognised as it is, not thrown away."""
        with self._lock:
            self._pending = np.zeros(0, dtype=np.float32)
            if self.triggered:
                self._finish(self.frames)
            else:
                self._clear()

    def set_chunking(self, soft_ms: int, max_ms: int) -> None:
        """Shorter phrases for the cloud: cut at the first short pause after soft_ms, always by max_ms.
        soft_ms = 0 restores the default (pauses of silence_ms, up to the default maximum)."""
        self.soft_frames = soft_ms // FRAME_MS
        self.max_frames = max_ms // FRAME_MS if max_ms else self.default_max_frames

    def _is_speech(self, frame: np.ndarray) -> bool:
        if float(np.sqrt(np.mean(frame * frame))) < self.energy_gate:
            return False
        pcm = (np.clip(frame, -1, 1) * 32767).astype(np.int16).tobytes()
        return self.vad.is_speech(pcm, RATE)

    def _frame(self, frame: np.ndarray) -> None:
        speech = self._is_speech(frame)
        if not self.triggered:
            self.ring.append((frame, speech))
            if sum(s for _, s in self.ring) >= 0.6 * self.ring.maxlen:
                self.triggered = True
                self.seg_id += 1
                self.started_at = time.time() - len(self.ring) * FRAME_MS / 1000
                self.frames = [f for f, _ in self.ring]
                self.speech_count = sum(s for _, s in self.ring)
                self.silence_run = 0
                self.last_partial = 0
                self.ring.clear()
            return

        self.frames.append(frame)
        if speech:
            self.speech_count += 1
            self.silence_run = 0
        else:
            self.silence_run += 1

        if self.silence_run >= self.silence_frames:
            keep = len(self.frames) - self.silence_run + 5
            self._finish(self.frames[:keep])
        elif (self.soft_frames and len(self.frames) >= self.soft_frames
              and self.silence_run >= self.cut_silence_frames):
            self._finish(self.frames[:len(self.frames) - self.silence_run + 3])
        elif len(self.frames) >= self.max_frames:
            self._finish(self.frames)
        elif len(self.frames) - self.last_partial >= self.partial_frames:
            self.last_partial = len(self.frames)
            self.on_partial(self.seg_id, np.concatenate(self.frames), self.started_at)

    def _finish(self, frames: list[np.ndarray]) -> None:
        audio = np.concatenate(frames) if self.speech_count >= self.min_speech_frames else None
        seg_id, started_at = self.seg_id, self.started_at
        self._clear()
        self.on_final(seg_id, audio, started_at)
