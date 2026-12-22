"""Temporary CI experiments: Ollama prompt-cache behaviour and wake-word accuracy per Whisper model."""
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
from voice.wakeword import split_wake_word  # noqa: E402

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "logs" / "exp").resolve()
report: list[str] = []
config = load_config()


def note(line: str) -> None:
    report.append(line)
    print(line, flush=True)
    (OUT / "report.txt").write_text("\n".join(report), encoding="utf-8")


def llm_cache() -> None:
    llm = main.make_llm(config)
    llm.ensure_server()
    show = subprocess.run([find_ollama(), "show", llm.model], capture_output=True, text=True, encoding="utf-8",
                          errors="replace").stdout
    note("ollama show: " + " | ".join(line.strip() for line in show.splitlines() if line.strip())[:600])
    subprocess.run([find_ollama(), "stop", llm.model], check=False, capture_output=True)
    llm.preload()
    tools = build_registry().schemas()
    system = {"role": "system", "content": SYSTEM_PROMPT}

    def user(text):
        return {"role": "user", "content": f"[Agora: terça-feira, 22/12/2026, 10:00]\n{text}"}

    def chat(label, messages):
        started = time.monotonic()
        response = llm.chat(messages, tools=tools, num_predict=48)
        m = response.metrics
        note(f"{label}: total {time.monotonic() - started:.1f}s; prompt {m.get('prompt_eval_count')} tok "
             f"{m.get('prompt_eval_duration', 0) / 1e9:.1f}s; reply {m.get('eval_count')} tok "
             f"{m.get('eval_duration', 0) / 1e9:.1f}s; calls {[c.name for c in response.tool_calls]}; "
             f"thinking {len(response.thinking)}")
        return {"role": "assistant", "content": response.content or "Certo."}

    u1 = user("oi, tudo bem?")
    a1 = chat("A cold", [system, u1])
    u2 = user("me conta uma piada curta")
    a2 = chat("B append only", [system, u1, a1, u2])
    chat("C same history, other last message", [system, u1, a1, user("qual é a capital do Brasil?")])
    chat("D append after C", [system, u1, a1, u2, a2, user("e outra?")])
    chat("E oldest turn dropped", [system, u2, a2, user("obrigado")])
    chat("F brand new conversation", [system, user("bom dia")])
    chat("G brand new again", [system, user("boa noite")])


def resample(audio: np.ndarray, rate: int) -> np.ndarray:
    positions = np.arange(0, len(audio), rate / 16000)
    return np.interp(positions, np.arange(len(audio)), audio)


def voice_models() -> None:
    from faster_whisper import WhisperModel
    from faster_whisper.utils import download_model
    from piper import SynthesisConfig

    from voice.speak import load_piper_voice

    voice = load_piper_voice(config.piper_model_path)
    rng = np.random.default_rng(7)

    def synthesize(text, length_scale, noise):
        chunks = list(voice.synthesize(text, SynthesisConfig(length_scale=length_scale)))
        audio = np.concatenate([c.audio_int16_array for c in chunks]).astype(np.float32)
        audio = resample(audio, chunks[0].sample_rate)
        silence = np.zeros(4800, np.float32)
        audio = np.concatenate([silence, audio * (0.5 if noise else 1.0), silence])
        audio = audio + rng.normal(0, noise, len(audio)) if noise else audio
        return np.clip(audio, -32768, 32767).astype(np.float32) / 32768.0

    positives = ["Jarvis, abre o bloco de notas.", "Jarvis, abre a calculadora.", "Jarvis, quanto de bateria?",
                 "Jarvis, apaga o arquivo teste.", "Jarvis, aumenta o volume.", "Jarvis.",
                 "Oi Jarvis, que horas são?", "Ei Jarvis, tira um print."]
    negatives = ["Você viu o jogo ontem à noite?", "Abre o bloco de notas.", "Já vi esse filme.",
                 "Vamos almoçar agora?"]
    answers = [("Sim.", True), ("Não.", False), ("Pode sim.", True), ("Não, cancela.", False)]
    variants = [(1.0, 0), (0.85, 350)]  # normal; faster, quieter and noisy
    audio = {(t, v): synthesize(t, *v) for t in positives + negatives + [a for a, _ in answers] for v in variants}

    base_dir = config.models_dir / "whisper-base"
    if not (base_dir / "model.bin").exists():
        download_model("base", output_dir=str(base_dir))
    models = {name: WhisperModel(ascii_safe_path(config.models_dir / f"whisper-{name}"), device="cpu",
                                 compute_type="int8", local_files_only=True) for name in ("tiny", "base", "small")}

    def hear(model, samples, beam, **options):
        segments, _ = model.transcribe(samples, language="pt", beam_size=beam, vad_filter=True,
                                       condition_on_previous_text=False, without_timestamps=True, **options)
        return " ".join(s.text.strip() for s in segments)

    wake_options = {"nada": {}, "hotwords": {"hotwords": "Jarvis"},
                    "prompt": {"initial_prompt": "Jarvis, abre o programa. Jarvis, que horas são?"}}
    for name, model in models.items():
        for label, options in wake_options.items():
            misses, false = [], []
            started = time.monotonic()
            for text in positives + negatives:
                for variant in variants:
                    heard = hear(model, audio[text, variant], 1, **options)
                    found = split_wake_word(heard)[0]
                    if text in positives and not found:
                        misses.append(heard)
                    if text in negatives and found:
                        false.append(heard)
            average = (time.monotonic() - started) / (len(positives + negatives) * len(variants))
            note(f"wake {name}/{label}: acertou {len(positives) * 2 - len(misses)}/{len(positives) * 2}, "
                 f"falsos {len(false)}/{len(negatives) * 2}, {average:.2f}s; erros {misses[:6]} {false[:3]}")

    yes_no_options = {"hotwords": {"hotwords": "sim, não"}, "prompt": {"initial_prompt": "Sim. Não. Pode. Cancela."},
                      "nada": {}}
    for name in ("base", "small"):
        for label, options in yes_no_options.items():
            wrong = []
            started = time.monotonic()
            for text, expected in answers:
                for variant in variants:
                    heard = hear(models[name], audio[text, variant], 3, **options)
                    if parse_yes_no(heard) is not expected:
                        wrong.append(f"{text}->{heard}")
            note(f"sim/nao {name}/{label}: {8 - len(wrong)}/8, {(time.monotonic() - started) / 8:.2f}s; {wrong[:6]}")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    main.setup_logging(config)
    for step in (llm_cache, voice_models):
        try:
            step()
        except Exception as exc:
            note(f"{step.__name__} failed: {type(exc).__name__}: {exc}")
