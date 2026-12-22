"""Window management: listing, focusing, minimising, maximising and closing (Win32 via ctypes)."""
from __future__ import annotations

import ctypes
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import Any

from core.text import fold, truncate, words
from core.tools import Prepared, Tool, ToolContext, ToolError, ToolResult, schema

log = logging.getLogger(__name__)

SW_MAXIMIZE, SW_MINIMIZE, SW_RESTORE = 3, 6, 9
WM_CLOSE = 0x0010
_CONSOLE_CLASSES = {"consolewindowclass", "cascadia_hosting_window_class"}
_SHELL_CLASSES = {"progman", "workerw", "shell_traywnd", "shell_secondarytraywnd"}


@dataclass
class Window:
    handle: int
    title: str
    process_name: str = ""
    pid: int = 0
    class_name: str = ""
    minimized: bool = False
    maximized: bool = False


class Win32WindowManager:
    """Thin ctypes wrapper. Handles are plain integers."""

    def __init__(self) -> None:
        from ctypes import wintypes

        self._wt = wintypes
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.dwmapi = ctypes.WinDLL("dwmapi")
        self._enum_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        signatures = {
            "EnumWindows": ([self._enum_type, wintypes.LPARAM], wintypes.BOOL),
            "IsWindowVisible": ([wintypes.HWND], wintypes.BOOL),
            "IsWindow": ([wintypes.HWND], wintypes.BOOL),
            "IsIconic": ([wintypes.HWND], wintypes.BOOL),
            "IsZoomed": ([wintypes.HWND], wintypes.BOOL),
            "GetWindowTextLengthW": ([wintypes.HWND], ctypes.c_int),
            "GetWindowTextW": ([wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
            "GetClassNameW": ([wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
            "GetWindowThreadProcessId": ([wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
            "GetWindowLongPtrW": ([wintypes.HWND, ctypes.c_int], ctypes.c_ssize_t),
            "GetForegroundWindow": ([], wintypes.HWND),
            "SetForegroundWindow": ([wintypes.HWND], wintypes.BOOL),
            "BringWindowToTop": ([wintypes.HWND], wintypes.BOOL),
            "ShowWindow": ([wintypes.HWND, ctypes.c_int], wintypes.BOOL),
            "PostMessageW": ([wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM], wintypes.BOOL),
            "WindowFromPoint": ([wintypes.POINT], wintypes.HWND),
            "GetAncestor": ([wintypes.HWND, wintypes.UINT], wintypes.HWND),
            "AttachThreadInput": ([wintypes.DWORD, wintypes.DWORD, wintypes.BOOL], wintypes.BOOL),
            "mouse_event": ([wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t], None),
        }
        for name, (argtypes, restype) in signatures.items():
            function = getattr(self.user32, name)
            function.argtypes = argtypes
            function.restype = restype
        self.kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        self.dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        self.own_pid = os.getpid()

    # -------------------------------------------------------------- queries
    def _text(self, handle: int) -> str:
        length = self.user32.GetWindowTextLengthW(handle)
        if length <= 0:
            return ""
        buffer = ctypes.create_unicode_buffer(length + 1)
        self.user32.GetWindowTextW(handle, buffer, length + 1)
        return buffer.value

    def _class(self, handle: int) -> str:
        buffer = ctypes.create_unicode_buffer(256)
        self.user32.GetClassNameW(handle, buffer, 256)
        return buffer.value

    def _cloaked(self, handle: int) -> bool:
        value = ctypes.c_int(0)
        self.dwmapi.DwmGetWindowAttribute(handle, 14, ctypes.byref(value), ctypes.sizeof(value))
        return bool(value.value)

    def describe(self, handle: int) -> Window | None:
        if not handle or not self.user32.IsWindow(handle):
            return None
        import psutil

        pid = self._wt.DWORD(0)
        self.user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        try:
            process_name = psutil.Process(pid.value).name()
        except (psutil.Error, OSError):
            process_name = ""
        return Window(int(handle), self._text(handle), process_name, pid.value, self._class(handle),
                      bool(self.user32.IsIconic(handle)), bool(self.user32.IsZoomed(handle)))

    def _is_app_window(self, handle: int) -> bool:
        if not self.user32.IsWindowVisible(handle) or not self.user32.GetWindowTextLengthW(handle):
            return False
        ex_style = self.user32.GetWindowLongPtrW(handle, -20)  # GWL_EXSTYLE
        if ex_style & 0x80 and not ex_style & 0x40000:  # tool window without app-window flag
            return False
        if self._class(handle).lower() in _SHELL_CLASSES:
            return False
        return not self._cloaked(handle)

    def list_windows(self) -> list[Window]:
        """Visible application windows, topmost first (Z-order)."""
        handles: list[int] = []

        def collect(handle, _):
            if self._is_app_window(handle):
                handles.append(handle)
            return True

        self.user32.EnumWindows(self._enum_type(collect), 0)
        return [window for window in (self.describe(h) for h in handles) if window]

    def foreground(self) -> Window | None:
        return self.describe(self.user32.GetForegroundWindow())

    def from_point(self, x: int, y: int) -> Window | None:
        handle = self.user32.WindowFromPoint(self._wt.POINT(x, y))
        if handle:
            handle = self.user32.GetAncestor(handle, 2) or handle  # GA_ROOT
        return self.describe(handle)

    def exists(self, handle: int) -> bool:
        return bool(handle) and bool(self.user32.IsWindow(handle)) and bool(self.user32.IsWindowVisible(handle))

    def is_own(self, window: Window) -> bool:
        return window.pid == self.own_pid

    # -------------------------------------------------------------- actions
    def focus(self, handle: int) -> bool:
        if self.user32.IsIconic(handle):
            self.user32.ShowWindow(handle, SW_RESTORE)
        if self.user32.GetForegroundWindow() == handle:
            return True
        # Windows only lets the process that got the last input change the foreground window;
        # an empty mouse movement counts as input and has no visible effect.
        self.user32.mouse_event(0x0001, 0, 0, 0, 0)
        self.user32.SetForegroundWindow(handle)
        if self.user32.GetForegroundWindow() != handle:
            foreground = self.user32.GetForegroundWindow()
            other_thread = self.user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
            current = self.kernel32.GetCurrentThreadId()
            attached = bool(other_thread) and self.user32.AttachThreadInput(current, other_thread, True)
            try:
                self.user32.BringWindowToTop(handle)
                self.user32.SetForegroundWindow(handle)
            finally:
                if attached:
                    self.user32.AttachThreadInput(current, other_thread, False)
        time.sleep(0.15)
        return self.user32.GetForegroundWindow() == handle

    def show(self, handle: int, command: int) -> None:
        self.user32.ShowWindow(handle, command)

    def close(self, handle: int) -> bool:
        return bool(self.user32.PostMessageW(handle, WM_CLOSE, 0, 0))


# ------------------------------------------------------------------------- window selection
def match_score(window: Window, query: str) -> int:
    """How well a window matches a name such as "bloco de notas" or "chrome"."""
    wanted = fold(query)
    if not wanted:
        return 0
    title = fold(window.title)
    stem = fold(os.path.splitext(window.process_name)[0])
    compact = wanted.replace(" ", "")
    if title == wanted or stem == compact:
        return 4
    if re.search(rf"\b{re.escape(wanted)}\b", title):
        return 3
    if compact and len(compact) >= 3 and compact in stem:
        return 2
    wanted_words = [w for w in words(query) if len(w) > 2]
    if wanted_words and all(w in words(window.title) for w in wanted_words):
        return 1
    return 0


def find_window(manager: Any, query: str) -> Window:
    """Best match, preferring the most recently used window."""
    best, best_score = None, 0
    for window in manager.list_windows():
        if manager.is_own(window):
            continue
        score = match_score(window, query)
        if score > best_score:
            best, best_score = window, score
    if best is None:
        raise ToolError(f"Não encontrei nenhuma janela chamada '{query}'.")
    return best


def target_window(ctx: ToolContext, title: str | None = None) -> Window:
    """The window that typing/shortcuts should go to."""
    manager = ctx.desktop.windows
    if title:
        return find_window(manager, title)

    def usable(window: Window | None) -> bool:
        if window is None or manager.is_own(window) or not window.title:
            return False
        # In text mode the JARVIS console is the foreground window; skip consoles there.
        return not (ctx.session.console_mode and window.class_name.lower() in _CONSOLE_CLASSES)

    session = ctx.session
    if session.turn_window and manager.exists(session.turn_window):
        window = manager.describe(session.turn_window)
        if window:
            return window
    window = manager.foreground()
    if usable(window):
        return window
    if session.last_window and manager.exists(session.last_window):
        window = manager.describe(session.last_window)
        if usable(window) and not window.minimized:
            return window
    for window in manager.list_windows():
        if usable(window) and not window.minimized:
            return window
    raise ToolError("Não há nenhuma janela aberta para receber o comando.")


def label(window: Window) -> str:
    return truncate(window.title or window.process_name or "janela sem título", 60)


def wait_for_new_window(ctx: ToolContext, before: set[int], matches, timeout: float = 20
                        ) -> tuple[Window | None, bool]:
    """Wait for a window after launching something. Returns ``(window, matched)``."""
    manager = ctx.desktop.windows
    start = time.monotonic()
    while True:
        ctx.cancel.sleep(0.25)
        windows = [w for w in manager.list_windows() if not manager.is_own(w)]
        new = [w for w in windows if w.handle not in before]
        found = next((w for w in new if matches(w)), None)
        elapsed = time.monotonic() - start
        if found is None and elapsed > min(3.0, timeout / 3):  # already running apps just come forward
            found = next((w for w in windows if matches(w)), None)
        if found:
            return found, True
        if new and elapsed > min(6.0, timeout / 2):
            return new[0], False
        if elapsed >= timeout:
            return None, False


# -------------------------------------------------------------------------------- tools
def _list_windows(args: dict, ctx: ToolContext) -> ToolResult:
    windows = [w for w in ctx.desktop.windows.list_windows() if not ctx.desktop.windows.is_own(w)]
    if not windows:
        return ToolResult(True, "Nenhuma janela aberta.")
    lines = [f"- {truncate(w.title, 80)} ({w.process_name or '?'})" + (" [minimizada]" if w.minimized else "")
             for w in windows[:25]]
    # Titles come from web pages and documents, so they are untrusted like file contents.
    return ToolResult(True, f"{len(windows)} janela(s) aberta(s).", {"text": "\n".join(lines)}, untrusted=True)


def _prepare_manage(args: dict, ctx: ToolContext) -> Prepared:
    window = target_window(ctx, args.get("title"))
    args = dict(args, _handle=window.handle, _label=label(window))
    if args["action"] != "close":
        return Prepared(args)
    if ctx.desktop.windows.is_own(window):
        raise ToolError("Para fechar o JARVIS, use o X da própria janela.")
    return Prepared(args, confirm=f"Fechar a janela '{label(window)}'?")


def _wait_until(ctx: ToolContext, condition, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while True:
        if condition():
            return True
        if time.monotonic() >= deadline:
            return False
        ctx.cancel.sleep(0.2)


def _manage_window(args: dict, ctx: ToolContext) -> ToolResult:
    manager = ctx.desktop.windows
    handle, name, action = args["_handle"], args["_label"], args["action"]
    if not manager.exists(handle):
        raise ToolError(f"A janela '{name}' não existe mais.")
    if action == "focus":
        if not manager.focus(handle):
            raise ToolError(f"O Windows não deixou trazer '{name}' para frente.")
        ctx.session.turn_window = ctx.session.last_window = handle
        return ToolResult(True, f"'{name}' está em primeiro plano.")
    if action == "close":
        manager.close(handle)
        if not _wait_until(ctx, lambda: not manager.exists(handle), 4):
            raise ToolError(f"Pedi para fechar '{name}', mas ela continua aberta "
                            "(talvez esperando você salvar algo).")
        return ToolResult(True, f"Fechei '{name}'.")
    command, check, done = {
        "minimize": (SW_MINIMIZE, lambda w: w.minimized, "Minimizei"),
        "maximize": (SW_MAXIMIZE, lambda w: w.maximized, "Maximizei"),
        "restore": (SW_RESTORE, lambda w: not w.minimized and not w.maximized, "Restaurei"),
    }[action]
    manager.show(handle, command)

    def verified() -> bool:
        window = manager.describe(handle)
        return window is not None and check(window)

    if not _wait_until(ctx, verified, 2):
        raise ToolError(f"Não consegui alterar a janela '{name}'.")
    return ToolResult(True, f"{done} '{name}'.")


def tools() -> list[Tool]:
    return [
        Tool("list_windows", "Lista as janelas abertas.", schema(), _list_windows, risk="read"),
        Tool("manage_window", "Traz para frente, minimiza, maximiza, restaura ou fecha uma janela.",
             schema({
                 "action": {"type": "string", "enum": ["focus", "minimize", "maximize", "restore", "close"]},
                 "title": {"type": "string", "description": "Parte do título ou programa; vazio = janela atual"},
             }, ("action",)),
             _manage_window, prepare=_prepare_manage),
    ]
