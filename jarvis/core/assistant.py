"""Controller: queues requests, routes confirmations and stop, reports events to the front-end."""
from __future__ import annotations

import logging
import queue
import sys
import threading
from typing import Any, Callable

from core.brain import Brain, TurnResult
from core.cancel import CancelToken, Cancelled
from core.safety import Confirmer, ConfirmRequest
from core.text import is_stop_command, parse_yes_no
from core.tools import Session, ToolContext, summarize_arguments

log = logging.getLogger(__name__)


def initialize_com() -> None:
    """COM (used by pywinauto, pycaw and pywin32) must be initialised on each thread."""
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.ole32.CoInitializeEx(None, 0)  # multithreaded, matches sys.coinit_flags = 0


class Assistant:
    """Events: status, user, reply, action, action_result, confirm, confirm_done, notice, stopped."""

    def __init__(self, brain: Brain, confirmer: Confirmer, speaker: Any = None,
                 on_event: Callable[[str, dict], None] | None = None) -> None:
        self.brain = brain
        self.confirmer = confirmer
        self.speaker = speaker
        self.on_event = on_event or (lambda kind, payload: None)
        self.state = "idle"
        brain.on_event = self._brain_event
        confirmer.handler = self._ask
        confirmer.on_resolved = self._resolved
        self._queue: queue.Queue = queue.Queue()
        self._token: CancelToken | None = None
        self._job_running = False
        self._closing = CancelToken()  # cancels a background job (model warm-up) on exit
        self._worker: threading.Thread | None = None

    # --------------------------------------------------------------------------- events
    def emit(self, kind: str, **payload: Any) -> None:
        try:
            self.on_event(kind, payload)
        except Exception:
            log.exception("Event handler failed for %s", kind)

    def _set_state(self, state: str) -> None:
        self.state = state
        self.emit("status", state=state)

    def _brain_event(self, kind: str, payload: dict) -> None:
        if kind == "thinking":
            self._set_state("thinking")
        elif kind == "tool_start":
            self._set_state("executing")
            self.emit("action", text=f"{payload['name']}({summarize_arguments(payload['args'])})")
        elif kind == "tool_end":
            result = payload["result"]
            self.emit("action_result", ok=result.ok, text=result.message)

    def _ask(self, request: ConfirmRequest) -> None:
        self._set_state("confirming")
        self.emit("confirm", request=request)
        if self.speaker and not request.done:
            self.speaker.say(f"{request.spoken} Diga sim ou não.")

    def _resolved(self, request: ConfirmRequest) -> None:
        if self.speaker:
            self.speaker.stop()  # no need to keep reading a question already answered
        self.emit("confirm_done", approved=request.approved)

    # ------------------------------------------------------------------------- requests
    def handle_text(self, text: str) -> TurnResult:
        """Run one request to completion on the current thread."""
        token = CancelToken()
        self._token = token
        log.info("Request: %s", text)
        self.emit("user", text=text)
        self._set_state("thinking")
        try:
            result = self.brain.handle(text, token)
        except KeyboardInterrupt:
            token.cancel()
            result = TurnResult("Parei tudo.", cancelled=True)
        except Exception:
            log.exception("Request failed")
            result = TurnResult("Tive um erro interno. Veja o arquivo logs\\jarvis.log.", error=True)
        finally:
            self._token = None
        self.emit("reply", text=result.reply, cancelled=result.cancelled, error=result.error)
        if self.speaker and not result.cancelled:
            self.speaker.say(result.reply)
        self._set_state("idle")
        return result

    def submit(self, text: str, source: str = "text") -> None:
        """Entry point for typed or spoken input (any thread)."""
        text = (text or "").strip()
        if not text:
            return
        if self.confirmer.pending is not None:
            answer = parse_yes_no(text)
            if answer is None:
                if source == "text":
                    self.emit("notice", text="Responda sim ou não (ou use os botões).")
                return
            self.emit("user", text=text)
            self.confirmer.resolve_pending(answer)
            return
        if is_stop_command(text):
            self.stop()
            return
        if self.busy:
            self.emit("notice", text=f"Na fila: {text}")
        self._queue.put(text)

    def answer(self, approved: bool) -> bool:
        return self.confirmer.resolve_pending(approved)

    @property
    def busy(self) -> bool:
        return self._token is not None or self._job_running or not self._queue.empty()

    def stop(self) -> None:
        """F12 / stop button: cancel the task, the queue, the question and the speech."""
        jobs = []
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            if callable(item):
                jobs.append(item)  # preparing the model is not something to stop
        for job in jobs:
            self._queue.put(job)
        token = self._token
        if token:
            token.cancel()
        self.confirmer.resolve_pending(False)
        if self.speaker:
            self.speaker.stop()
        log.info("Stop requested")
        self.emit("stopped")

    def announce(self, text: str) -> None:
        """Message not tied to a request (for example a timer)."""
        self.emit("reply", text=text, cancelled=False, error=False)
        if self.speaker:
            self.speaker.say(text)
        elif sys.platform == "win32":
            import winsound

            winsound.MessageBeep()

    # --------------------------------------------------------------------------- worker
    def run_in_background(self, job: Callable[[CancelToken], None]) -> None:
        """Run ``job`` on the worker thread; requests submitted meanwhile wait their turn."""
        self._job_running = True
        self._queue.put(job)

    def start(self) -> None:
        if self._worker is None:
            self._worker = threading.Thread(target=self._run, daemon=True, name="jarvis-worker")
            self._worker.start()

    def _run(self) -> None:
        initialize_com()
        while True:
            item = self._queue.get()
            if item is None:
                return
            if callable(item):
                try:
                    item(self._closing)
                except Cancelled:
                    pass
                except Exception:
                    log.exception("Background job failed")
                finally:
                    self._job_running = False
            else:
                self.handle_text(item)

    def shutdown(self) -> None:
        self._closing.cancel()
        self.stop()
        self._queue.put(None)
        if self._worker:
            self._worker.join(timeout=5)


def create_assistant(config: Any, *, llm: Any, memory: Any, desktop: Any, paths: Any, timers: Any,
                     registry: Any, speaker: Any = None, on_event: Callable | None = None,
                     console_mode: bool = False) -> Assistant:
    """Wire brain, confirmations and tool context together."""
    session = Session(console_mode=console_mode)
    confirmer = Confirmer(timeout=config.safety.confirm_timeout_seconds)

    def context(cancel: CancelToken) -> ToolContext:
        session.turn_window = None
        return ToolContext(config, desktop, paths, timers, cancel,
                           confirm=lambda question, spoken=None: confirmer.ask(question, spoken, cancel),
                           session=session)

    brain = Brain(llm, registry, memory, context, max_steps=config.agent.max_steps,
                  history_turns=config.agent.history_turns, num_ctx=config.llm.num_ctx)
    assistant = Assistant(brain, confirmer, speaker, on_event)
    timers.on_fire = lambda info: assistant.announce(
        f"Tempo esgotado: {info.label}!" if info.label else "O temporizador terminou!")
    return assistant
