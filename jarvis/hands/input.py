"""Typing (Unicode, via SendInput), keyboard shortcuts and mouse clicks."""
from __future__ import annotations

import ctypes
import logging

from core.safety import (CONFIRM_INPUT_PROCESSES, blocked_combo_reason, combo_confirmation,
                         input_block_reason, is_send_window, is_sensitive_label, parse_key_combo)
from core.text import fold, truncate
from core.tools import Prepared, RetryableError, Tool, ToolContext, ToolError, ToolResult, schema
from hands.windows import Window, label, target_window

log = logging.getLogger(__name__)

_CHUNK = 16
_MEDIA_KEYS = {"playpause", "nexttrack", "prevtrack"}
_CLICKABLE = {"Button", "MenuItem", "Hyperlink", "ListItem", "TabItem", "CheckBox", "RadioButton",
              "TreeItem", "SplitButton", "ComboBox", "Edit"}


class Win32Keyboard:
    """Real keyboard and mouse. Imports are lazy so this module loads on any OS."""

    KEYEVENTF_KEYUP = 0x0002
    KEYEVENTF_UNICODE = 0x0004

    def __init__(self) -> None:
        from ctypes import wintypes

        ulong_ptr = ctypes.c_size_t

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ulong_ptr)]

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ulong_ptr)]

        class _UNION(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]

        class INPUT(ctypes.Structure):
            _anonymous_ = ("u",)
            _fields_ = [("type", wintypes.DWORD), ("u", _UNION)]

        self._input, self._keybd = INPUT, KEYBDINPUT
        self._send = ctypes.WinDLL("user32", use_last_error=True).SendInput
        self._send.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        self._send.restype = wintypes.UINT

    def _event(self, vk: int, scan: int, flags: int):
        event = self._input(type=1)  # INPUT_KEYBOARD
        event.ki = self._keybd(vk, scan, flags, 0, 0)
        return event

    def type_text(self, text: str) -> None:
        events = []
        for char in text:
            if char in "\n\t":
                vk = 0x0D if char == "\n" else 0x09
                events += [self._event(vk, 0, 0), self._event(vk, 0, self.KEYEVENTF_KEYUP)]
                continue
            data = char.encode("utf-16-le")
            for index in range(0, len(data), 2):
                unit = int.from_bytes(data[index:index + 2], "little")
                events += [self._event(0, unit, self.KEYEVENTF_UNICODE),
                           self._event(0, unit, self.KEYEVENTF_UNICODE | self.KEYEVENTF_KEYUP)]
        if not events:
            return
        array = (self._input * len(events))(*events)
        sent = self._send(len(events), array, ctypes.sizeof(self._input))
        if sent != len(events):
            raise ToolError("O Windows bloqueou a digitação (a janela pode ser de um programa "
                            "executado como administrador).")

    def hotkey(self, keys: list[str]) -> None:
        import pyautogui

        pyautogui.hotkey(*keys, interval=0.03)

    def click(self, x: int, y: int, button: str = "left", clicks: int = 1) -> None:
        import pyautogui

        pyautogui.click(x=x, y=y, button=button, clicks=clicks, interval=0.1)

    # ------------------------------------------------------------ UI Automation
    def find_element(self, handle: int, name: str) -> tuple[int, int, str] | None:
        """Centre and label of the visible element of a window whose name best matches ``name``."""
        from pywinauto import Desktop

        wanted = fold(name)
        window = Desktop(backend="uia").window(handle=handle).wrapper_object()
        best, best_score = None, 0
        for element in window.descendants():
            try:
                info = element.element_info
                text = fold(info.name or "")
                if not text or wanted not in text:
                    continue
                rectangle = element.rectangle()
                if rectangle.width() <= 0 or rectangle.height() <= 0 or not element.is_visible():
                    continue
                score = 4 if text == wanted else 2 if text.startswith(wanted) else 1
                if info.control_type in _CLICKABLE:
                    score += 1
                if score > best_score:
                    point = rectangle.mid_point()
                    best, best_score = (point.x, point.y, info.name), score
            except Exception:  # elements may vanish while we look at them
                continue
        return best

    def label_at(self, x: int, y: int) -> str:
        try:
            from pywinauto import Desktop

            return Desktop(backend="uia").from_point(x, y).element_info.name or ""
        except Exception:
            log.debug("Could not read the element at %s,%s", x, y, exc_info=True)
            return ""


# ------------------------------------------------------------------------------ helpers
def _check_target(ctx: ToolContext, window: Window) -> None:
    reason = input_block_reason(window, ctx.desktop.windows.is_own(window))
    if reason:
        raise ToolError(reason)


def _focus(ctx: ToolContext, handle: int) -> Window:
    """Bring the target to the front and re-check what is really there."""
    manager = ctx.desktop.windows
    if not manager.exists(handle):
        raise ToolError("A janela de destino foi fechada.")
    if not manager.focus(handle):
        raise RetryableError("Não consegui trazer a janela de destino para frente.")
    window = manager.foreground()
    if window is None or window.handle != handle:
        raise RetryableError("A janela ativa mudou antes de eu digitar.")
    _check_target(ctx, window)
    return window


def _is_editor(window: Window) -> bool:
    return (window.process_name or "").lower() in CONFIRM_INPUT_PROCESSES


# -------------------------------------------------------------------------------- tools
def _prepare_type(args: dict, ctx: ToolContext) -> Prepared:
    text = args["text"].replace("\r\n", "\n").replace("\r", "\n")
    window = target_window(ctx, args.get("window"))
    _check_target(ctx, window)
    args = dict(args, text=text, _handle=window.handle)
    question = None
    if _is_editor(window):
        question = f"Digitar em '{label(window)}' (tem terminal embutido ou configurações)?"
    elif "\n" in text and is_send_window(window):
        question = f"O texto tem Enter e pode enviar uma mensagem em '{label(window)}'. Confirma?"
    return Prepared(args, confirm=question)


def _type_text(args: dict, ctx: ToolContext) -> ToolResult:
    text, handle = args["text"], args["_handle"]
    window = _focus(ctx, handle)
    typed = 0
    for start in range(0, len(text), _CHUNK):
        ctx.cancel.raise_if_cancelled()
        current = ctx.desktop.windows.foreground()
        if current is None or current.handle != handle:
            raise ToolError(f"A janela mudou durante a digitação; parei depois de {typed} caracteres.")
        piece = text[start:start + _CHUNK]
        ctx.desktop.keyboard.type_text(piece)
        typed += len(piece)
        ctx.cancel.sleep(0.02)
    return ToolResult(True, f"Digitei \"{truncate(text, 60)}\" na janela '{label(window)}'.")


def _prepare_keys(args: dict, ctx: ToolContext) -> Prepared:
    keys = parse_key_combo(args["keys"])
    global_combo = "win" in keys or set(keys) <= _MEDIA_KEYS
    window = None
    if not global_combo:
        window = target_window(ctx, args.get("window"))
    reason = blocked_combo_reason(keys, window)
    if reason:
        raise ToolError(reason)
    args = dict(args, _keys=keys, _handle=None)
    question = None
    if window is not None:
        _check_target(ctx, window)
        args["_handle"] = window.handle
        question = combo_confirmation(keys, window)
        if question is None and _is_editor(window):
            question = f"Enviar {'+'.join(keys)} para '{label(window)}' (tem terminal embutido)?"
    return Prepared(args, confirm=question)


def _press_keys(args: dict, ctx: ToolContext) -> ToolResult:
    keys, handle = args["_keys"], args["_handle"]
    window = _focus(ctx, handle) if handle else None
    times = args.get("times", 1)
    for _ in range(times):
        ctx.cancel.raise_if_cancelled()
        ctx.desktop.keyboard.hotkey(keys)
        ctx.cancel.sleep(0.08)
    where = f" em '{label(window)}'" if window else ""
    repeat = f" {times} vezes" if times > 1 else ""
    return ToolResult(True, f"Pressionei {'+'.join(keys)}{repeat}{where}.")


def _prepare_click(args: dict, ctx: ToolContext) -> Prepared:
    manager, keyboard = ctx.desktop.windows, ctx.desktop.keyboard
    wanted = args.get("text")
    if wanted:
        window = target_window(ctx, args.get("window"))
        _check_target(ctx, window)
        manager.focus(window.handle)  # positions are only reliable for a visible window
        found = keyboard.find_element(window.handle, wanted)
        if not found:
            raise ToolError(f"Não achei '{wanted}' na janela '{label(window)}'.")
        x, y, name = found
    elif args.get("x") is not None and args.get("y") is not None:
        x, y = args["x"], args["y"]
        window = manager.from_point(x, y)
        _check_target(ctx, window)
        name = keyboard.label_at(x, y)
    else:
        raise ToolError("Diga em que clicar: o texto do botão ou as coordenadas x e y.")
    risky = (is_sensitive_label(name) or is_sensitive_label(wanted or "") or is_send_window(window)
             or _is_editor(window) or (not wanted and not name))
    target = f"'{truncate(name, 40)}'" if name else f"na posição {x},{y}"
    question = f"Clicar {'em ' if name else ''}{target} em '{label(window)}'?" if risky else None
    return Prepared(dict(args, _x=x, _y=y, _handle=window.handle, _name=name), confirm=question)


def _click(args: dict, ctx: ToolContext) -> ToolResult:
    x, y, handle = args["_x"], args["_y"], args["_handle"]
    _focus(ctx, handle)
    at_point = ctx.desktop.windows.from_point(x, y)
    if at_point is None or at_point.handle != handle:
        raise ToolError("Outra janela está na frente do lugar onde eu ia clicar; não cliquei.")
    button = args.get("button", "left")
    ctx.desktop.keyboard.click(x, y, button, 2 if args.get("double") else 1)
    name = args.get("_name")
    what = f"em '{truncate(name, 40)}'" if name else f"na posição {x},{y}"
    return ToolResult(True, f"Cliquei {what} ({label(at_point)}).")


def tools() -> list[Tool]:
    window = {"type": "string", "description": "Parte do título da janela; vazio = janela atual"}
    return [
        Tool("type_text", "Digita um texto na janela atual (ou na janela indicada).",
             schema({"text": {"type": "string", "maxLength": 5000}, "window": window}, ("text",)),
             _type_text, prepare=_prepare_type, once=True),
        Tool("press_keys", "Pressiona um atalho ou tecla, por exemplo 'ctrl+s', 'enter', 'win+d'.",
             schema({"keys": {"type": "string", "maxLength": 40},
                     "times": {"type": "integer", "minimum": 1, "maximum": 20, "default": 1},
                     "window": window}, ("keys",)),
             _press_keys, prepare=_prepare_keys, once=True),
        Tool("click", "Clica em um botão/item pelo texto visível, ou nas coordenadas x,y da tela.",
             schema({"text": {"type": "string", "maxLength": 100},
                     "x": {"type": "integer", "minimum": -20000, "maximum": 20000},
                     "y": {"type": "integer", "minimum": -20000, "maximum": 20000},
                     "button": {"type": "string", "enum": ["left", "right"], "default": "left"},
                     "double": {"type": "boolean", "default": False},
                     "window": window}),
             _click, prepare=_prepare_click, once=True),
    ]
