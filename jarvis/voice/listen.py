"""Microphone capture, speech segmentation, wake word and speech-to-text (faster-whisper)."""
from __future__ import annotations

import logging
import queue
import threading
import time
from collections import deque
from typing import Any, Callable

import numpy as np

from core.text import fold, parse_yes_no, words
from voice.wakeword import split_wake_word

log = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
FRAME = 480  # 30 ms
_HALLUCINATIONS = ("amara.org", "legendas pela comunidade", "legendado por", "obrigado por assistir",
                   "inscreva-se no canal", "ate o proximo video")
# A short example sentence makes Whisper far better at hearing these words (measured on Windows CI).
YES_NO_PROMPT = "Sim. Não. Pode. Cancela."
# A spoken "yes" only counts as a short answer, not as a word inside a longer conversation.
_MAX_YES_SECONDS = 3.0
_MAX_YES_WORDS = 4


def wake_prompt(wake_word: str) -> str:
    name = wake_word.capitalize()
    return f"{name}, abre o programa. {name}, que horas são?"


class Segmenter:
    """Energy-based voice activity detection with an adaptive noise floor."""

    def __init__(self, min_rms: float = 250, silence_seconds: float = 0.8, max_seconds: float = 15,
                 pre_roll_seconds: float = 0.3, start_frames: int = 3, min_speech_seconds: float = 0.25) -> None:
        self.min_rms = min_rms
        self.silence_frames = max(1, int(silence_seconds * SAMPLE_RATE / FRAME))
        self.max_frames = int(max_seconds * SAMPLE_RATE / FRAME)
        self.start_frames = start_frames
        self.min_speech_frames = int(min_speech_seconds * SAMPLE_RATE / FRAME)
        self._pre_roll: deque = deque(maxlen=max(1, int(pre_roll_seconds * SAMPLE_RATE / FRAME)))
        self.noise_floor = min_rms / 3
        self.reset()

    def reset(self) -> None:
        self._frames: list[np.ndarray] = []
        self._pre_roll.clear()
        self._loud = 0
        self._quiet = 0
        self._voiced = 0
        self.in_speech = False

    def feed(self, frame: np.ndarray) -> np.ndarray | None:
        """Add a frame; returns the whole utterance when it ends."""
        rms = float(np.sqrt(np.mean(np.square(frame.astype(np.float32))))) if len(frame) else 0.0
        threshold = max(self.min_rms, self.noise_floor * 3)
        loud = rms >= threshold
        if not self.in_speech:
            self._pre_roll.append(frame)
            if loud:
                self._loud += 1
                if self._loud >= self.start_frames:
                    self.in_speech = True
                    self._frames = list(self._pre_roll)
                    self._voiced = self._loud
                    self._quiet = 0
            else:
                self._loud = 0
                self.noise_floor = 0.95 * self.noise_floor + 0.05 * rms
            return None
        self._frames.append(frame)
        if loud:
            self._voiced += 1
            self._quiet = 0
        else:
            self._quiet += 1
        if self._quiet < self.silence_frames and len(self._frames) < self.max_frames:
            return None
        utterance = np.concatenate(self._frames) if self._voiced >= self.min_speech_frames else None
        self.reset()
        return utterance


class WhisperTranscriber:
    def __init__(self, model_path: str, language: str = "pt", cpu_threads: int = 0) -> None:
        from faster_whisper import WhisperModel

        self.language = language
        self.model = WhisperModel(model_path, device="cpu", compute_type="int8", cpu_threads=cpu_threads,
                                  local_files_only=True)

    def transcribe(self, audio: np.ndarray, *, beam_size: int = 3, hotwords: str | None = None,
                   prompt: str | None = None) -> str:
        samples = audio.astype(np.float32) / 32768.0
        segments, _ = self.model.transcribe(
            samples, language=self.language, beam_size=beam_size, vad_filter=True,
            condition_on_previous_text=False, without_timestamps=True, hotwords=hotwords,
            initial_prompt=prompt)
        texts = []
        for segment in segments:
            if segment.no_speech_prob > 0.6 and segment.avg_logprob < -0.7:
                continue
            texts.append(segment.text.strip())
        return clean_transcript(" ".join(texts))


def clean_transcript(text: str) -> str:
    """Drop the typical phrases Whisper invents from noise."""
    text = " ".join(text.split())
    if any(phrase in fold(text) for phrase in _HALLUCINATIONS):
        return ""
    return text if any(c.isalnum() for c in text) else ""


class Listener:
    """Continuous microphone loop.

    A sentence is a command when it mentions the wake word, when it follows F8 / the mic button,
    or (as a yes/no answer) while a confirmation is pending.
    """

    def __init__(
        self,
        config: Any,
        *,
        command_stt: Any,
        wake_stt: Any = None,
        on_command: Callable[[str], None],
        is_muted: Callable[[], bool] = lambda: False,
        confirm_pending: Callable[[], bool] = lambda: False,
        on_state: Callable[[str], None] = lambda state: None,
        on_wake: Callable[[], None] = lambda: None,
        stream_factory: Callable | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.command_stt = command_stt
        self.wake_stt = wake_stt or command_stt
        self.on_command = on_command
        self.is_muted = is_muted
        self.confirm_pending = confirm_pending
        self.on_state = on_state
        self.on_wake = on_wake
        self.enabled = True
        self._clock = clock
        self._stream_factory = stream_factory
        self._stream: Any = None
        self._thread: threading.Thread | None = None
        self._frames: queue.Queue = queue.Queue(maxsize=2000)
        self._running = False
        self._armed_until = 0.0
        self._speech_was_armed = False
        self.segmenter = Segmenter(config.min_rms, config.silence_seconds, config.max_utterance_seconds)

    # ---------------------------------------------------------------- control
    @property
    def armed(self) -> bool:
        return self._clock() < self._armed_until

    def arm(self) -> None:
        """Treat the next sentence as a command, no wake word needed (F8 / mic button)."""
        self.enabled = True
        self._armed_until = self._clock() + self.config.listen_seconds_after_wake
        self.on_state("listening")

    def disarm(self) -> None:
        was_armed = self._armed_until > 0
        self._armed_until = 0.0
        self._speech_was_armed = False
        self.segmenter.reset()
        if was_armed:
            self.on_state("idle")

    def start(self) -> None:
        if self._running:
            return
        if self._stream_factory is None:
            import sounddevice

            self._stream_factory = sounddevice.InputStream
        self._stream = self._stream_factory(samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=FRAME,
                                            device=self.config.input_device, callback=self._on_audio)
        self._stream.start()
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True, name="jarvis-mic")
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                log.debug("Error closing the microphone", exc_info=True)
            self._stream = None

    # ------------------------------------------------------------- processing
    def _on_audio(self, indata, frames, time_info, status) -> None:
        if status:
            log.debug("Microphone status: %s", status)
        if not self.enabled or self.is_muted():
            frame = None  # tells the loop to forget any half-heard sentence
        else:
            frame = np.copy(indata[:, 0]) if indata.ndim > 1 else np.copy(indata)
        try:
            self._frames.put_nowait(frame)
        except queue.Full:
            pass

    def _run(self) -> None:
        while self._running:
            try:
                frame = self._frames.get(timeout=0.1)
            except queue.Empty:
                frame = False
            try:
                if frame is not False:
                    self.process_frame(frame)
                self.check_timeout()
            except Exception:
                log.exception("Voice processing failed")
                self.segmenter.reset()

    def process_frame(self, frame: np.ndarray | None) -> None:
        if frame is None:
            self.segmenter.reset()
            self._speech_was_armed = False
            return
        started = not self.segmenter.in_speech
        utterance = self.segmenter.feed(frame)
        if started and self.segmenter.in_speech:
            self._speech_was_armed = self.armed
        if utterance is not None:
            self.process_utterance(utterance)

    def check_timeout(self) -> None:
        if self._armed_until and not self.armed and not self.segmenter.in_speech:
            self.disarm()

    def process_utterance(self, audio: np.ndarray) -> None:
        armed = self._speech_was_armed or self.armed
        self._speech_was_armed = False
        wake = self.config.wake_word
        if self.confirm_pending():
            self._answer(audio)
            return
        if armed:
            self._armed_until = 0.0
            self.on_state("transcribing")
            text = self.command_stt.transcribe(audio)
            found, rest = split_wake_word(text, wake)
            command = rest if found else text
            self.on_state("idle")
            if command:
                self.on_command(command)
            return
        if not self.config.wake_enabled:
            return
        heard = self.wake_stt.transcribe(audio, beam_size=1, prompt=wake_prompt(wake))
        found, command = split_wake_word(heard, wake)
        if not found:
            return
        if self.wake_stt is not self.command_stt:  # the better model must hear the name too
            self.on_state("transcribing")
            text = self.command_stt.transcribe(audio, hotwords=wake.capitalize())
            self.on_state("idle")
            found, command = split_wake_word(text, wake)
            if not found:
                log.info("Wake word not confirmed: %r / %r", heard, text)
                return
        if command:
            self.on_command(command)
        else:  # only "Jarvis": wait for the request
            self.on_wake()
            self.arm()

    def _answer(self, audio: np.ndarray) -> None:
        """A spoken answer to a pending confirmation."""
        text = self.wake_stt.transcribe(audio, beam_size=3, prompt=YES_NO_PROMPT)
        if not text:
            return
        if parse_yes_no(text) is True and (len(audio) > _MAX_YES_SECONDS * SAMPLE_RATE
                                           or len(words(text)) > _MAX_YES_WORDS):
            log.info("Not taking a yes from a longer sentence: %r", text)
            return
        self.on_command(text)
