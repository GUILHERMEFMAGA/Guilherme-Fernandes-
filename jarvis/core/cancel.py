"""Cooperative cancellation used by F12 / the stop button."""
from __future__ import annotations

import logging
import threading
from typing import Callable

log = logging.getLogger(__name__)


class Cancelled(Exception):
    """The user asked to stop the current task."""


class CancelToken:
    """One token per user request. ``cancel()`` is thread-safe and idempotent."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._callbacks: list[Callable[[], None]] = []

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        with self._lock:
            if self._event.is_set():
                return
            self._event.set()
            callbacks, self._callbacks = self._callbacks, []
        for callback in callbacks:
            try:
                callback()
            except Exception:  # a failing callback must not block the others
                log.exception("Cancel callback failed")

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise Cancelled()

    def sleep(self, seconds: float) -> None:
        """Sleep that wakes up (and raises) as soon as the token is cancelled."""
        if self._event.wait(seconds):
            raise Cancelled()

    def on_cancel(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Register ``callback``; returns a function that unregisters it."""
        with self._lock:
            already = self._event.is_set()
            if not already:
                self._callbacks.append(callback)
        if already:
            callback()

        def unsubscribe() -> None:
            with self._lock:
                if callback in self._callbacks:
                    self._callbacks.remove(callback)

        return unsubscribe


def run_cancellable(function: Callable[[], object], cancel: CancelToken, poll: float = 0.05):
    """Run a blocking call in a helper thread so F12 does not have to wait for it."""
    box: dict = {}
    done = threading.Event()

    def work() -> None:
        try:
            box["value"] = function()
        except Exception as exc:  # re-raised in the caller's thread
            box["error"] = exc
        finally:
            done.set()

    threading.Thread(target=work, daemon=True).start()
    while not done.wait(poll):
        cancel.raise_if_cancelled()
    cancel.raise_if_cancelled()
    if "error" in box:
        raise box["error"]
    return box.get("value")
