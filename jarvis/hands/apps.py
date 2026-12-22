"""Open and close applications."""
from __future__ import annotations

import difflib
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.safety import BROWSER_PROCESSES, SafetyError, blocked_app_reason
from core.text import fold, similarity, words
from core.tools import Prepared, Tool, ToolContext, ToolError, ToolResult, schema
from hands.windows import Window, label, match_score, wait_for_new_window

log = logging.getLogger(__name__)

LAUNCH_TIMEOUT = 20.0


@dataclass(frozen=True)
class AppEntry:
    name: str
    target: str  # passed to os.startfile
    executable: str = ""  # program behind a shortcut, when known
    processes: tuple[str, ...] = ()  # process names of its windows


def _builtin(name: str, target: str, *processes: str) -> AppEntry:
    return AppEntry(name, target, processes=tuple(p.lower() for p in processes))


_NOTEPAD = _builtin("Bloco de Notas", "notepad.exe", "notepad.exe")
_CALCULATOR = _builtin("Calculadora", "calc.exe", "calculatorapp.exe", "calculator.exe")
_EXPLORER = _builtin("Explorador de Arquivos", "explorer.exe", "explorer.exe")
_SETTINGS = _builtin("Configurações", "ms-settings:", "systemsettings.exe")
_BROWSER = _builtin("navegador", "https://www.google.com", *BROWSER_PROCESSES)

BUILTIN_APPS: dict[str, AppEntry] = {
    **dict.fromkeys(("bloco de notas", "bloco de nota", "notepad"), _NOTEPAD),
    **dict.fromkeys(("calculadora", "calculator", "calc"), _CALCULATOR),
    **dict.fromkeys(("explorador de arquivos", "explorador", "gerenciador de arquivos", "meus arquivos",
                     "meu computador", "este computador"), _EXPLORER),
    **dict.fromkeys(("configuracoes", "configuracoes do windows", "ajustes"), _SETTINGS),
    **dict.fromkeys(("navegador", "internet", "browser"), _BROWSER),
    "paint": _builtin("Paint", "mspaint.exe", "mspaint.exe"),
    "chrome": _builtin("Google Chrome", "chrome.exe", "chrome.exe"),
    "google chrome": _builtin("Google Chrome", "chrome.exe", "chrome.exe"),
    "edge": _builtin("Microsoft Edge", "msedge.exe", "msedge.exe"),
    "microsoft edge": _builtin("Microsoft Edge", "msedge.exe", "msedge.exe"),
    "firefox": _builtin("Firefox", "firefox.exe", "firefox.exe"),
    "word": _builtin("Word", "winword.exe", "winword.exe"),
    "excel": _builtin("Excel", "excel.exe", "excel.exe"),
    "powerpoint": _builtin("PowerPoint", "powerpnt.exe", "powerpnt.exe"),
}

_PREFIXES = ("o ", "a ", "os ", "as ", "meu ", "minha ", "app ", "aplicativo ", "programa ", "do ", "da ")


def normalize_name(name: str) -> str:
    cleaned = fold(name).strip(" .!?\"'")
    changed = True
    while changed:
        changed = False
        for prefix in _PREFIXES:
            if cleaned.startswith(prefix):
                cleaned, changed = cleaned[len(prefix):], True
    return cleaned


def find_app(name: str, entries: list[AppEntry]) -> AppEntry | None:
    """Exact name, then all words, then substring, then a close spelling."""
    wanted = normalize_name(name)
    if not wanted:
        return None
    for entry in entries:
        if fold(entry.name) == wanted:
            return entry
    wanted_words = words(wanted)
    by_words = [e for e in entries if wanted_words and all(w in words(e.name) for w in wanted_words)]
    if by_words:
        return min(by_words, key=lambda e: len(e.name))
    if len(wanted) >= 3:
        contained = [e for e in entries if wanted in fold(e.name)]
        if contained:
            return min(contained, key=lambda e: len(e.name))
    best = max(entries, key=lambda e: similarity(e.name, wanted), default=None)
    if best is not None and similarity(best.name, wanted) >= 0.8:
        return best
    return None


class WindowsAppCatalog:
    """Installed applications from the shell's Apps folder, with Start Menu shortcuts as backup."""

    def __init__(self) -> None:
        self._cache: list[AppEntry] | None = None

    def installed(self, refresh: bool = False) -> list[AppEntry]:
        if self._cache is None or refresh:
            entries: list[AppEntry] = []
            for source in (self._apps_folder, self._start_menu):
                try:
                    entries = source()
                except Exception:
                    log.exception("Could not list applications")
                if entries:
                    break
            self._cache = entries
        return self._cache

    @staticmethod
    def _apps_folder() -> list[AppEntry]:
        import win32com.client

        folder = win32com.client.Dispatch("Shell.Application").NameSpace("shell:AppsFolder")
        entries = []
        for item in folder.Items():
            path = str(item.Path)
            executable = path if path.lower().endswith(".exe") else ""
            entries.append(AppEntry(str(item.Name), "shell:AppsFolder\\" + path, executable))
        return entries

    @staticmethod
    def _start_menu() -> list[AppEntry]:
        import win32com.client

        shell = win32com.client.Dispatch("WScript.Shell")
        entries = []
        for variable in ("ProgramData", "APPDATA"):
            base = Path(os.environ.get(variable, ""), "Microsoft", "Windows", "Start Menu", "Programs")
            if not base.is_dir():
                continue
            for link in base.rglob("*.lnk"):
                try:
                    executable = str(shell.CreateShortcut(str(link)).TargetPath)
                except Exception:
                    executable = ""
                entries.append(AppEntry(link.stem, str(link), executable))
        return entries

    def launch(self, entry: AppEntry) -> None:
        os.startfile(entry.target)  # noqa: S606 - target comes from the installed app list

    def is_running(self, processes: tuple[str, ...], name: str) -> bool:
        import psutil

        wanted = {p.lower() for p in processes} | {normalize_name(name).replace(" ", "") + ".exe"}
        return any((p.info.get("name") or "").lower() in wanted for p in psutil.process_iter(["name"]))


def resolve_app(name: str, catalog: Any) -> AppEntry:
    reason = blocked_app_reason(name)
    if reason:
        raise SafetyError(reason)
    key = normalize_name(name)
    entry = BUILTIN_APPS.get(fold(name)) or BUILTIN_APPS.get(key) or find_app(key, catalog.installed())
    if entry is None:
        entry = find_app(key, catalog.installed(refresh=True))  # installed since we last looked
    if entry is None:
        close = difflib.get_close_matches(key, [fold(e.name) for e in catalog.installed()], 3, 0.5)
        hint = f" Parecidos: {', '.join(close)}." if close else ""
        raise ToolError(f"Não encontrei o programa '{name}'.{hint}")
    program = entry.executable or ("" if entry.target.startswith(("http", "ms-")) else entry.target)
    reason = blocked_app_reason(entry.name, program)
    if reason:
        raise SafetyError(reason)
    return entry


# -------------------------------------------------------------------------------- tools
def _prepare_open(args: dict, ctx: ToolContext) -> Prepared:
    return Prepared(dict(args, _entry=resolve_app(args["name"], ctx.desktop.apps)))


def _open_app(args: dict, ctx: ToolContext) -> ToolResult:
    entry: AppEntry = args["_entry"]
    manager = ctx.desktop.windows
    before = {w.handle for w in manager.list_windows()}
    try:
        ctx.desktop.apps.launch(entry)
    except OSError as exc:
        raise ToolError(f"Não consegui abrir {entry.name}: {exc.strerror or exc}. "
                        "Talvez não esteja instalado.") from exc

    def matches(window: Window) -> bool:
        return (window.process_name.lower() in entry.processes or match_score(window, entry.name) >= 1
                or match_score(window, normalize_name(args["name"])) >= 1)

    window, matched = wait_for_new_window(ctx, before, matches, LAUNCH_TIMEOUT)
    if window is None:
        raise ToolError(f"Mandei abrir {entry.name}, mas nenhuma janela apareceu em "
                        f"{int(LAUNCH_TIMEOUT)} segundos.")
    if matched:
        manager.focus(window.handle)
        ctx.session.turn_window = ctx.session.last_window = window.handle
        ctx.cancel.sleep(0.8)  # let the new window finish loading before anything is typed
        if entry is _NOTEPAD:
            _ensure_blank_document(ctx, window.handle)
        return ToolResult(True, f"Abri {entry.name} (janela '{label(window)}').")
    return ToolResult(True, f"Mandei abrir {entry.name}; a janela que apareceu foi '{label(window)}'.")


def _ensure_blank_document(ctx: ToolContext, handle: int) -> None:
    """Windows 11's Notepad reopens earlier tabs; new text must not land inside one of them."""
    window = ctx.desktop.windows.foreground()
    if window is None or window.handle != handle or window.process_name.lower() != "notepad.exe":
        return
    if fold(window.title).lstrip("*• ").startswith(("sem titulo", "untitled")):
        return
    ctx.desktop.keyboard.hotkey(["ctrl", "n"])  # a new empty tab; nothing is closed or changed
    ctx.cancel.sleep(0.5)


def _prepare_close(args: dict, ctx: ToolContext) -> Prepared:
    name = normalize_name(args["name"])
    manager = ctx.desktop.windows
    entry = BUILTIN_APPS.get(fold(args["name"])) or BUILTIN_APPS.get(name)
    processes = entry.processes if entry else ()
    windows = [w for w in manager.list_windows() if not manager.is_own(w)]
    stem = name.replace(" ", "")
    matched = [w for w in windows if w.process_name.lower() in processes
               or os.path.splitext(w.process_name.lower())[0] == stem]
    if entry is _EXPLORER:
        matched = [w for w in matched if w.class_name.lower() == "cabinetwclass"]
    if not matched:
        matched = [w for w in windows if match_score(w, name) >= 1]
    if not matched:
        if ctx.desktop.apps.is_running(processes, name):
            raise ToolError(f"'{args['name']}' está em execução, mas sem janela aberta "
                            "(pode estar na bandeja, perto do relógio).")
        raise ToolError(f"'{args['name']}' não está aberto.")
    titles = ", ".join(f"'{label(w)}'" for w in matched[:4])
    if len(matched) > 4:
        titles += f" e mais {len(matched) - 4}"
    question = f"Fechar {args['name']}? Janelas: {titles}."
    return Prepared(dict(args, _handles=[w.handle for w in matched]), confirm=question,
                    spoken=f"Posso fechar {args['name']}?")


def _close_app(args: dict, ctx: ToolContext) -> ToolResult:
    manager = ctx.desktop.windows
    handles = [h for h in args["_handles"] if manager.exists(h)]
    if not handles:
        return ToolResult(True, f"{args['name']} já estava fechado.")
    for handle in handles:
        manager.close(handle)
    for _ in range(25):
        if not any(manager.exists(h) for h in handles):
            return ToolResult(True, f"Fechei {args['name']} ({len(handles)} janela(s)).")
        ctx.cancel.sleep(0.2)
    remaining = sum(manager.exists(h) for h in handles)
    raise ToolError(f"Pedi para fechar {args['name']}, mas {remaining} janela(s) continuam abertas "
                    "(talvez perguntando se deve salvar).")


def tools() -> list[Tool]:
    name = {"type": "string", "maxLength": 100, "description": "Nome do programa, ex.: 'bloco de notas'"}
    return [
        Tool("open_app", "Abre um programa instalado.", schema({"name": name}, ("name",)),
             _open_app, prepare=_prepare_open, once=True),
        Tool("close_app", "Fecha as janelas de um programa (pede confirmação).",
             schema({"name": name}, ("name",)), _close_app, prepare=_prepare_close, once=True),
    ]
