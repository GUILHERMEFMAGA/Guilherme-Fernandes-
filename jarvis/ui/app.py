"""The JARVIS control panel (CustomTkinter, dark theme)."""
from __future__ import annotations

import logging
import math
import queue
import tkinter as tk
from typing import Any, Callable

import customtkinter as ctk

log = logging.getLogger(__name__)

BACKGROUND = "#070B11"
PANEL = "#0D141D"
BORDER = "#15303D"
ACCENT = "#00D9FF"
TEXT = "#D6F4FF"
MUTED = "#6E8A99"
DANGER = "#FF4D5A"
OK = "#36E29A"
WARN = "#FFC247"

WIDTH, HEIGHT = 780, 660

_STATUS = {
    "confirming": ("AGUARDANDO CONFIRMAÇÃO", WARN),
    "listening": ("OUVINDO", OK),
    "transcribing": ("TRANSCREVENDO", OK),
    "speaking": ("FALANDO", "#8F7BFF"),
    "executing": ("EXECUTANDO", ACCENT),
    "thinking": ("PENSANDO", ACCENT),
    "loading": ("CARREGANDO", WARN),
    "idle": ("PRONTO", MUTED),
}


def status_of(assistant_state: str, listen_state: str, speaking: bool, loading: bool) -> str:
    """Which status wins when several things happen at once."""
    if assistant_state == "confirming":
        return "confirming"
    if listen_state in ("listening", "transcribing"):
        return listen_state
    if speaking:
        return "speaking"
    if assistant_state in ("thinking", "executing"):
        return assistant_state
    return "loading" if loading else "idle"


def window_geometry(screen_width: int, screen_height: int, scaling: float) -> tuple[int, int, str]:
    """Size that fits above the taskbar (small laptops, 150% scaling) and a centred position.

    CustomTkinter multiplies the size by the DPI scaling, but not the position.
    """
    if screen_width < 400 or screen_height < 300:  # unknown screen
        return WIDTH, HEIGHT, f"{WIDTH}x{HEIGHT}"
    width = int(min(WIDTH, screen_width / scaling - 24))
    height = int(min(HEIGHT, screen_height / scaling - 96))  # taskbar and title bar
    x = max(0, int((screen_width - width * scaling) / 2))
    y = max(0, int((screen_height - (height + 80) * scaling) / 2))
    return width, height, f"{width}x{height}+{x}+{y}"


class JarvisApp:
    """Widgets only; the assistant and voice objects are passed in."""

    def __init__(self, assistant: Any, *, subtitle: str = "", on_talk: Callable[[], None] | None = None,
                 on_mic_toggle: Callable[[bool], None] | None = None,
                 on_close: Callable[[], None] | None = None) -> None:
        self.assistant = assistant
        self.on_talk = on_talk
        self.on_mic_toggle = on_mic_toggle
        self.on_close = on_close
        self._events: queue.Queue = queue.Queue()
        self._assistant_state = "idle"
        self._listen_state = "idle"
        self._speaking = False
        self._loading: set[str] = set()
        self._phase = 0.0
        self._confirm_request: Any = None

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")
        self.root = ctk.CTk()
        self.root.title("JARVIS")
        scaling = max(1.0, self.root.winfo_fpixels("1i") / 96)
        width, height, geometry = window_geometry(self.root.winfo_screenwidth(), self.root.winfo_screenheight(),
                                                  scaling)
        self.root.geometry(geometry)
        self.root.minsize(min(600, width), min(460, height))
        self.root.configure(fg_color=BACKGROUND)
        self.root.grid_columnconfigure(0, weight=1)
        self.root.grid_rowconfigure(1, weight=1)
        self.root.protocol("WM_DELETE_WINDOW", self.close)

        self._build_header(subtitle)
        self._build_history()
        self._build_confirmation()
        self._build_controls()
        self.root.after(50, self._poll)
        self.root.after(80, self._animate)

    # ----------------------------------------------------------------- layout
    def _font(self, size: int, weight: str = "normal", family: str = "Segoe UI"):
        return ctk.CTkFont(family=family, size=size, weight=weight)

    def _panel(self, row: int, **grid: Any):
        frame = ctk.CTkFrame(self.root, fg_color=PANEL, corner_radius=12, border_width=1, border_color=BORDER)
        frame.grid(row=row, column=0, sticky="nsew", padx=14, **grid)
        return frame

    def _build_header(self, subtitle: str) -> None:
        header = self._panel(0, pady=(14, 8))
        header.grid_columnconfigure(1, weight=1)
        self.orb = tk.Canvas(header, width=56, height=56, bg=PANEL, highlightthickness=0)
        self.orb.grid(row=0, column=0, rowspan=2, padx=(14, 10), pady=10)
        self._ring = self.orb.create_oval(6, 6, 50, 50, outline=BORDER, width=2)
        self._arc_outer = self.orb.create_arc(6, 6, 50, 50, start=0, extent=100, style="arc",
                                              outline=ACCENT, width=3)
        self._arc_inner = self.orb.create_arc(15, 15, 41, 41, start=180, extent=140, style="arc",
                                              outline=ACCENT, width=2)
        self._core = self.orb.create_oval(23, 23, 33, 33, fill=ACCENT, outline="")
        ctk.CTkLabel(header, text="J A R V I S", text_color=ACCENT, font=self._font(24, "bold")).grid(
            row=0, column=1, sticky="sw", pady=(10, 0))
        ctk.CTkLabel(header, text=subtitle or "assistente local e offline", text_color=MUTED,
                     font=self._font(12)).grid(row=1, column=1, sticky="nw", pady=(0, 8))
        self.status_label = ctk.CTkLabel(header, text="● PRONTO", text_color=MUTED, font=self._font(13, "bold"))
        self.status_label.grid(row=0, column=2, rowspan=2, padx=16, sticky="e")

    def _build_history(self) -> None:
        frame = self._panel(1, pady=0)
        frame.grid_rowconfigure(0, weight=1)
        frame.grid_columnconfigure(0, weight=1)
        self.history = ctk.CTkTextbox(frame, fg_color=PANEL, text_color=TEXT, wrap="word", corner_radius=12,
                                      font=self._font(13, family="Consolas"))
        self.history.grid(row=0, column=0, sticky="nsew", padx=6, pady=6)
        for tag, color in (("user", "#FFFFFF"), ("jarvis", ACCENT), ("action", MUTED), ("ok", OK),
                           ("fail", DANGER), ("notice", WARN)):
            self.history.tag_config(tag, foreground=color)
        self.history.configure(state="disabled")

    def _build_confirmation(self) -> None:
        self.confirm_frame = ctk.CTkFrame(self.root, fg_color="#1D1A0E", corner_radius=12, border_width=1,
                                          border_color=WARN)
        self.confirm_frame.grid(row=2, column=0, sticky="ew", padx=14, pady=(8, 0))
        self.confirm_frame.grid_columnconfigure(0, weight=1)
        self.confirm_label = ctk.CTkLabel(self.confirm_frame, text="", text_color=TEXT, wraplength=480,
                                          justify="left", anchor="w", font=self._font(13, "bold"))
        self.confirm_label.grid(row=0, column=0, sticky="ew", padx=14, pady=10)
        ctk.CTkButton(self.confirm_frame, text="✔ Sim", width=80, fg_color="#14603F", hover_color="#1B7D52",
                      command=lambda: self._answer(True)).grid(row=0, column=1, padx=4)
        ctk.CTkButton(self.confirm_frame, text="✖ Não", width=80, fg_color="#6B1F27", hover_color="#8C2933",
                      command=lambda: self._answer(False)).grid(row=0, column=2, padx=(4, 12))
        self.confirm_frame.grid_remove()

    def _build_controls(self) -> None:
        frame = self._panel(3, pady=(8, 14))
        frame.grid_columnconfigure(0, weight=1)
        self.entry = ctk.CTkEntry(frame, placeholder_text="Digite um comando e aperte Enter…", height=38,
                                  fg_color=BACKGROUND, border_color=BORDER, text_color=TEXT,
                                  font=self._font(14))
        self.entry.grid(row=0, column=0, columnspan=3, sticky="ew", padx=(12, 6), pady=(12, 6))
        self.entry.bind("<Return>", self._send)
        ctk.CTkButton(frame, text="Enviar", width=90, height=38, fg_color="#0B5566", hover_color="#0E7490",
                      command=self._send).grid(row=0, column=3, padx=(0, 12), pady=(12, 6))
        self.talk_button = ctk.CTkButton(frame, text="● Falar (F8)", height=36, fg_color="#0F3D2E",
                                         hover_color="#165A43", command=self._talk)
        self.talk_button.grid(row=1, column=0, sticky="w", padx=12, pady=(0, 12))
        self.mic_switch = ctk.CTkSwitch(frame, text="Microfone", progress_color=ACCENT, text_color=MUTED,
                                        command=self._toggle_mic)
        self.mic_switch.grid(row=1, column=1, sticky="w", padx=8, pady=(0, 12))
        ctk.CTkButton(frame, text="■ Parar (F12)", height=36, width=130, fg_color="#7A1E28",
                      hover_color="#A0283A", command=self.assistant.stop).grid(
            row=1, column=2, columnspan=2, sticky="e", padx=12, pady=(0, 12))
        if self.on_talk is None:
            self.talk_button.configure(state="disabled", text="Voz desligada")
            self.mic_switch.configure(state="disabled")
        else:
            self.mic_switch.select()

    # ----------------------------------------------------------------- input
    def _send(self, event: Any = None) -> None:
        text = self.entry.get().strip()
        if text:
            self.entry.delete(0, "end")
            self.assistant.submit(text, source="text")

    def _answer(self, approved: bool) -> None:
        if self.assistant.answer(approved):
            self._append("user", f"Você: {'sim' if approved else 'não'}")

    def _talk(self) -> None:
        if self.on_talk:
            self.on_talk()

    def _toggle_mic(self) -> None:
        if self.on_mic_toggle:
            self.on_mic_toggle(bool(self.mic_switch.get()))

    # ---------------------------------------------------------------- events
    def post(self, kind: str, payload: dict | None = None) -> None:
        """Thread-safe: called by the worker, voice and hotkey threads."""
        self._events.put((kind, payload or {}))

    def _poll(self) -> None:
        for _ in range(200):
            try:
                kind, payload = self._events.get_nowait()
            except queue.Empty:
                break
            try:
                self.handle_event(kind, payload)
            except Exception:
                log.exception("UI event %s failed", kind)
        self.root.after(50, self._poll)

    def handle_event(self, kind: str, payload: dict) -> None:
        if kind == "status":
            self._assistant_state = payload["state"]
        elif kind == "listen":
            self._listen_state = payload["state"]
        elif kind == "speaking":
            self._speaking = payload["value"]
        elif kind == "loading":
            source = payload.get("source", "")
            (self._loading.add if payload["value"] else self._loading.discard)(source)
        elif kind == "user":
            self._append("user", f"Você: {payload['text']}")
        elif kind == "reply":
            self._append("fail" if payload.get("error") else "jarvis", f"JARVIS: {payload['text']}")
        elif kind == "action":
            self._append("action", f"   › {payload['text']}")
        elif kind == "action_result":
            mark, tag = ("✔", "ok") if payload["ok"] else ("✖", "fail")
            self._append(tag, f"   {mark} {payload['text']}")
        elif kind == "notice":
            self._append("notice", f"   • {payload['text']}")
        elif kind == "stopped":
            self._append("notice", "   ■ Parado.")
        elif kind == "confirm":
            self._show_confirmation(payload["request"])
        elif kind == "confirm_done":
            self._hide_confirmation()
        elif kind == "stop_key":
            self.assistant.stop()
        elif kind == "talk_key":
            self._talk()
        self._refresh_status()

    def _show_confirmation(self, request: Any) -> None:
        if request.done:
            return
        self._confirm_request = request
        self.confirm_label.configure(text=request.question)
        self.confirm_frame.grid()
        self._append("notice", f"   ? {request.question}")
        self.root.deiconify()
        self.root.lift()

    def _hide_confirmation(self) -> None:
        self._confirm_request = None
        self.confirm_frame.grid_remove()

    def _append(self, tag: str, line: str) -> None:
        self.history.configure(state="normal")
        self.history.insert("end", line + "\n", tag)
        self.history.configure(state="disabled")
        self.history.see("end")

    def _refresh_status(self) -> None:
        if self._confirm_request is not None and self._confirm_request.done:
            self._hide_confirmation()
        state = status_of(self._assistant_state, self._listen_state, self._speaking, bool(self._loading))
        text, color = _STATUS[state]
        self.status_label.configure(text=f"● {text}", text_color=color)

    def _animate(self) -> None:
        state = status_of(self._assistant_state, self._listen_state, self._speaking, bool(self._loading))
        color = ACCENT if state == "idle" else _STATUS[state][1]
        speed = 2 if state == "idle" else 12
        self._phase = (self._phase + speed) % 360
        pulse = 0 if state == "idle" else 2 * math.sin(math.radians(self._phase * 3))
        self.orb.itemconfigure(self._arc_outer, start=self._phase, outline=color)
        self.orb.itemconfigure(self._arc_inner, start=-self._phase * 1.5, outline=color)
        self.orb.coords(self._core, 23 - pulse, 23 - pulse, 33 + pulse, 33 + pulse)
        self.orb.itemconfigure(self._core, fill=color)
        self.root.after(80, self._animate)

    # ----------------------------------------------------------------- lifecycle
    def _focus_entry_on_window_focus(self, event: Any) -> None:
        if event.widget is self.root:  # the window itself got focus, not one of its widgets
            self.entry.focus_set()

    def run(self) -> None:
        self.root.bind("<FocusIn>", self._focus_entry_on_window_focus, add="+")
        # CustomTkinter hides and re-shows the window to paint the dark title bar, losing focus.
        self.root.after(300, self.entry.focus_force)
        self.root.mainloop()

    def close(self) -> None:
        try:
            if self.on_close:
                self.on_close()
        finally:
            self.root.destroy()
