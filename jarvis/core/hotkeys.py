"""Global F8 (talk) and F12 (stop) keys."""
from __future__ import annotations

import logging
from typing import Callable

log = logging.getLogger(__name__)


def start_hotkeys(on_talk: Callable[[], None] | None, on_stop: Callable[[], None]):
    """Start listening; returns the listener (or ``None`` if unavailable).

    pynput ignores synthetic key presses here, so keys sent by JARVIS itself do not trigger them.
    """
    try:
        from pynput import keyboard

        hotkeys = {"<f12>": on_stop}
        if on_talk:
            hotkeys["<f8>"] = on_talk
        listener = keyboard.GlobalHotKeys(hotkeys)
        listener.daemon = True
        listener.start()
        return listener
    except Exception:
        log.exception("Global hotkeys are unavailable")
        return None
