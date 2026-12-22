"""Text-to-speech with Piper, played through sounddevice."""
from __future__ import annotations

import logging
import queue
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np

from core.config import ascii_safe_path

log = logging.getLogger(__name__)

_MAX_SPOKEN = 600
_TAIL_SECONDS = 0.35  # keep the microphone muted a moment after speaking


def speech_text(text: str) -> str:
    """Make a reply pleasant to hear: no links, full paths, markdown or emojis."""
    text = re.sub(r"https?://\S+", "um link", text or "")
    text = re.sub(r"[A-Za-z]:\\(?:[^\\/:*?\"<>|\r\n']+\\)*", "", text)  # keep only the file name
    text = re.sub(r"[*_#`>|]", " ", text)
    text = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF]", "", text)
    text = " ".join(text.split())
    if len(text) > _MAX_SPOKEN:
        cut = text.rfind(". ", 0, _MAX_SPOKEN)
        text = text[:cut + 1 if cut > 100 else _MAX_SPOKEN] + " O resto está na tela."
    return text


def load_piper_voice(model_path: str | Path):
    """Load the voice, tolerating accented Windows user names in the install path."""
    import piper
    from piper import PiperVoice

    data_dir = Path(piper.__file__).parent / "espeak-ng-data"
    return PiperVoice.load(str(model_path), espeak_data_dir=ascii_safe_path(data_dir))


class PiperSpeaker:
    """Queued, interruptible speech on its own thread."""

    def __init__(self, voice_loader: Callable[[], Any], *, output_device=None,
                 on_state: Callable[[bool], None] | None = None, stream_factory: Callable | None = None,
                 on_error: Callable[[str], None] | None = None) -> None:
        self._loader = voice_loader
        self.on_error = on_error or (lambda message: None)
        self._failed = False
        self._voice: Any = None
        self.output_device = output_device
        self.on_state = on_state or (lambda speaking: None)
        self._stream_factory = stream_factory
        self._queue: queue.Queue = queue.Queue()
        self._generation = 0
        self._lock = threading.Lock()
        self._busy = 0  # items queued or playing
        self._quiet_at = 0.0
        self._idle = threading.Event()
        self._idle.set()
        self._thread = threading.Thread(target=self._run, daemon=True, name="jarvis-voice")
        self._thread.start()

    # --------------------------------------------------------------- public
    @property
    def is_speaking(self) -> bool:
        return self._busy > 0 or time.monotonic() < self._quiet_at

    def say(self, text: str) -> None:
        spoken = speech_text(text)
        if not spoken:
            return
        with self._lock:
            self._busy += 1
            self._idle.clear()
            self._queue.put((self._generation, spoken))

    def stop(self) -> None:
        """Interrupt the current sentence and drop everything queued."""
        with self._lock:
            self._generation += 1

    def wait_idle(self, timeout: float | None = None) -> bool:
        return self._idle.wait(timeout)

    def preload(self) -> None:
        self._queue.put((self._generation, None))

    def beep(self, frequency: float = 880, seconds: float = 0.12) -> None:
        rate = 22_050
        time_axis = np.arange(int(rate * seconds)) / rate
        tone = (np.sin(2 * np.pi * frequency * time_axis) * 6000).astype(np.int16)
        with self._lock:
            self._busy += 1
            self._idle.clear()
            self._queue.put((self._generation, (tone, rate)))

    def close(self) -> None:
        self.stop()
        self._queue.put(None)
        self._thread.join(timeout=2)

    # --------------------------------------------------------------- worker
    def _voice_model(self):
        if self._voice is None:
            self._voice = self._loader()
        return self._voice

    def _open(self, rate: int):
        factory = self._stream_factory
        if factory is None:
            import sounddevice

            factory = sounddevice.OutputStream
        stream = factory(samplerate=rate, channels=1, dtype="int16", device=self.output_device)
        stream.start()
        return stream

    def _chunks(self, item):
        if isinstance(item, tuple):  # beep
            yield item
            return
        for chunk in self._voice_model().synthesize(item):
            yield chunk.audio_int16_array, chunk.sample_rate

    def _play(self, generation: int, item) -> None:
        stream = None
        try:
            for samples, rate in self._chunks(item):
                if generation != self._generation:
                    break
                if stream is None:
                    stream = self._open(rate)
                block = max(1, rate // 20)  # 50 ms, so stopping is quick
                for start in range(0, len(samples), block):
                    if generation != self._generation:
                        break
                    stream.write(np.asarray(samples[start:start + block], dtype=np.int16).reshape(-1, 1))
        finally:
            if stream is not None:
                if generation != self._generation:
                    stream.abort()
                else:
                    stream.stop()
                stream.close()

    def _run(self) -> None:
        while True:
            entry = self._queue.get()
            if entry is None:
                return
            generation, item = entry
            if item is None:
                try:
                    self._voice_model()
                except Exception:
                    log.exception("Could not load the voice")
                continue
            try:
                if generation == self._generation:
                    self.on_state(True)
                    self._play(generation, item)
                    self._failed = False
            except Exception as exc:
                if not self._failed:  # no speaker: warn once, not on every reply
                    self._failed = True
                    log.exception("Speech failed")
                    self.on_error(str(exc))
            finally:
                with self._lock:
                    self._busy -= 1
                    self._quiet_at = time.monotonic() + _TAIL_SECONDS
                    finished = self._busy == 0
                if finished:
                    self._idle.set()
                    self.on_state(False)
