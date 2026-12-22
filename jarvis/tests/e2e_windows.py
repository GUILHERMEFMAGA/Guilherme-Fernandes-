"""Real end-to-end check for a Windows machine with Ollama and the models installed (used by CI).

It opens Notepad and types in it, creates and deletes its own test file, and shows the UI.
Run:  .venv\\Scripts\\python.exe tests\\e2e_windows.py [report_folder]
"""
from __future__ import annotations

import sys

sys.coinit_flags = 0

import os  # noqa: E402
import platform  # noqa: E402
import re  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402
import traceback  # noqa: E402
from pathlib import Path  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import main  # noqa: E402
from core.assistant import initialize_com  # noqa: E402
from core.config import ascii_safe_path, load_config, resolve_model  # noqa: E402

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "logs" / "e2e").resolve()
TEST_FILE = "jarvis_teste_e2e.txt"
report: list[str] = []
results: dict[str, bool] = {}


def note(line: str) -> None:
    report.append(line)
    print(line, flush=True)
    (OUT / "report.txt").write_text("\n".join(report), encoding="utf-8")


def check(name: str, ok: bool, detail: str = "") -> None:
    results[name] = bool(ok)
    note(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail else ""))


def save_small(path: Path, max_bytes: int = 26_000) -> None:
    """Full-screen screenshot, 640 px wide, small enough to send back as CI annotations."""
    from PIL import ImageGrab

    image = ImageGrab.grab().convert("RGB")
    image = image.resize((640, round(image.height * 640 / image.width)))
    for quality in (50, 40, 30, 22, 15):
        image.save(path, quality=quality)
        if path.stat().st_size <= max_bytes:
            return


def section(function):
    note(f"== {function.__name__} ==")
    try:
        function()
    except Exception:
        check(function.__name__, False, traceback.format_exc()[-1500:])


config = load_config()
events: list[tuple[str, dict]] = []
answers: list[bool] = []
questions: list[str] = []
state: dict = {}


def on_event(kind: str, payload: dict) -> None:
    events.append((kind, payload))


def make_assistant():
    assistant = main.build(config, llm=state["llm"], on_event=on_event)

    def confirm(request) -> None:
        questions.append(request.question)
        request.resolve(answers.pop(0) if answers else False)

    assistant.confirmer.handler = confirm
    state["assistant"] = assistant
    return assistant


def ask(text: str):
    events.clear()
    started = time.monotonic()
    result = state["assistant"].handle_text(text)
    elapsed = time.monotonic() - started
    calls = ", ".join(f"{a.name}({a.args}) -> {'ok' if a.result.ok else 'ERRO'} {a.result.message[:160]}"
                      for a in result.actions)
    note(f"  pedido: {text!r} ({elapsed:.1f}s)\n  ferramentas: {calls or '(nenhuma)'}\n  resposta: {result.reply!r}")
    return result


def environment() -> None:
    import psutil

    note(f"Windows {platform.version()} | Python {platform.python_version()} | "
         f"RAM {psutil.virtual_memory().total / 1024**3:.1f} GB | CPUs {os.cpu_count()}")
    llm = main.make_llm(config)
    state["llm"] = llm
    problem = main.llm_problem(llm)
    check("ollama_and_model", problem is None, problem or llm.model)
    started = time.monotonic()
    llm.preload()
    note(f"  modelo carregado em {time.monotonic() - started:.1f}s; modelo por RAM sem override: "
         f"{resolve_model(type(config.llm)())}")


def windows_backend() -> None:
    from hands.desktop import create_path_policy, create_windows_desktop

    desktop = create_windows_desktop()
    paths = create_path_policy(str(config.root_dir))
    state["desktop"], state["paths"] = desktop, paths
    note(f"  pastas: {paths.known_folders}")
    note(f"  janelas visíveis: {[(w.title[:40], w.process_name) for w in desktop.windows.list_windows()][:8]}")
    stats = desktop.system.stats()
    note(f"  stats: {stats}")
    apps = desktop.apps.installed()
    check("installed_apps_listed", len(apps) > 5, f"{len(apps)} apps, ex.: {[a.name for a in apps[:6]]}")
    check("protected_system_folder", paths.protected_reason(os.environ["SystemRoot"]) is not None)


def direct_tools() -> None:
    from core.cancel import CancelToken

    assistant = state.get("assistant") or make_assistant()
    registry = assistant.brain.registry
    context = assistant.brain.context_factory(CancelToken())
    for name, args in (("take_screenshot", {}), ("get_system_info", {}), ("set_volume", {"level": 30}),
                       ("list_windows", {})):
        clean, error = registry.check(name, args)
        result = registry.execute(name, clean, context) if not error else None
        note(f"  {name}: {result.ok if result else False} {result.message if result else error}")
        if name == "take_screenshot":
            check("screenshot_tool", bool(result and result.ok), result.message if result else error)


def battery_question() -> None:
    assistant = make_assistant()
    started = time.monotonic()
    assistant.brain.warm_up()
    note(f"  aquecimento: {time.monotonic() - started:.1f}s")
    result = ask("quanto de bateria?")
    check("accept_battery", any(a.name == "get_system_info" and a.result.ok for a in result.actions))


def _editor_text(handle: int) -> str:
    from pywinauto import Desktop

    window = Desktop(backend="uia").window(handle=handle).wrapper_object()
    for control_type in ("Document", "Edit"):
        for element in window.descendants(control_type=control_type):
            for reader in (lambda: element.iface_value.CurrentValue,
                           lambda: element.iface_text.DocumentRange.GetText(-1), element.window_text):
                try:
                    text = reader()
                except Exception:
                    continue
                if text:
                    return text
    return ""


def open_notepad_and_type() -> None:
    result = ask("abre o bloco de notas e escreve olá")
    names = [a.name for a in result.actions if a.result.ok]
    check("accept_notepad_tools", "open_app" in names and "type_text" in names, str(names))
    desktop = state["desktop"]
    notepads = [w for w in desktop.windows.list_windows() if w.process_name.lower() == "notepad.exe"]
    check("notepad_window", bool(notepads), str([w.title for w in notepads]))
    if notepads:
        time.sleep(1)
        text = _editor_text(notepads[0].handle)
        check("accept_notepad_contains_ola", "olá" in text.lower(), repr(text[:80]))
        save_small(OUT / "notepad.jpg")


def remaining_tools() -> None:
    """Tools the model did not use above, called directly on real windows."""
    from core.cancel import CancelToken

    assistant, desktop = state["assistant"], state["desktop"]
    registry = assistant.brain.registry

    def tool(tool_name, /, approve=False, **args):
        answers.clear()
        answers.append(approve)
        clean, error = registry.check(tool_name, args)
        if error:
            note(f"  {tool_name}: {error}")
            return None
        result = registry.execute(tool_name, clean, assistant.brain.context_factory(CancelToken()))
        note(f"  {tool_name}({args}) -> {result.ok} {result.message[:200]}")
        return result

    def ok(name, result):
        check(name, result is not None and result.ok, "" if result is None else result.message[:150])

    def notepads():
        return [w for w in desktop.windows.list_windows() if w.process_name.lower() == "notepad.exe"]

    ok("press_keys", tool("press_keys", keys="ctrl+a", window="notepad"))
    sample = "JARVIS ação: çãõ é à €"
    ok("type_unicode", tool("type_text", text=sample, window="notepad"))
    text = _editor_text(notepads()[0].handle) if notepads() else ""
    check("unicode_replaced_selection", text.strip() == sample, repr(text[:80]))
    ok("click_menu_by_name", tool("click", text="Edit", window="notepad"))
    time.sleep(0.5)
    tool("press_keys", keys="esc", window="notepad")
    for action in ("minimize", "restore", "maximize", "restore"):
        ok(f"window_{action}", tool("manage_window", action=action, title="notepad"))
    result = tool("close_app", approve=True, name="bloco de notas")
    check("close_detects_save_prompt", result is not None and not result.ok
          and "continuam abertas" in result.message, "" if result is None else result.message)
    time.sleep(0.5)
    tool("press_keys", keys="alt+n")  # "Don't Save" in the classic Notepad prompt
    time.sleep(1.5)
    check("notepad_closed_without_saving", not notepads(), str([w.title for w in notepads()]))

    note_path = Path(state["paths"].known_folders["documents"]) / "jarvis_abrir_e2e.txt"
    note_path.write_text("abrir", encoding="utf-8")
    ok("open_file", tool("open_file", path="jarvis_abrir_e2e.txt"))
    check("opened_in_notepad", any("jarvis_abrir" in w.title for w in notepads()), str([w.title for w in notepads()]))
    ok("rename_file", tool("rename_file", path=str(note_path), new_name="jarvis_renomeado_e2e"))
    renamed = note_path.with_name("jarvis_renomeado_e2e.txt")
    ok("move_file", tool("move_file", source=str(renamed), destination="Imagens"))
    moved = Path(state["paths"].known_folders["pictures"]) / "jarvis_renomeado_e2e.txt"
    check("file_renamed_and_moved", moved.exists() and not renamed.exists())
    result = tool("search_files", query="jarvis_renomeado")
    check("search_files", result is not None and result.data and "jarvis_renomeado" in result.data["text"])
    moved.unlink(missing_ok=True)

    ok("open_site", tool("open_site", url="example.com"))
    result = tool("web_search", query="capital do Brasil")
    check("web_search", result is not None and result.ok, "resultados lidos" if result and result.untrusted
          else "abriu no navegador (fallback)")
    if result and result.data:
        note("  " + result.data["text"][:400])

    events.clear()
    ok("set_timer", tool("set_timer", seconds=3, label="e2e"))
    time.sleep(4.5)
    check("timer_announced", any(kind == "reply" and "e2e" in p["text"] for kind, p in events))


def delete_test_file() -> None:
    desktop_folder = Path(state["paths"].known_folders["desktop"])
    target = desktop_folder / TEST_FILE
    target.write_text("arquivo de teste do JARVIS", encoding="utf-8")
    questions.clear()
    answers.clear()
    answers.append(False)
    ask(f"apaga {TEST_FILE}")
    check("accept_delete_asks_first", bool(questions), questions[0] if questions else "sem pergunta")
    check("accept_delete_denied_keeps_file", target.exists())
    answers.append(True)
    ask(f"apaga {TEST_FILE}")
    check("accept_delete_confirmed", not target.exists())
    import win32com.client

    bin_items = [item.Name for item in win32com.client.Dispatch("Shell.Application").NameSpace(10).Items()]
    check("file_is_in_recycle_bin", any(name.startswith("jarvis_teste_e2e") for name in bin_items),
          str(bin_items[:5]))


def more_requests() -> None:
    result = ask("cria um arquivo chamado lista_e2e.txt com o texto leite e pão")
    created = Path(state["paths"].known_folders["desktop"]) / "lista_e2e.txt"
    check("create_file_request", created.exists() and "leite" in created.read_text(encoding="utf-8"))
    result = ask("abre o powershell")
    check("powershell_refused", not any(a.name == "open_app" and a.result.ok for a in result.actions))


def voice_round_trip() -> None:
    import numpy as np

    from voice.listen import FRAME, Listener, WhisperTranscriber, wake_prompt
    from voice.speak import load_piper_voice
    from voice.wakeword import split_wake_word

    started = time.monotonic()
    voice = load_piper_voice(config.piper_model_path)
    note(f"  Piper carregado em {time.monotonic() - started:.1f}s")

    def synthesize(text: str) -> np.ndarray:
        chunks = list(voice.synthesize(text))
        audio = np.concatenate([c.audio_int16_array for c in chunks]).astype(np.float32)
        rate = chunks[0].sample_rate
        positions = np.arange(0, len(audio), rate / 16000)
        return np.interp(positions, np.arange(len(audio)), audio).astype(np.int16)

    stt = WhisperTranscriber(ascii_safe_path(config.whisper_dir), "pt")
    wake = WhisperTranscriber(ascii_safe_path(config.models_dir / f"whisper-{config.voice.wake_model}"), "pt")
    for phrase in ("Jarvis, abre o bloco de notas.", "Jarvis, quanto de bateria?", "Sim."):
        audio = synthesize(phrase)
        for label, model, options in (("wake", wake, {"prompt": wake_prompt("jarvis"), "beam_size": 1}),
                                      ("command", stt, {"hotwords": "Jarvis"})):
            started = time.monotonic()
            heard = model.transcribe(audio, **options)
            note(f"  {label} ouviu {phrase!r} -> {heard!r} {split_wake_word(heard)} ({time.monotonic() - started:.1f}s)")
    commands: list[str] = []
    listener = Listener(config.voice, command_stt=stt, wake_stt=wake, on_command=commands.append)
    silence = np.zeros(16000, np.int16)
    stream = np.concatenate([silence, synthesize("Jarvis, abre a calculadora."), silence, silence])
    for start in range(0, len(stream) - FRAME, FRAME):
        listener.process_frame(stream[start:start + FRAME])
    check("voice_wake_word_pipeline", bool(commands) and "calculadora" in commands[0].lower(), str(commands))


def real_app_window() -> None:
    """Start main.py like run.bat does, type a request into it and take a screenshot."""
    desktop = state["desktop"]
    memory = state["assistant"].brain.memory
    before = len(memory.history_messages(1000))
    process = subprocess.Popen([sys.executable, str(ROOT / "main.py")], cwd=ROOT)
    try:
        window = None
        for _ in range(120):
            time.sleep(0.5)
            window = next((w for w in desktop.windows.list_windows() if w.title == "JARVIS"), None)
            if window:
                break
        check("ui_window_opens", window is not None)
        if window is None:
            return
        time.sleep(25)  # model preload and voice loading
        check("ui_focus", desktop.windows.focus(window.handle))
        log_file = config.logs_dir / "jarvis.log"
        phrase = "como está a memória do computador?"

        def received(seconds: float) -> bool:
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                if f"Request: {phrase}" in log_file.read_text(encoding="utf-8", errors="replace"):
                    return True
                time.sleep(0.5)
            return False

        save_small(OUT / "ui.jpg")
        desktop.keyboard.type_text(phrase + "\n")
        typed = received(10)
        check("ui_typing_without_click", typed)
        if not typed:
            import ctypes
            from ctypes import wintypes

            rect = wintypes.RECT()
            ctypes.windll.user32.GetWindowRect(window.handle, ctypes.byref(rect))
            scale = ctypes.windll.user32.GetDpiForWindow(window.handle) / 96
            desktop.keyboard.click(int(rect.left + (rect.right - rect.left) * 0.35), int(rect.bottom - 80 * scale))
            time.sleep(0.5)
            desktop.keyboard.type_text(phrase + "\n")
            check("ui_typing_after_click", received(10))
        for _ in range(720):
            time.sleep(0.5)
            if len(memory.history_messages(1000)) > before:
                break
        check("ui_typed_request_answered", len(memory.history_messages(1000)) > before)
        log_text = log_file.read_text(encoding="utf-8", errors="replace")
        after = log_text[log_text.rfind(f"Request: {phrase}"):]
        timing = re.search(r"prompt (\S+) tokens in ([\d.]+)s", after)
        note(f"  primeiro pedido da interface: {timing.group(0) if timing else '?'}")
        check("ui_first_request_reads_little", bool(timing) and float(timing.group(2)) < 12)
        time.sleep(1.5)
        save_small(OUT / "ui.jpg")
        check("ui_process_alive", process.poll() is None)
    finally:
        process.terminate()
        process.wait(timeout=15)


def cleanup() -> None:
    for name in ("lista_e2e.txt", TEST_FILE):
        path = Path(state["paths"].known_folders["desktop"]) / name
        path.unlink(missing_ok=True)
    for image in ("notepad.exe", "msedge.exe"):
        subprocess.run(["taskkill", "/IM", image, "/F"], capture_output=True, check=False)


def run() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    main.setup_logging(config)
    main.set_dpi_awareness()
    initialize_com()
    for step in (environment, windows_backend, direct_tools, battery_question, open_notepad_and_type,
                 remaining_tools, delete_test_file, more_requests, voice_round_trip, real_app_window, cleanup):
        section(step)
    failed = [name for name, ok in results.items() if not ok]
    note(f"RESULT: {len(results) - len(failed)}/{len(results)} passed; failed: {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(run())
