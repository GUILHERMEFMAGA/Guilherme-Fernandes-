"""The control panel with fake widgets (no display needed).

Every keyword argument and method used is checked against the real CustomTkinter classes,
which catches API mistakes even though nothing is drawn.
"""
from __future__ import annotations

import inspect
import tkinter as real_tk
from types import SimpleNamespace

import pytest

ctk = pytest.importorskip("customtkinter")
import ui.app as ui_app  # noqa: E402

from core.safety import ConfirmRequest  # noqa: E402

CREATED: list = []


class FakeWidget:
    real: type

    def __init__(self, *args, **kwargs):
        self.kwargs = kwargs
        self.calls: list = []
        self.text = kwargs.get("text", "")
        self.lines: list = []
        self.value = ""
        self.visible = True
        self.selected = False
        CREATED.append(self)

    def configure(self, **kwargs):
        self.calls.append(("configure", (), kwargs))
        self.text = kwargs.get("text", self.text)

    def insert(self, *args):
        self.calls.append(("insert", args, {}))
        if len(args) == 3:
            self.lines.append((args[2], args[1]))
        else:
            self.value += args[1]

    def winfo_fpixels(self, distance):
        return 144.0  # 150% scaling

    def winfo_screenwidth(self):
        return 1920

    def winfo_screenheight(self):
        return 1080

    def get(self):
        return self.selected if self.real is ctk.CTkSwitch else self.value

    def delete(self, *args):
        self.value = ""

    def select(self):
        self.selected = True

    def grid_remove(self):
        self.visible = False

    def grid(self, **kwargs):
        self.calls.append(("grid", (), kwargs))
        self.visible = True

    def __getattr__(self, name):
        def method(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            return 1

        return method


def fake(real_class):
    return type(f"Fake{real_class.__name__}", (FakeWidget,), {"real": real_class})


FAKE_CTK = SimpleNamespace(
    set_appearance_mode=lambda mode: None, set_default_color_theme=lambda theme: None,
    CTkFont=lambda **kwargs: ("font", kwargs),
    **{name: fake(getattr(ctk, name)) for name in
       ("CTk", "CTkFrame", "CTkLabel", "CTkTextbox", "CTkEntry", "CTkButton", "CTkSwitch")})
FAKE_TK = SimpleNamespace(Canvas=fake(real_tk.Canvas))


class FakeAssistant:
    def __init__(self):
        self.submitted, self.answers, self.stops = [], [], 0

    def submit(self, text, source="text"):
        self.submitted.append((text, source))

    def answer(self, approved):
        self.answers.append(approved)
        return True

    def stop(self):
        self.stops += 1


@pytest.fixture
def app(monkeypatch):
    CREATED.clear()
    monkeypatch.setattr(ui_app, "ctk", FAKE_CTK)
    monkeypatch.setattr(ui_app, "tk", FAKE_TK)
    talks, toggles = [], []
    instance = ui_app.JarvisApp(FakeAssistant(), subtitle="teste", on_talk=lambda: talks.append(1),
                                on_mic_toggle=toggles.append)
    instance.talks, instance.toggles = talks, toggles
    return instance


def button(text):
    return next(w for w in CREATED if w.real is ctk.CTkButton and text in w.kwargs.get("text", ""))


def history(app):
    return [line.strip() for _, line in app.history.lines]


def test_status_priority():
    assert ui_app.status_of("confirming", "listening", True, True) == "confirming"
    assert ui_app.status_of("thinking", "listening", False, False) == "listening"
    assert ui_app.status_of("thinking", "idle", True, False) == "speaking"
    assert ui_app.status_of("executing", "idle", False, False) == "executing"
    assert ui_app.status_of("idle", "idle", False, True) == "loading"
    assert ui_app.status_of("idle", "idle", False, False) == "idle"


def test_events_from_other_threads_reach_the_history(app):
    for kind, payload in (("user", {"text": "oi"}), ("status", {"state": "executing"}),
                          ("action", {"text": "open_app(name='x')"}),
                          ("action_result", {"ok": False, "text": "falhou"}),
                          ("reply", {"text": "Não deu.", "error": False}), ("stopped", {})):
        app.post(kind, payload)
    app._poll()
    lines = history(app)
    assert lines[0] == "Você: oi\n".strip() and "JARVIS: Não deu." in lines
    assert any("✖ falhou" in line for line in lines)
    assert "EXECUTANDO" in app.status_label.text


def test_loading_until_voice_and_model_are_ready(app):
    app.handle_event("loading", {"value": True, "source": "voice"})
    app.handle_event("loading", {"value": True, "source": "model"})
    app.handle_event("loading", {"value": False, "source": "voice"})
    assert "CARREGANDO" in app.status_label.text
    app.handle_event("loading", {"value": False, "source": "model"})
    assert "PRONTO" in app.status_label.text


def test_typing_and_buttons(app):
    app.entry.value = "  abre o chrome  "
    app._send()
    assert app.assistant.submitted == [("abre o chrome", "text")] and app.entry.value == ""
    button("Parar").kwargs["command"]()
    assert app.assistant.stops == 1
    button("Falar").kwargs["command"]()
    app.handle_event("talk_key", {})
    assert app.talks == [1, 1]
    app.mic_switch.selected = False
    app._toggle_mic()
    assert app.toggles == [False]


def test_confirmation_bar(app):
    assert app.confirm_frame.visible is False
    request = ConfirmRequest("Mandar para a Lixeira teste.txt?")
    app.handle_event("confirm", {"request": request})
    assert app.confirm_frame.visible and app.confirm_label.text == request.question
    button("Sim").kwargs["command"]()
    assert app.assistant.answers == [True]
    request.resolve(True)
    app.handle_event("confirm_done", {"approved": True})
    assert app.confirm_frame.visible is False


def test_without_voice_the_mic_is_disabled(monkeypatch):
    CREATED.clear()
    monkeypatch.setattr(ui_app, "ctk", FAKE_CTK)
    monkeypatch.setattr(ui_app, "tk", FAKE_TK)
    instance = ui_app.JarvisApp(FakeAssistant())
    assert ("configure", (), {"state": "disabled", "text": "Voz desligada"}) in instance.talk_button.calls


def test_animation_and_close(app):
    closed = []
    app.on_close = lambda: closed.append(1)
    app.handle_event("speaking", {"value": True})
    app._animate()
    app.close()
    assert closed == [1] and any(name == "destroy" for name, _, _ in app.root.calls)


@pytest.mark.parametrize("screen,scaling", [((1366, 768), 1.0), ((1920, 1080), 1.5), ((1280, 720), 1.0),
                                             ((1024, 768), 1.0), ((3840, 2160), 2.0)])
def test_window_fits_above_the_taskbar(screen, scaling):
    width, height, geometry = ui_app.window_geometry(*screen, scaling)
    x, y = (int(v) for v in geometry.split("+")[1:])
    title_bar, taskbar = 32 * scaling, 48 * scaling
    assert x + width * scaling <= screen[0] and y + title_bar + height * scaling <= screen[1] - taskbar
    assert height >= 460


def test_focus_returns_to_the_text_box(app):
    app.entry.calls.clear()
    app._focus_entry_on_window_focus(SimpleNamespace(widget=app.entry))
    app._focus_entry_on_window_focus(SimpleNamespace(widget=app.root))
    assert [name for name, _, _ in app.entry.calls] == ["focus_set"]


def _allowed_options(real_class) -> set:
    names = set(inspect.signature(real_class.__init__).parameters)
    for attribute in dir(real_class):
        if attribute.startswith("_valid_tk"):
            names |= set(getattr(real_class, attribute))
    return names


def test_widget_options_and_methods_exist_in_the_real_library(app):
    app.entry.value = "x"
    app._send()
    app.handle_event("confirm", {"request": ConfirmRequest("?")})
    app._animate()
    app.run()
    app.close()
    problems = []
    for widget in CREATED:
        real = widget.real
        if real is real_tk.Canvas:
            continue
        allowed = _allowed_options(real)
        options = set(widget.kwargs) | {k for name, _, kw in widget.calls if name == "configure" for k in kw}
        problems += [f"{real.__name__}: opção desconhecida {o}" for o in options - allowed]
        methods = {name for name, _, _ in widget.calls}
        problems += [f"{real.__name__}: método inexistente {m}" for m in methods if not hasattr(real, m)]
    canvas_methods = {name for widget in CREATED if widget.real is real_tk.Canvas for name, _, _ in widget.calls}
    problems += [f"Canvas: método inexistente {m}" for m in canvas_methods if not hasattr(real_tk.Canvas, m)]
    assert problems == []
