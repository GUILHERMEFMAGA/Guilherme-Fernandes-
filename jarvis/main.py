"""JARVIS - assistente local para Windows 10/11.

    python main.py            interface gráfica (voz e texto)
    python main.py --text     conversa no terminal, sem voz
    python main.py --check    verifica a instalação
"""
from __future__ import annotations

import sys

sys.coinit_flags = 0  # COM multithreaded: pywinauto/pycaw run on worker threads (set before imports)

import warnings

warnings.filterwarnings("ignore", message=".*coinit_flags.*|Revert to STA COM.*", category=UserWarning)

import argparse
import logging
import logging.handlers
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from core.cancel import CancelToken  # noqa: E402
from core.config import Config, ConfigError, ascii_safe_path, load_config, resolve_model  # noqa: E402
from core.llm import LLMError, OllamaClient  # noqa: E402

log = logging.getLogger("jarvis")


def setup_logging(config: Config, debug: bool = False) -> None:
    config.logs_dir.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(config.logs_dir / "jarvis.log", maxBytes=2_000_000,
                                                   backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    for noisy in ("comtypes", "PIL", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    if sys.stderr is None:  # pythonw.exe: libraries that print must not crash
        sys.stderr = open(config.logs_dir / "stderr.log", "a", encoding="utf-8")  # noqa: SIM115
    if sys.stdout is None:
        sys.stdout = sys.stderr


def set_dpi_awareness() -> None:
    """Make screen coordinates (clicks, screenshots) match real pixels on scaled displays."""
    if sys.platform == "win32":
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except (AttributeError, OSError):
            ctypes.windll.user32.SetProcessDPIAware()


def show_error(message: str) -> None:
    log.error(message)
    print(message, file=sys.stderr)
    if sys.platform == "win32" and Path(sys.executable).name.lower() == "pythonw.exe":
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, "JARVIS", 0x10)


def already_running() -> bool:
    """Two instances would both react to "Jarvis"; a named mutex prevents it."""
    if sys.platform != "win32":
        return False
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW(None, False, "Local\\JarvisAssistant")
    return ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS


def make_llm(config: Config) -> OllamaClient:
    llm = config.llm
    return OllamaClient(llm.host, resolve_model(llm), num_ctx=llm.num_ctx, temperature=llm.temperature,
                        think=llm.think, keep_alive=llm.keep_alive, timeout=llm.timeout_seconds)


def llm_problem(llm: OllamaClient) -> str | None:
    """Portuguese explanation of why the model cannot be used, or ``None``."""
    if not llm.ensure_server():
        return ("O Ollama não está em execução e não consegui iniciá-lo. Instale o Ollama "
                "(https://ollama.com/download) e rode o setup.bat.")
    try:
        if not llm.has_model():
            return f"O modelo '{llm.model}' não está instalado. Rode o setup.bat ou 'ollama pull {llm.model}'."
    except LLMError as exc:
        return str(exc)
    return None


def build(config: Config, *, speaker=None, on_event=None, console_mode: bool = False, llm=None, desktop=None,
          paths=None, memory=None):
    """Create the assistant (dependencies can be replaced in tests)."""
    from core.assistant import create_assistant
    from core.memory import Memory
    from hands import build_registry
    from hands.desktop import create_path_policy, create_windows_desktop
    from hands.system import TimerManager

    return create_assistant(
        config,
        llm=llm or make_llm(config),
        memory=memory or Memory(config.data_dir / "memory.db"),
        desktop=desktop or create_windows_desktop(),
        paths=paths or create_path_policy(str(config.root_dir)),
        timers=TimerManager(),
        registry=build_registry(),
        speaker=speaker,
        on_event=on_event,
        console_mode=console_mode,
    )


# ------------------------------------------------------------------------------- text mode
def console_events(kind: str, payload: dict) -> None:
    if kind == "reply":
        print(f"JARVIS: {payload['text']}")
    elif kind == "action":
        print(f"   > {payload['text']}")
    elif kind == "action_result":
        print(f"   {'OK' if payload['ok'] else 'ERRO'}: {payload['text']}")
    elif kind == "notice":
        print(f"   * {payload['text']}")


def console_confirm(assistant):
    from core.text import parse_yes_no

    def ask(request) -> None:
        try:
            answer = input(f"   ? {request.question} (s/n): ")
        except (EOFError, KeyboardInterrupt):
            answer = "n"
        request.resolve(parse_yes_no(answer) is True)

    assistant.confirmer.handler = ask


def warm_up(llm: OllamaClient, assistant, cancel: CancelToken | None = None) -> str | None:
    """Load the model and let it read the instructions; returns an error message or ``None``."""
    try:
        llm.preload()
        assistant.brain.warm_up(cancel)
    except LLMError as exc:
        return str(exc)
    return None


def unload_model(llm: OllamaClient) -> None:
    try:
        llm.unload()
    except LLMError:
        log.info("Could not unload the model", exc_info=True)


def run_text(config: Config, assistant=None) -> int:
    llm = None
    if assistant is None:
        llm = make_llm(config)
        problem = llm_problem(llm)
        if problem:
            show_error(problem)
            return 1
        assistant = build(config, llm=llm, on_event=console_events, console_mode=True)
        print(f"Carregando o modelo {llm.model} (na primeira vez pode levar um ou dois minutos)...")
        try:
            error = warm_up(llm, assistant)
        except KeyboardInterrupt:
            error = "Carregamento interrompido; o primeiro pedido vai demorar mais."
        if error:
            print(error)
    assistant.on_event = console_events
    console_confirm(assistant)
    from core.hotkeys import start_hotkeys

    start_hotkeys(None, assistant.stop)
    print("JARVIS em modo texto. Digite um pedido ('sair' para encerrar, Ctrl+C ou F12 para parar).")
    while True:
        try:
            text = input("Você: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if text.lower() in ("sair", "exit", "quit"):
            break
        if text:
            assistant.handle_text(text)
    assistant.shutdown()
    if llm:
        unload_model(llm)
    return 0


# -------------------------------------------------------------------------------- UI mode
class VoiceController:
    """Creates and connects microphone and speech; loading happens in the background."""

    def __init__(self, config: Config, assistant, post) -> None:
        self.config = config
        self.assistant = assistant
        self.post = post
        self.speaker = None
        self.listener = None
        self.mic_enabled = True

    def start_speaker(self) -> None:
        if not (self.config.voice.speak_replies and self.config.piper_model_path.exists()):
            if self.config.voice.speak_replies:
                self.post("notice", {"text": "Voz do Piper não encontrada; respondo só por texto. "
                                             "Rode o setup.bat."})
            return
        from voice.speak import PiperSpeaker, load_piper_voice

        model = self.config.piper_model_path

        def speech_failed(error: str) -> None:
            self.post("notice", {"text": "Não consegui tocar o áudio (há um alto-falante ou fone ligado?). "
                                         "As respostas continuam na tela."})

        self.speaker = PiperSpeaker(lambda: load_piper_voice(model), output_device=self.config.voice.output_device,
                                    on_state=lambda value: self.post("speaking", {"value": value}),
                                    on_error=speech_failed)
        self.speaker.preload()
        self.assistant.speaker = self.speaker

    def start_listener(self) -> None:
        self.post("loading", {"value": True, "source": "voice"})
        try:
            from voice.listen import Listener, WhisperTranscriber

            voice = self.config.voice
            if not self.config.whisper_dir.exists():
                raise RuntimeError("modelo de reconhecimento não encontrado (rode o setup.bat)")
            command_stt = WhisperTranscriber(ascii_safe_path(self.config.whisper_dir), voice.language)
            wake_dir = self.config.models_dir / f"whisper-{voice.wake_model}"
            wake_stt = command_stt  # the faster model also hears the yes/no answers
            if voice.wake_model != voice.stt_model and wake_dir.exists():
                wake_stt = WhisperTranscriber(ascii_safe_path(wake_dir), voice.language)
            listener = Listener(
                voice, command_stt=command_stt, wake_stt=wake_stt,
                on_command=lambda text: self.assistant.submit(text, source="voice"),
                is_muted=lambda: self.speaker is not None and self.speaker.is_speaking,
                confirm_pending=lambda: self.assistant.confirmer.pending is not None,
                on_state=lambda state: self.post("listen", {"state": state}),
                on_wake=lambda: self.speaker.beep() if self.speaker else None,
            )
            listener.enabled = self.mic_enabled
            listener.start()
            self.listener = listener
            self.post("notice", {"text": "Voz pronta. Diga \"Jarvis\" ou aperte F8." if voice.wake_enabled
                                 else "Voz pronta. Aperte F8 para falar."})
        except Exception as exc:
            log.exception("Voice input unavailable")
            reason = "nenhum microfone encontrado" if "querying device" in str(exc).lower() else str(exc)
            self.post("notice", {"text": f"Voz indisponível: {reason}. O texto continua funcionando."})
        finally:
            self.post("loading", {"value": False, "source": "voice"})

    def talk(self) -> None:
        if self.listener is None:
            self.post("notice", {"text": "A voz ainda está carregando (ou não está disponível)."})
            return
        if self.speaker and self.speaker.is_speaking:
            self.speaker.stop()
        if self.speaker:
            self.speaker.beep()
        self.listener.arm()

    def set_mic(self, enabled: bool) -> None:
        self.mic_enabled = enabled
        if self.listener:
            self.listener.enabled = enabled
            if not enabled:
                self.listener.disarm()

    def stop(self) -> None:
        if self.listener:
            self.listener.disarm()

    def close(self) -> None:
        if self.listener:
            self.listener.stop()
        if self.speaker:
            self.speaker.close()


def run_ui(config: Config) -> int:
    from core.hotkeys import start_hotkeys
    from ui.app import JarvisApp

    llm = make_llm(config)
    app_holder: dict = {}

    def post(kind: str, payload: dict) -> None:
        if "app" in app_holder:
            app_holder["app"].post(kind, payload)

    assistant = build(config, llm=llm, on_event=post)
    voice = VoiceController(config, assistant, post) if config.voice.enabled else None

    def close() -> None:
        assistant.shutdown()
        if voice:
            voice.close()
        unload_model(llm)
        assistant.brain.memory.close()

    app = JarvisApp(assistant, subtitle=f"assistente local e offline · {llm.model}",
                    on_talk=voice.talk if voice else None,
                    on_mic_toggle=voice.set_mic if voice else None, on_close=close)
    app_holder["app"] = app
    assistant.start()

    def stop_all() -> None:
        assistant.stop()
        if voice:
            voice.stop()

    if start_hotkeys(voice.talk if voice else None, stop_all) is None:
        app.root.bind("<F12>", lambda event: stop_all())
        if voice:
            app.root.bind("<F8>", lambda event: voice.talk())

    def prepare(cancel: CancelToken) -> None:
        post("loading", {"value": True, "source": "model"})
        try:
            problem = llm_problem(llm)
            if problem:
                post("notice", {"text": problem})
                return
            post("notice", {"text": f"Carregando o modelo {llm.model} (na primeira vez pode levar um ou dois "
                                    "minutos)…"})
            post("notice", {"text": warm_up(llm, assistant, cancel) or "Modelo pronto."})
        finally:
            post("loading", {"value": False, "source": "model"})

    assistant.run_in_background(prepare)  # typed requests wait until the model is ready
    if voice:
        voice.start_speaker()
        threading.Thread(target=voice.start_listener, daemon=True, name="voice-loader").start()
    app.run()
    return 0


# ------------------------------------------------------------------------------- check mode
def run_check(config: Config) -> int:
    failures = 0

    def report(ok: bool, label: str, hint: str = "") -> None:
        nonlocal failures
        failures += not ok
        print(f"[{'OK' if ok else 'FALHA'}] {label}" + ("" if ok or not hint else f" -> {hint}"))

    report(sys.version_info[:2] == (3, 11), f"Python {sys.version.split()[0]}", "use o Python 3.11 (setup.bat)")
    modules = ["yaml", "psutil", "numpy", "customtkinter", "sounddevice", "faster_whisper", "piper",
               "send2trash", "pyautogui", "pynput"]
    if sys.platform == "win32":  # COM libraries first: PortAudio (sounddevice) would pick another mode
        modules = ["win32com.client", "comtypes", "pycaw.pycaw", "pywinauto"] + modules
    for name in modules:
        try:
            __import__(name)
            report(True, f"biblioteca {name}")
        except Exception as exc:
            report(False, f"biblioteca {name}", f"{exc} (rode o setup.bat)")
    llm = make_llm(config)
    problem = llm_problem(llm)
    report(problem is None, f"modelo {llm.model} no Ollama", problem or "")
    if config.voice.enabled:
        voice = config.voice
        for size in {voice.stt_model, voice.wake_model}:
            report((config.models_dir / f"whisper-{size}" / "model.bin").exists(),
                   f"modelo de voz-para-texto '{size}'", "rode o setup.bat")
        report(config.piper_model_path.exists() and Path(f"{config.piper_model_path}.json").exists(),
               f"voz {voice.tts_voice}", "rode o setup.bat")
        try:
            import sounddevice

            device = sounddevice.query_devices(voice.input_device, "input")
            report(True, f"microfone: {device['name']}")
        except Exception as exc:  # not a failure: text mode works without a microphone
            print(f"[AVISO] microfone não encontrado ({exc}); o modo texto funciona mesmo assim.")
    print("Tudo certo!" if not failures else f"{failures} item(ns) com problema.")
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="JARVIS - assistente local para Windows")
    parser.add_argument("--text", action="store_true", help="conversa no terminal, sem voz")
    parser.add_argument("--check", action="store_true", help="verifica a instalação")
    parser.add_argument("--debug", action="store_true", help="log detalhado")
    args = parser.parse_args(argv)
    try:
        config = load_config()
    except ConfigError as exc:
        show_error(str(exc))
        return 1
    setup_logging(config, args.debug)
    if args.check:
        return run_check(config)
    if sys.platform != "win32":
        show_error("O JARVIS controla apenas o Windows 10 ou 11.")
        return 1
    set_dpi_awareness()
    try:
        if args.text:
            return run_text(config)
        if already_running():
            show_error("O JARVIS já está aberto.")
            return 1
        return run_ui(config)
    except Exception as exc:
        log.exception("Fatal error")
        show_error(f"O JARVIS não conseguiu iniciar: {exc}\nDetalhes em logs\\jarvis.log.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
