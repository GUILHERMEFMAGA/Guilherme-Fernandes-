"""Fakes for Windows, the keyboard, the Recycle Bin and the model, so tests run anywhere."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.assistant import create_assistant  # noqa: E402
from core.config import load_config  # noqa: E402
from core.llm import LLMResponse, ToolCall  # noqa: E402
from core.memory import Memory  # noqa: E402
from core.safety import PathPolicy  # noqa: E402
from hands import build_registry  # noqa: E402
from hands.apps import AppEntry  # noqa: E402
from hands.desktop import Desktop  # noqa: E402
from hands.system import TimerManager  # noqa: E402
from hands.windows import SW_MAXIMIZE, SW_MINIMIZE, SW_RESTORE, Window  # noqa: E402

OWN_PID = 4242


class FakeWindows:
    def __init__(self):
        self.windows: list[Window] = []  # index 0 is the topmost
        self.foreground_handle = None
        self.point_window = None
        self.stubborn: set[int] = set()  # windows that refuse to close
        self.refuse_focus = False
        self._next = 100

    def add(self, title, process, pid=10, class_name="", focus=True, **extra) -> Window:
        self._next += 1
        window = Window(self._next, title, process, pid, class_name, **extra)
        self.windows.insert(0, window)
        if focus:
            self.foreground_handle = window.handle
        return window

    def describe(self, handle):
        return next((w for w in self.windows if w.handle == handle), None)

    def list_windows(self):
        return list(self.windows)

    def foreground(self):
        return self.describe(self.foreground_handle)

    def from_point(self, x, y):
        return self.point_window or self.foreground()

    def exists(self, handle):
        return self.describe(handle) is not None

    def is_own(self, window):
        return window.pid == OWN_PID

    def focus(self, handle):
        if self.refuse_focus or not self.exists(handle):
            return False
        window = self.describe(handle)
        window.minimized = False
        self.windows.remove(window)
        self.windows.insert(0, window)
        self.foreground_handle = handle
        return True

    def show(self, handle, command):
        window = self.describe(handle)
        window.minimized = command == SW_MINIMIZE
        window.maximized = command == SW_MAXIMIZE
        if command == SW_RESTORE:
            window.minimized = window.maximized = False

    def close(self, handle):
        if handle not in self.stubborn:
            self.windows = [w for w in self.windows if w.handle != handle]
        return True


class FakeKeyboard:
    def __init__(self):
        self.typed: list[str] = []
        self.hotkeys: list[list[str]] = []
        self.clicks: list[tuple] = []
        self.elements: dict[str, tuple] = {}
        self.labels: dict[tuple, str] = {}
        self.on_type = None

    @property
    def text(self):
        return "".join(self.typed)

    def type_text(self, text):
        self.typed.append(text)
        if self.on_type:
            self.on_type()

    def hotkey(self, keys):
        self.hotkeys.append(list(keys))

    def click(self, x, y, button="left", clicks=1):
        self.clicks.append((x, y, button, clicks))

    def find_element(self, handle, name):
        return self.elements.get(name.lower())

    def label_at(self, x, y):
        return self.labels.get((x, y), "")


class FakeApps:
    """Installed programs; launching one creates its window."""

    CATALOG = {
        "notepad.exe": ("Sem título - Bloco de Notas", "Notepad.exe"),
        "calc.exe": ("Calculadora", "CalculatorApp.exe"),
        "chrome.exe": ("Nova guia - Google Chrome", "chrome.exe"),
        "shell:AppsFolder\\Spotify": ("Spotify Free", "Spotify.exe"),
    }

    def __init__(self, windows: FakeWindows):
        self.windows = windows
        self.launched: list[str] = []
        self.entries = [
            AppEntry("Spotify", "shell:AppsFolder\\Spotify"),
            AppEntry("Windows PowerShell", "shell:AppsFolder\\{1AC14E77}\\WindowsPowerShell\\v1.0\\powershell.exe"),
            AppEntry("Terminal", "shell:AppsFolder\\Microsoft.WindowsTerminal_8wekyb3d8bbwe!App"),
            AppEntry("Desinstalar Jogo", "shell:AppsFolder\\jogo\\unins000.exe"),
        ]
        self.appears = True
        self.running: set[str] = set()

    def installed(self, refresh=False):
        return self.entries

    def launch(self, entry):
        self.launched.append(entry.target)
        if self.appears and entry.target in self.CATALOG:
            title, process = self.CATALOG[entry.target]
            self.windows.add(title, process)

    def is_running(self, processes, name):
        return name in self.running


class FakeSystem:
    def __init__(self):
        self.level, self.muted = 40, False
        self.locked = False
        self.battery = (80, True, -2)

    def stats(self):
        return {"battery": self.battery, "cpu": 12.3, "ram_used": 5 * 1024**3, "ram_total": 8 * 1024**3,
                "disk_name": "C:", "disk_free": 100 * 1024**3, "disk_total": 500 * 1024**3}

    def get_volume(self):
        return self.level, self.muted

    def set_volume(self, level):
        self.level = level

    def set_mute(self, muted):
        self.muted = muted

    def screenshot(self, path):
        Path(path).write_bytes(b"PNG")

    def lock(self):
        self.locked = True
        return True


class FakeShell:
    def __init__(self, trash: Path, windows: FakeWindows):
        self.trash = trash
        self.windows = windows
        self.started: list[str] = []
        self.urls: list[str] = []
        self.recycled: list[str] = []
        self.problem = None

    def start(self, target):
        self.started.append(target)

    def open_url(self, url):
        self.urls.append(url)
        self.windows.add("Página - Google Chrome", "chrome.exe")

    def recycle(self, path):
        self.trash.mkdir(exist_ok=True)
        destination = self.trash / f"{len(self.recycled)}_{os.path.basename(path)}"
        shutil.move(path, destination)
        self.recycled.append(path)

    def recycle_problem(self, path):
        return self.problem


class FakeWeb:
    def __init__(self):
        self.page = ""
        self.requests: list[str] = []
        self.error = None

    def fetch(self, url):
        self.requests.append(url)
        if self.error:
            raise self.error
        return self.page


class ScriptedLLM:
    """Returns queued responses; each item may be a response, an exception or a function."""

    model = "fake"

    def __init__(self, *script):
        self.script = list(script)
        self.calls: list[list[dict]] = []

    def push(self, *items):
        self.script.extend(items)

    def chat(self, messages, tools=None, cancel=None, num_predict=None):
        self.calls.append([dict(m) for m in messages])
        if cancel:
            cancel.raise_if_cancelled()
        if not self.script:
            raise AssertionError("The model was called more times than scripted")
        item = self.script.pop(0)
        if callable(item):
            item = item(messages, cancel)
        if isinstance(item, Exception):
            raise item
        return item


def call(tool, /, **arguments) -> LLMResponse:
    return LLMResponse(tool_calls=[ToolCall(tool, arguments)])


def calls(*pairs) -> LLMResponse:
    return LLMResponse(tool_calls=[ToolCall(name, args) for name, args in pairs])


def say(text) -> LLMResponse:
    return LLMResponse(content=text)


class Env:
    """An assistant wired to fakes inside a temporary home folder."""

    def __init__(self, tmp_path: Path, *script):
        self.home = tmp_path / "Users" / "ana"
        folders = {key: self.home / name for key, name in (
            ("desktop", "Desktop"), ("documents", "Documents"), ("downloads", "Downloads"),
            ("pictures", "Pictures"), ("music", "Music"), ("videos", "Videos"))}
        for folder in folders.values():
            folder.mkdir(parents=True)
        self.system_dir = tmp_path / "Windows"
        self.system_dir.mkdir()
        self.desktop_dir = folders["desktop"]
        self.documents = folders["documents"]
        self.trash = tmp_path / "trash"
        self.paths = PathPolicy(str(self.home), {k: str(v) for k, v in folders.items()},
                                [str(self.system_dir), str(tmp_path / "app")], os.path, lambda path: True)
        self.config = load_config(tmp_path / "missing.yaml", environ={})
        self.config.root_dir = tmp_path / "app"

        self.windows = FakeWindows()
        self.keyboard = FakeKeyboard()
        self.apps = FakeApps(self.windows)
        self.system = FakeSystem()
        self.shell = FakeShell(self.trash, self.windows)
        self.web = FakeWeb()
        self.llm = ScriptedLLM(*script)
        self.memory = Memory()
        self.events: list[tuple[str, dict]] = []
        self.answers: list[bool] = []  # scripted confirmation answers
        self.questions: list[str] = []
        self.timers = TimerManager()
        self.registry = build_registry()
        self.assistant = create_assistant(
            self.config, llm=self.llm, memory=self.memory,
            desktop=Desktop(self.windows, self.keyboard, self.apps, self.system, self.shell, self.web),
            paths=self.paths, timers=self.timers, registry=self.registry,
            on_event=lambda kind, payload: self.events.append((kind, payload)))
        self.assistant.confirmer.handler = self._confirm

    def _confirm(self, request):
        self.questions.append(request.question)
        request.resolve(self.answers.pop(0) if self.answers else False)

    def ask(self, text):
        return self.assistant.handle_text(text)

    def tool_messages(self):
        """Tool results the model saw on its last call."""
        return [m["content"] for m in self.llm.calls[-1] if m["role"] == "tool"]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr("hands.apps.LAUNCH_TIMEOUT", 0.6)
    monkeypatch.setattr("hands.files.OPEN_TIMEOUT", 0.3)
    environment = Env(tmp_path)
    yield environment
    environment.timers.cancel_all()
    environment.memory.close()
