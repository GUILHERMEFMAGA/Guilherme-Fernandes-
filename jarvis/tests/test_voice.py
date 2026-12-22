"""Wake word, speech segmentation, listening logic and speaking, with synthetic audio."""
from __future__ import annotations

import time
from types import SimpleNamespace

import numpy as np
import pytest

from core.config import VoiceConfig
from voice.listen import FRAME, Listener, Segmenter, clean_transcript
from voice.speak import PiperSpeaker, speech_text
from voice.wakeword import split_wake_word


@pytest.mark.parametrize("heard,command", [
    ("Jarvis, abre o bloco de notas.", "abre o bloco de notas"),
    ("Ok Jarvis abre o Chrome", "abre o Chrome"),
    ("Oi, Járvis! Quanto de bateria?", "Quanto de bateria"),
    ("Jarves abre o Spotify", "abre o Spotify"),
    ("Jar vis, bloqueia a tela", "bloqueia a tela"),
    ("abre o chrome, Jarvis", "abre o chrome"),
    ("Jarvis.", ""),
])
def test_wake_word(heard, command):
    assert split_wake_word(heard) == (True, command)


@pytest.mark.parametrize("heard", ["eu vi o filme do Jarvis ontem", "abre o bloco de notas", "Carlos, vem cá", ""])
def test_no_wake_word(heard):
    assert split_wake_word(heard)[0] is False


def tone(seconds, amplitude=4000):
    samples = int(16000 * seconds)
    return (amplitude * np.sin(np.arange(samples) * 0.2)).astype(np.int16)


def frames(audio):
    return [audio[i:i + FRAME] for i in range(0, len(audio) - FRAME + 1, FRAME)]


def test_segmenter_cuts_one_sentence():
    segmenter = Segmenter(min_rms=250, silence_seconds=0.6)
    stream = np.concatenate([tone(1, 20), tone(1.0), tone(1.0, 20)])
    results = [u for f in frames(stream) if (u := segmenter.feed(f)) is not None]
    assert len(results) == 1
    assert 1.5 < len(results[0]) / 16000 < 2.2  # speech plus pre-roll and trailing silence


def test_segmenter_ignores_clicks_and_limits_length():
    segmenter = Segmenter(min_rms=250, silence_seconds=0.3, max_seconds=2)
    click = np.concatenate([tone(0.5, 10), tone(0.1), tone(0.6, 10)])
    assert all(segmenter.feed(f) is None for f in frames(click))
    long = [u for f in frames(tone(5)) if (u := segmenter.feed(f)) is not None]
    assert len(long) >= 2 and len(long[0]) <= 2 * 16000 + 16000 * 0.3


class FakeSTT:
    def __init__(self, *texts):
        self.texts = list(texts)
        self.calls = []

    def transcribe(self, audio, **options):
        self.calls.append(options)
        return self.texts.pop(0)


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


def make_listener(command=(), wake=None, **overrides):
    heard, states, woke = [], [], []
    command_stt = FakeSTT(*command)
    listener = Listener(VoiceConfig(**overrides), command_stt=command_stt,
                        wake_stt=FakeSTT(*wake) if wake is not None else None,
                        on_command=heard.append, on_state=states.append, on_wake=lambda: woke.append(1),
                        clock=Clock())
    return listener, heard, states, woke


def test_wake_word_then_command_with_the_better_model():
    listener, heard, _, _ = make_listener(command=["Jarvis, abre o bloco de notas"],
                                          wake=["jarves abre o bloco de nota"])
    listener.process_utterance(tone(1))
    assert heard == ["abre o bloco de notas"]


def test_speech_without_wake_word_is_ignored():
    listener, heard, _, _ = make_listener(command=[], wake=["vamos almoçar?"])
    listener.process_utterance(tone(1))
    assert heard == [] and listener.command_stt.calls == []


def test_only_the_name_arms_for_the_next_sentence():
    listener, heard, states, woke = make_listener(command=["Jarvis.", "quanto de bateria?"], wake=["Jarvis."])
    listener.process_utterance(tone(1))
    assert woke == [1] and listener.armed and heard == []
    listener.process_utterance(tone(1))
    assert heard == ["quanto de bateria?"] and not listener.armed


def test_f8_needs_no_wake_word_and_times_out():
    listener, heard, states, _ = make_listener(command=["abre a calculadora"], wake_enabled=False)
    listener.process_utterance(tone(1))
    assert heard == []  # wake word disabled: only F8 works
    listener.arm()
    listener.process_utterance(tone(1))
    assert heard == ["abre a calculadora"]
    listener.arm()
    listener._clock.now += 10
    listener.check_timeout()
    assert not listener.armed and states[-1] == "idle"


def test_answers_to_confirmations_need_no_wake_word():
    listener, heard, _, _ = make_listener(command=["Sim."])
    listener.confirm_pending = lambda: True
    listener.process_utterance(tone(1))
    assert heard == ["Sim."]
    assert "Sim" in listener.command_stt.calls[0]["prompt"]


@pytest.mark.parametrize("seconds,text,taken", [
    (1.5, "Sim.", True), (1.5, "Pode sim.", True), (6, "Sim.", False),
    (2, "sim, mas depois a gente vê", False), (6, "Não, deixa.", True),
])
def test_yes_must_be_a_short_answer(seconds, text, taken):
    listener, heard, _, _ = make_listener(command=[], wake=[text])
    listener.confirm_pending = lambda: True
    listener.process_utterance(tone(seconds))
    assert heard == ([text] if taken else [])


def test_the_better_model_must_confirm_the_wake_word():
    listener, heard, _, _ = make_listener(command=["Já vi esse filme."], wake=["Jarvis e filme."])
    listener.process_utterance(tone(1))
    assert heard == [] and "Jarvis" in listener.wake_stt.calls[0]["prompt"]


def test_muted_audio_is_dropped():
    listener, heard, _, _ = make_listener(command=[])
    listener.is_muted = lambda: True
    listener._on_audio(tone(0.03).reshape(-1, 1), FRAME, None, None)
    assert listener._frames.get_nowait() is None


def test_listener_thread_processes_a_stream():
    listener, heard, _, _ = make_listener(command=["Jarvis, bloqueia a tela"], wake=["Jarvis bloqueia a tela"])

    class Stream:
        def __init__(self, **options):
            self.callback = options["callback"]

        def start(self):
            for f in frames(np.concatenate([tone(0.3, 10), tone(1), tone(1.2, 10)])):
                self.callback(f.reshape(-1, 1), FRAME, None, None)

        def stop(self):
            pass

        def close(self):
            pass

    listener._stream_factory = Stream
    listener.start()
    deadline = time.monotonic() + 3
    while not heard and time.monotonic() < deadline:
        time.sleep(0.02)
    listener.stop()
    assert heard == ["bloqueia a tela"]


def test_whisper_noise_phrases_are_dropped():
    assert clean_transcript("Legendas pela comunidade Amara.org") == ""
    assert clean_transcript(" ... ") == ""
    assert clean_transcript("abre  o chrome") == "abre o chrome"


def test_speech_text_is_easy_to_hear():
    text = speech_text("**Criei** 'C:\\Users\\ana\\Desktop\\a.txt' 🎉 veja https://x.com/abc")
    assert text == "Criei 'a.txt' veja um link"


class FakeStream:
    opened: list = []

    def __init__(self, **options):
        self.options = options
        self.written = 0
        self.aborted = False
        FakeStream.opened.append(self)

    def start(self):
        pass

    def write(self, block):
        assert block.dtype == np.int16 and block.shape[1] == 1
        self.written += len(block)
        time.sleep(len(block) / self.options["samplerate"])  # real playback blocks

    def stop(self):
        pass

    def abort(self):
        self.aborted = True

    def close(self):
        pass


class FakeVoice:
    def __init__(self, seconds=0.2):
        self.seconds = seconds
        self.texts = []

    def synthesize(self, text):
        self.texts.append(text)
        yield SimpleNamespace(audio_int16_array=np.zeros(int(22050 * self.seconds), np.int16), sample_rate=22050)


def test_speaker_plays_and_reports_state():
    FakeStream.opened.clear()
    states = []
    voice = FakeVoice()
    speaker = PiperSpeaker(lambda: voice, on_state=states.append, stream_factory=FakeStream)
    speaker.say("Olá!")
    assert speaker.is_speaking
    assert speaker.wait_idle(3)
    assert voice.texts == ["Olá!"] and FakeStream.opened[0].written == int(22050 * 0.2)
    assert states == [True, False]
    speaker.close()


def test_speaker_without_output_device_warns_once():
    def no_device(**options):
        raise RuntimeError("Error querying device -1")

    errors = []
    speaker = PiperSpeaker(lambda: FakeVoice(), stream_factory=no_device, on_error=errors.append)
    speaker.say("um")
    speaker.say("dois")
    assert speaker.wait_idle(2)
    assert errors == ["Error querying device -1"]
    speaker.close()


def test_speaker_stops_quickly():
    FakeStream.opened.clear()
    speaker = PiperSpeaker(lambda: FakeVoice(seconds=5), stream_factory=FakeStream)
    speaker.say("uma frase longa")
    speaker.say("outra")
    time.sleep(0.2)
    started = time.monotonic()
    speaker.stop()
    assert speaker.wait_idle(2) and time.monotonic() - started < 0.5
    assert FakeStream.opened[0].aborted and len(FakeStream.opened) == 1
    time.sleep(0.4)
    assert not speaker.is_speaking
    speaker.close()
