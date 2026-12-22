"""Volume, screenshots, battery/CPU/RAM, timers and locking the screen."""
from __future__ import annotations

import ctypes
import itertools
import logging
import os
import sys
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable

from core.text import describe_now, fold
from core.tools import Tool, ToolContext, ToolError, ToolResult, schema

log = logging.getLogger(__name__)

_MAX_TIMER_SECONDS = 24 * 3600


class Win32System:
    def __init__(self) -> None:
        self._local = threading.local()

    def stats(self) -> dict:
        import psutil

        battery = psutil.sensors_battery()
        memory = psutil.virtual_memory()
        root = (os.environ.get("SystemDrive", "C:") + "\\") if sys.platform == "win32" else "/"
        disk = psutil.disk_usage(root)
        return {
            "battery": None if battery is None else (battery.percent, battery.power_plugged, battery.secsleft),
            "cpu": psutil.cpu_percent(interval=0.5),
            "ram_used": memory.total - memory.available, "ram_total": memory.total,
            "disk_name": root.rstrip("\\"), "disk_free": disk.free, "disk_total": disk.total,
        }

    def _endpoint(self):
        import comtypes
        from pycaw.pycaw import AudioUtilities

        if not getattr(self._local, "com_ready", False):
            try:
                comtypes.CoInitializeEx()  # uses sys.coinit_flags (multithreaded), not STA
            except OSError:
                pass  # the thread already has COM initialised, which is enough
            self._local.com_ready = True
        try:
            speakers = AudioUtilities.GetSpeakers()
        except Exception as exc:  # COMError "Element not found" without an output device
            raise ToolError("Nenhum dispositivo de saída de som encontrado.") from exc
        if speakers is None:
            raise ToolError("Nenhum dispositivo de saída de som encontrado.")
        return speakers.EndpointVolume

    def get_volume(self) -> tuple[int, bool]:
        endpoint = self._endpoint()
        return round(endpoint.GetMasterVolumeLevelScalar() * 100), bool(endpoint.GetMute())

    def set_volume(self, level: int) -> None:
        self._endpoint().SetMasterVolumeLevelScalar(max(0, min(100, level)) / 100, None)

    def set_mute(self, muted: bool) -> None:
        self._endpoint().SetMute(muted, None)

    def screenshot(self, path: str) -> None:
        from PIL import ImageGrab

        ImageGrab.grab(all_screens=True).save(path)

    def lock(self) -> bool:
        return bool(ctypes.windll.user32.LockWorkStation())


@dataclass
class TimerInfo:
    id: int
    label: str
    seconds: float
    ends: datetime


class TimerManager:
    """In-memory countdown timers. ``on_fire`` is called from a timer thread."""

    def __init__(self, on_fire: Callable[[TimerInfo], None] | None = None,
                 timer_factory: Callable = threading.Timer) -> None:
        self.on_fire = on_fire
        self._factory = timer_factory
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self._timers: dict[int, tuple[TimerInfo, Any]] = {}

    def add(self, seconds: float, label: str = "") -> TimerInfo:
        info = TimerInfo(next(self._ids), label, seconds, datetime.now() + timedelta(seconds=seconds))
        timer = self._factory(seconds, self._fire, (info.id,))
        timer.daemon = True
        with self._lock:
            self._timers[info.id] = (info, timer)
        timer.start()
        return info

    def _fire(self, timer_id: int) -> None:
        with self._lock:
            entry = self._timers.pop(timer_id, None)
        if entry and self.on_fire:
            try:
                self.on_fire(entry[0])
            except Exception:
                log.exception("Timer callback failed")

    def active(self) -> list[TimerInfo]:
        with self._lock:
            return sorted((info for info, _ in self._timers.values()), key=lambda i: i.ends)

    def cancel(self, timer_id: int) -> bool:
        with self._lock:
            entry = self._timers.pop(timer_id, None)
        if entry:
            entry[1].cancel()
        return entry is not None

    def cancel_all(self) -> int:
        return sum(self.cancel(info.id) for info in self.active())


def describe_duration(seconds: float) -> str:
    seconds = int(round(seconds))
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    parts = [f"{value} {unit}{'s' if value != 1 else ''}"
             for value, unit in ((hours, "hora"), (minutes, "minuto"), (seconds, "segundo")) if value]
    return " e ".join(parts) or "0 segundos"


def _gb(value: float) -> str:
    return f"{value / 1024**3:.1f}".replace(".", ",") + " GB"


# -------------------------------------------------------------------------------- tools
def _system_info(args: dict, ctx: ToolContext) -> ToolResult:
    stats = ctx.desktop.system.stats()
    battery = stats.get("battery")
    if battery is None:
        battery_text = "este computador não informa bateria (provavelmente é um desktop)"
    else:
        percent, plugged, seconds_left = battery
        battery_text = f"{round(percent)}%" + (", carregando/na tomada" if plugged else ", usando bateria")
        if not plugged and isinstance(seconds_left, (int, float)) and seconds_left > 0:
            battery_text += f" (cerca de {describe_duration(seconds_left - seconds_left % 60)} restantes)"
    ram_percent = round(100 * stats["ram_used"] / stats["ram_total"]) if stats["ram_total"] else 0
    message = (f"Bateria: {battery_text}. Processador: {round(stats['cpu'])}%. "
               f"Memória: {_gb(stats['ram_used'])} de {_gb(stats['ram_total'])} em uso ({ram_percent}%). "
               f"Disco {stats['disk_name'].rstrip(':') or '/'}: {_gb(stats['disk_free'])} livres. "
               f"{describe_now(datetime.now())}.")
    return ToolResult(True, message)


def _set_volume(args: dict, ctx: ToolContext) -> ToolResult:
    system = ctx.desktop.system
    level, change, mute = args.get("level"), args.get("change"), args.get("mute")
    try:
        current, muted = system.get_volume()
        if level is None and change is not None:
            level = max(0, min(100, current + change))
        if level is not None:
            system.set_volume(level)
            if mute is None and muted and level > 0:
                mute = False
        if mute is not None:
            system.set_mute(mute)
        current, muted = system.get_volume()
    except ToolError:
        raise
    except Exception as exc:  # COM errors
        log.exception("Volume control failed")
        raise ToolError(f"Não consegui controlar o volume: {exc}") from exc
    if level is not None and abs(current - level) > 2:
        raise ToolError(f"Tentei ajustar o volume, mas ele ficou em {current}%.")
    if mute is not None and muted != mute:
        raise ToolError("Não consegui mudar o mudo.")
    return ToolResult(True, f"Volume em {current}%" + (", no mudo." if muted else "."))


def _screenshot(args: dict, ctx: ToolContext) -> ToolResult:
    pictures = ctx.paths.known_folders.get("pictures") or ctx.paths.home
    folder = ctx.paths.flavour.join(pictures, "JARVIS")
    name = f"captura_{datetime.now():%Y-%m-%d_%H-%M-%S}.png"
    path = ctx.paths.check_modify(ctx.paths.flavour.join(folder, name))
    try:
        os.makedirs(folder, exist_ok=True)
        ctx.desktop.system.screenshot(path)
    except OSError as exc:
        raise ToolError(f"Não consegui capturar a tela: {exc}") from exc
    if not os.path.isfile(path) or not os.path.getsize(path):
        raise ToolError("A captura de tela não foi salva.")
    return ToolResult(True, f"Captura de tela salva em '{path}'.")


def _set_timer(args: dict, ctx: ToolContext) -> ToolResult:
    seconds = args.get("minutes", 0) * 60 + args.get("seconds", 0)
    if not 1 <= seconds <= _MAX_TIMER_SECONDS:
        raise ToolError("Informe a duração do temporizador (entre 1 segundo e 24 horas).")
    info = ctx.timers.add(seconds, args.get("label", ""))
    name = f" '{info.label}'" if info.label else ""
    return ToolResult(True, f"Temporizador{name} de {describe_duration(seconds)} criado; "
                            f"toca às {info.ends:%H:%M:%S}.")


def _list_timers(args: dict, ctx: ToolContext) -> ToolResult:
    timers = ctx.timers.active()
    if not timers:
        return ToolResult(True, "Nenhum temporizador ativo.")
    lines = [f"{t.label or 'temporizador'} toca às {t.ends:%H:%M:%S}" for t in timers]
    return ToolResult(True, "Temporizadores ativos: " + "; ".join(lines) + ".")


def _cancel_timer(args: dict, ctx: ToolContext) -> ToolResult:
    timers = ctx.timers.active()
    if not timers:
        raise ToolError("Não há temporizador ativo.")
    label = fold(args.get("label", ""))
    if label in ("todos", "tudo", "all"):
        count = ctx.timers.cancel_all()
        return ToolResult(True, f"Cancelei {count} temporizador(es).")
    matches = [t for t in timers if label and label in fold(t.label)] if label else timers
    if len(matches) != 1:
        listing = "; ".join(f"{t.label or 'temporizador'} às {t.ends:%H:%M}" for t in timers)
        raise ToolError(f"Qual temporizador? Ativos: {listing}. Ou peça para cancelar todos.")
    ctx.timers.cancel(matches[0].id)
    return ToolResult(True, f"Cancelei o temporizador {matches[0].label}".rstrip() + ".")


def _lock_screen(args: dict, ctx: ToolContext) -> ToolResult:
    if not ctx.desktop.system.lock():
        raise ToolError("O Windows não deixou bloquear a tela.")
    return ToolResult(True, "Tela bloqueada.")


def tools() -> list[Tool]:
    return [
        Tool("get_system_info", "Bateria, processador, memória, disco e hora atual.", schema(),
             _system_info, risk="read"),
        Tool("set_volume", "Ajusta o volume: level (0 a 100), change (ex.: 10 ou -10) ou mute.",
             schema({"level": {"type": "integer", "minimum": 0, "maximum": 100},
                     "change": {"type": "integer", "minimum": -100, "maximum": 100},
                     "mute": {"type": "boolean"}}),
             _set_volume, once=True),
        Tool("take_screenshot", "Captura a tela e salva em Imagens\\JARVIS.", schema(), _screenshot, once=True),
        Tool("set_timer", "Cria um temporizador que avisa quando terminar.",
             schema({"minutes": {"type": "number", "minimum": 0, "maximum": 1440},
                     "seconds": {"type": "integer", "minimum": 0, "maximum": 86400},
                     "label": {"type": "string", "maxLength": 80}}),
             _set_timer, once=True),
        Tool("list_timers", "Lista os temporizadores ativos.", schema(), _list_timers, risk="read"),
        Tool("cancel_timer", "Cancela um temporizador (label vazio se só houver um; 'todos' cancela tudo).",
             schema({"label": {"type": "string", "maxLength": 80}}), _cancel_timer, once=True),
        Tool("lock_screen", "Bloqueia a tela do Windows.", schema(), _lock_screen, once=True),
    ]
