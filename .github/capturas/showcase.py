"""Temporary: run the real app on a Windows runner, try the three examples and take screenshots.

The runner has no sound card, so a silent microphone and speaker are simulated.
"""
from __future__ import annotations

import sys

sys.coinit_flags = 0

import ctypes  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import traceback  # noqa: E402
from ctypes import wintypes  # noqa: E402
from pathlib import Path  # noqa: E402

ROOT = Path(__file__).resolve().parents[2] / "jarvis"
sys.path.insert(0, str(ROOT))
OUT = Path(sys.argv[1]).resolve()
OUT.mkdir(parents=True, exist_ok=True)

import sounddevice  # noqa: E402


class SilentInput:
    def __init__(self, **options):
        pass

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        pass


class SilentOutput:
    def __init__(self, samplerate, **options):
        self.rate = samplerate

    def start(self):
        pass

    def write(self, block):
        time.sleep(len(block) / self.rate)

    def stop(self):
        pass

    def abort(self):
        pass

    def close(self):
        pass


sounddevice.InputStream = SilentInput
sounddevice.OutputStream = SilentOutput

import main  # noqa: E402
from hands.files import windows_known_folders  # noqa: E402
from hands.windows import Win32WindowManager  # noqa: E402
from ui import app as ui_app  # noqa: E402

report: list[str] = []
user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowW.restype = wintypes.HWND
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, wintypes.UINT]
dwmapi = ctypes.WinDLL("dwmapi")
dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]


def note(line: str) -> None:
    report.append(line)
    print(line, flush=True)
    (OUT / "report.txt").write_text("\n".join(report), encoding="utf-8")


def window_box(hwnd) -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect)) != 0:
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return rect.left, rect.top, rect.right, rect.bottom


def save_png(image, path: Path, limit: int = 36_000) -> None:
    from PIL import Image

    image = image.convert("RGB")
    for colors, scale in ((192, 1.0), (128, 1.0), (96, 1.0), (64, 1.0), (96, 0.85), (64, 0.75), (48, 0.6)):
        small = image if scale == 1 else image.resize((int(image.width * scale), int(image.height * scale)),
                                                      Image.LANCZOS)
        small.quantize(colors=colors, dither=Image.Dither.NONE).save(path, optimize=True)
        if path.stat().st_size <= limit:
            break
    note(f"  {path.name}: {image.width}x{image.height}, {path.stat().st_size} bytes, colors={colors} "
         f"scale={scale}")


def drive(app, seen: list) -> None:
    manager = Win32WindowManager()

    def count(kind):
        return sum(1 for k, _ in seen if k == kind)

    def noticed(text):
        return any(k == "notice" and text in p.get("text", "") for k, p in seen)

    def speaking():
        values = [p["value"] for k, p in seen if k == "speaking"]
        return bool(values) and values[-1]

    def wait(condition, seconds, label):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if condition():
                return True
            time.sleep(0.3)
        note(f"timeout: {label}")
        return False

    def ask(text):
        before = count("reply")
        started = time.monotonic()
        app.assistant.submit(text)
        wait(lambda: count("reply") > before, 300, text)
        reply = [p["text"] for k, p in seen if k == "reply"][-1]
        note(f"{text!r} ({time.monotonic() - started:.1f}s) -> {reply!r}")
        wait(lambda: not speaking(), 30, "fala")

    def shot(name):
        from PIL import ImageGrab

        hwnd = user32.FindWindowW(None, "JARVIS")
        note(f"  focus={manager.focus(hwnd)}")
        time.sleep(1.2)
        save_png(ImageGrab.grab(bbox=window_box(hwnd), all_screens=True), OUT / f"{name}.png")

    try:
        wait(lambda: noticed("Modelo pronto"), 500, "modelo")
        wait(lambda: noticed("Voz pronta"), 120, "voz")
        time.sleep(1)
        ask("abre o bloco de notas e escreve olá")
        ask("quanto de bateria?")
        desktop = Path(windows_known_folders()["desktop"])
        (desktop / "teste.txt").write_text("arquivo de teste", encoding="utf-8")
        before = count("confirm")
        app.assistant.submit("apaga teste.txt")
        wait(lambda: count("confirm") > before, 300, "confirmação")
        time.sleep(3)
        shot("confirmacao")
        replies = count("reply")
        app.post("__do", {"fn": lambda: app._answer(True)})
        wait(lambda: count("reply") > replies, 300, "resposta final")
        note(f"depois de confirmar -> {[p['text'] for k, p in seen if k == 'reply'][-1]!r}; "
             f"arquivo existe: {(desktop / 'teste.txt').exists()}")
        wait(lambda: not speaking(), 30, "fala")
        time.sleep(1)
        shot("final")

        # desktop view: Notepad on the left, JARVIS on the right
        from PIL import Image, ImageGrab

        width, height = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        note(f"tela {width}x{height}")
        notepad = next((w for w in manager.list_windows() if w.process_name.lower() == "notepad.exe"), None)
        jarvis = user32.FindWindowW(None, "JARVIS")
        if notepad and width >= 1600:
            manager.focus(notepad.handle)
            user32.SetWindowPos(notepad.handle, None, 80, 140, 840, 640, 0x0044)
            left, top, right, bottom = window_box(jarvis)
            user32.SetWindowPos(jarvis, None, width - (right - left) - 100, 100, 0, 0, 0x0045)
        manager.focus(jarvis)
        time.sleep(2)
        image = ImageGrab.grab(all_screens=True).convert("RGB")
        image = image.resize((960, round(image.height * 960 / image.width)), Image.LANCZOS)
        for quality in (75, 65, 55, 45, 35):
            image.save(OUT / "desktop.jpg", quality=quality, optimize=True)
            if (OUT / "desktop.jpg").stat().st_size <= 40_000:
                break
        note(f"  desktop.jpg: {(OUT / 'desktop.jpg').stat().st_size} bytes q={quality}")
    except Exception:
        note(traceback.format_exc()[-1500:])
    finally:
        app.post("__do", {"fn": app.close})


original_run = ui_app.JarvisApp.run


def run_and_drive(self):
    seen: list = []
    original_handle = self.handle_event

    def handle(kind, payload):
        if kind == "__do":
            payload["fn"]()
            return
        seen.append((kind, payload))
        original_handle(kind, payload)

    self.handle_event = handle
    threading.Thread(target=drive, args=(self, seen), daemon=True).start()
    original_run(self)


ui_app.JarvisApp.run = run_and_drive

if __name__ == "__main__":
    code = main.main([])
    note(f"exit {code}")
