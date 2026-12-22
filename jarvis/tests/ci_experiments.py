"""Temporary CI experiments: how to keep the history cheap, and false "yes" from noise."""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

import main  # noqa: E402
from core.brain import SYSTEM_PROMPT  # noqa: E402
from core.config import ascii_safe_path, load_config  # noqa: E402
from core.llm import find_ollama  # noqa: E402
from core.text import parse_yes_no  # noqa: E402
from hands import build_registry  # noqa: E402
from voice.listen import YES_NO_PROMPT, WhisperTranscriber, wake_prompt  # noqa: E402
from voice.wakeword import split_wake_word  # noqa: E402

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "logs" / "exp").resolve()
report: list[str] = []
config = load_config()


def note(line: str) -> None:
    report.append(line)
    print(line, flush=True)
    (OUT / "report.txt").write_text("\n".join(report), encoding="utf-8")


def llm_latency() -> None:
    llm = main.make_llm(config)
    llm.ensure_server()
    tools = build_registry().schemas()
    system = {"role": "system", "content": SYSTEM_PROMPT}

    def user(text):
        return {"role": "user", "content": f"[Agora: terça-feira, 22/12/2026, 10:00]\n{text}"}

    def chat(label, messages, num_predict=64):
        started = time.monotonic()
        response = llm.chat(messages, tools=tools, num_predict=num_predict)
        m = response.metrics
        note(f"{label}: total {time.monotonic() - started:.1f}s; prompt {m.get('prompt_eval_count')} tok "
             f"{m.get('prompt_eval_duration', 0) / 1e9:.1f}s; reply {m.get('eval_count')} tok "
             f"{[c.name for c in response.tool_calls]}")
        return response

    def turn(label, history, text):
        """Run a request like the agent does; returns the messages of this turn."""
        messages = [user(text)]
        for step in range(3):
            response = chat(f"{label} #{step}", [system, *history, *messages])
            entry = {"role": "assistant", "content": response.content}
            if response.tool_calls:
                entry["tool_calls"] = [{"function": {"name": c.name, "arguments": c.arguments}}
                                       for c in response.tool_calls]
            messages.append(entry)
            if not response.tool_calls:
                break
            messages += [{"role": "tool", "tool_name": c.name, "content": "OK: feito."}
                         for c in response.tool_calls]
        return messages

    def restart():
        subprocess.run([find_ollama(), "stop", llm.model], check=False, capture_output=True)
        llm.preload()

    restart()
    primer = turn("P0 primer 'oi' (cold)", [], "oi")
    t1 = turn("P1 append battery", primer, "quanto de bateria?")
    t2 = turn("P2 append notepad", primer + t1, "abre o bloco de notas e escreve olá")
    t3 = turn("P3 append question", primer + t1 + t2, "qual é a capital do Brasil?")
    e1 = turn("E1 drop old turns, keep primer", primer + t3, "e a da Argentina?")
    e2 = turn("E2 append", primer + t3 + e1, "obrigado")
    turn("S1 sliding window without primer", t3 + e1 + e2, "boa tarde")
    restart()
    chat("W0 warm-up with only the system prompt", [system], num_predict=1)
    turn("W1 first request", [], "quanto de bateria?")
    turn("W2 another new conversation", [], "bom dia")
    restart()
    fixed = [user("oi"), {"role": "assistant", "content": "Olá! Como posso ajudar?"}]
    chat("F0 warm-up with a fixed greeting", [system, *fixed, user("ok")], num_predict=1)
    turn("F1 first request after it", fixed, "quanto de bateria?")
    turn("F2 new conversation after it", fixed, "bom dia")


def false_yes() -> None:
    from piper import SynthesisConfig

    from voice.speak import load_piper_voice

    voice = load_piper_voice(config.piper_model_path)
    rng = np.random.default_rng(3)
    rate = 16000

    def speak(text, length_scale=1.0):
        chunks = list(voice.synthesize(text, SynthesisConfig(length_scale=length_scale)))
        audio = np.concatenate([c.audio_int16_array for c in chunks]).astype(np.float32)
        positions = np.arange(0, len(audio), chunks[0].sample_rate / rate)
        audio = np.interp(positions, np.arange(len(audio)), audio)
        return np.concatenate([np.zeros(4800), audio, np.zeros(12800)]).astype(np.int16)

    t = np.arange(rate * 2) / rate
    noises = {
        "ruido baixo": rng.normal(0, 300, rate * 2), "ruido forte": rng.normal(0, 3000, rate * 2),
        "zumbido": 3000 * np.sin(2 * np.pi * 60 * t),
        "teclado": np.where(rng.random(rate * 2) > 0.999, 20000.0, 0.0) + rng.normal(0, 50, rate * 2),
        "acorde": sum(2000 * np.sin(2 * np.pi * f * t) for f in (262, 330, 392)),
        "batida": 6000 * np.sin(2 * np.pi * 100 * t) * (np.sin(2 * np.pi * 2 * t) > 0.9),
    }
    samples = {name: np.clip(a, -32768, 32767).astype(np.int16) for name, a in noises.items()}
    for text in ("Vamos almoçar agora?", "Espera um pouco.", "Que horas são?", "Olha só isso."):
        samples[text] = speak(text)
    answers = {"Sim.": True, "Pode.": True, "Confirmo.": True, "Sim, pode apagar.": True, "Não.": False,
               "Não, cancela.": False, "Deixa pra lá.": False}
    wake = WhisperTranscriber(ascii_safe_path(config.models_dir / f"whisper-{config.voice.wake_model}"), "pt")
    false = []
    for name, audio in samples.items():
        heard = wake.transcribe(audio, beam_size=3, prompt=YES_NO_PROMPT)
        woke = wake.transcribe(audio, beam_size=1, prompt=wake_prompt("jarvis"))
        false.append(f"{name} -> sim/nao={heard!r}:{parse_yes_no(heard)} ativacao={woke!r}:"
                     f"{split_wake_word(woke)[0]}")
    note("ruido e conversa: " + " | ".join(false))
    right = []
    for text, expected in answers.items():
        for scale in (1.0, 0.85):
            heard = wake.transcribe(speak(text, scale), beam_size=3, prompt=YES_NO_PROMPT)
            right.append(parse_yes_no(heard) is expected)
            if parse_yes_no(heard) is not expected:
                note(f"  errou {text!r} -> {heard!r}")
    note(f"sim/nao com {config.voice.wake_model}: {sum(right)}/{len(right)}")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    main.setup_logging(config)
    for step in (false_yes, llm_latency):
        try:
            step()
        except Exception as exc:
            note(f"{step.__name__} failed: {type(exc).__name__}: {exc}")
