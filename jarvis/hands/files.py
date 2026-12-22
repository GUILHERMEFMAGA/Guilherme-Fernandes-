"""Search, create, read, move, rename and delete files.

Deleting and overwriting always go through the Recycle Bin, never a permanent removal.
"""
from __future__ import annotations

import ctypes
import fnmatch
import logging
import os
import re
import shutil
import sys
import time

from core.safety import SAFE_OPEN_EXTENSIONS, SafetyError, wrap_untrusted
from core.text import fold, truncate, words
from core.tools import Prepared, Tool, ToolContext, ToolError, ToolResult, schema
from hands.windows import match_score, wait_for_new_window

log = logging.getLogger(__name__)

FOLDER_ALIASES = {
    "desktop": "desktop", "area de trabalho": "desktop",
    "documents": "documents", "documentos": "documents", "meus documentos": "documents",
    "downloads": "downloads", "transferencias": "downloads",
    "pictures": "pictures", "imagens": "pictures", "fotos": "pictures", "minhas imagens": "pictures",
    "music": "music", "musicas": "music", "minhas musicas": "music",
    "videos": "videos", "meus videos": "videos",
}
_SEARCH_ORDER = ("desktop", "documents", "downloads", "pictures", "music", "videos")
_SEARCH_SECONDS = 8.0
_MAX_READ_BYTES = 200_000
_MAX_CONTENT = 4000
OPEN_TIMEOUT = 8.0

_KNOWN_FOLDER_GUIDS = {
    "desktop": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
    "documents": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
    "downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
    "pictures": "{33E28130-4E1E-4676-835A-98395C3BC3BB}",
    "music": "{4BD8D571-6D19-48D3-BE97-422220080E43}",
    "videos": "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}",
}


class AmbiguousError(ToolError):
    """Several files match what was asked."""


# ------------------------------------------------------------------------ Windows specifics
def windows_known_folders() -> dict[str, str]:
    """Real locations (Desktop and Documents are often redirected to OneDrive)."""
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8)]

    shell32, ole32 = ctypes.windll.shell32, ctypes.windll.ole32
    shell32.SHGetKnownFolderPath.argtypes = [ctypes.POINTER(GUID), wintypes.DWORD, wintypes.HANDLE,
                                             ctypes.POINTER(ctypes.c_void_p)]
    folders: dict[str, str] = {}
    home = os.path.expanduser("~")
    for key, text in _KNOWN_FOLDER_GUIDS.items():
        guid, pointer = GUID(), ctypes.c_void_p()
        ole32.CLSIDFromString(text, ctypes.byref(guid))
        if shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(pointer)) == 0:
            folders[key] = ctypes.wstring_at(pointer)
            ole32.CoTaskMemFree(pointer)
        else:
            folders[key] = os.path.join(home, key.capitalize())
    return folders


def windows_drives() -> list[str]:
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    return [f"{chr(65 + i)}:\\" for i in range(26) if mask >> i & 1]


def windows_is_fixed_drive(path: str) -> bool:
    drive = os.path.splitdrive(path)[0]
    return bool(drive) and ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") == 3


def _tree_size(path: str, limit_entries: int = 50_000) -> tuple[int, int]:
    """(bytes, number of files) of a file or folder; stops after ``limit_entries``."""
    if not os.path.isdir(path):
        return os.path.getsize(path), 1
    total = count = 0
    for folder, _, names in os.walk(path):
        for name in names:
            try:
                total += os.path.getsize(os.path.join(folder, name))
            except OSError:
                pass
            count += 1
            if count >= limit_entries:
                return total, count
    return total, count


def windows_recycle_problem(path: str) -> str | None:
    """Why Windows would delete ``path`` permanently instead of moving it to the Recycle Bin."""
    import winreg

    def read(hive, key: str, name: str):
        try:
            with winreg.OpenKey(hive, key) as handle:
                return winreg.QueryValueEx(handle, name)[0]
        except OSError:
            return None

    current_version = r"Software\Microsoft\Windows\CurrentVersion"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        if read(hive, current_version + r"\Policies\Explorer", "NoRecycleFiles") == 1:
            return "a Lixeira está desativada por uma política do Windows"
    bucket = current_version + r"\Explorer\BitBucket"
    nuke = read(winreg.HKEY_CURRENT_USER, bucket, "NukeOnDelete")
    capacity_mb = None
    volume = ctypes.create_unicode_buffer(64)
    root = os.path.splitdrive(path)[0] + "\\"
    if ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(root, volume, 64):
        match = re.search(r"\{[0-9a-fA-F-]+\}", volume.value)
        if match:
            key = bucket + "\\Volume\\" + match.group(0)
            nuke = nuke or read(winreg.HKEY_CURRENT_USER, key, "NukeOnDelete")
            capacity_mb = read(winreg.HKEY_CURRENT_USER, key, "MaxCapacity")
    if nuke == 1:
        return "a Lixeira está desativada neste disco"
    limit = capacity_mb * 1024 * 1024 if capacity_mb else 2 * 1024**3
    if _tree_size(path)[0] > limit:
        return "é grande demais para a Lixeira e seria apagado para sempre"
    return None


class WindowsShell:
    """Opening things with the default program and moving files to the Recycle Bin."""

    def start(self, target: str) -> None:
        os.startfile(target)  # noqa: S606 - validated by the caller

    def open_url(self, url: str) -> None:
        os.startfile(url)  # noqa: S606 - validated http(s) URL

    def recycle(self, path: str) -> None:
        from send2trash import send2trash

        send2trash(path)

    def recycle_problem(self, path: str) -> str | None:
        return windows_recycle_problem(path) if sys.platform == "win32" else None


# -------------------------------------------------------------------------- path resolution
def _split(raw: str) -> list[str]:
    return [part for part in re.split(r"[\\/]+", raw) if part not in ("", ".")]


def _alias_path(ctx: ToolContext, raw: str) -> str | None:
    """"Documentos\\x.txt" or "~/x.txt" -> absolute path."""
    parts = _split(raw)
    if not parts or ctx.paths.flavour.isabs(raw):
        return None
    if parts[0] == "~":
        return ctx.paths.flavour.join(ctx.paths.home, *parts[1:])
    key = FOLDER_ALIASES.get(fold(parts[0]))
    if key and key in ctx.paths.known_folders:
        return ctx.paths.flavour.join(ctx.paths.known_folders[key], *parts[1:])
    return None


def _search_bases(ctx: ToolContext) -> list[str]:
    bases = [ctx.paths.known_folders[key] for key in _SEARCH_ORDER if key in ctx.paths.known_folders]
    return list(dict.fromkeys(bases))


def _is_skipped(ctx: ToolContext, entry: os.DirEntry) -> bool:
    name = entry.name
    if name.startswith((".", "$")) or name.lower() in ("appdata", "node_modules", "__pycache__"):
        return True
    return ctx.paths.protected_reason(entry.path) is not None


def _walk(ctx: ToolContext, bases: list[str], depth: int):
    """Yield (entry, level) breadth-first, within a time budget."""
    deadline = time.monotonic() + _SEARCH_SECONDS
    seen: set[str] = set()
    queue = [(base, 0) for base in bases]
    while queue:
        folder, level = queue.pop(0)
        ctx.cancel.raise_if_cancelled()
        if time.monotonic() > deadline:
            return
        key = os.path.normcase(folder)
        if key in seen:
            continue
        seen.add(key)
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if _is_skipped(ctx, entry):
                        continue
                    yield entry, level
                    if level < depth and entry.is_dir(follow_symlinks=False):
                        queue.append((entry.path, level + 1))
        except OSError:
            continue


def _search_by_name(ctx: ToolContext, name: str) -> list[str]:
    """Exact name in the usual folders, then anywhere below them, then without extension."""
    flavour = ctx.paths.flavour
    bases = _search_bases(ctx) + [ctx.paths.home]
    direct = [flavour.join(base, name) for base in bases if os.path.exists(flavour.join(base, name))]
    if direct:
        return list(dict.fromkeys(direct))
    wanted = name.casefold()
    exact: list[str] = []
    stems: list[str] = []
    for entry, _ in _walk(ctx, _search_bases(ctx), ctx.config.files.search_depth):
        folded = entry.name.casefold()
        if folded == wanted:
            exact.append(entry.path)
        elif os.path.splitext(folded)[0] == wanted:
            stems.append(entry.path)
        if len(exact) >= 10:
            break
    return exact or stems[:10]


def find_existing(ctx: ToolContext, raw: str) -> str:
    """Resolve what the model asked for to exactly one existing path."""
    text = (raw or "").strip().strip('"').strip()
    if not text:
        raise ToolError("Informe o nome ou o caminho do arquivo.")
    candidate = _alias_path(ctx, text) or (text if ctx.paths.flavour.isabs(text) else None)
    if candidate is None and len(_split(text)) > 1:
        relative = [ctx.paths.flavour.join(base, *_split(text)) for base in _search_bases(ctx)]
        candidate = next((path for path in relative if os.path.exists(path)), None)
        if candidate is None:
            raise ToolError(f"Não encontrei '{text}'.")
    if candidate is not None:
        if not os.path.exists(candidate):
            raise ToolError(f"Não encontrei '{candidate}'.")
        return ctx.paths.normalize(candidate)
    matches = _search_by_name(ctx, text)
    if not matches:
        raise ToolError(f"Não encontrei '{text}' nas suas pastas.")
    if len(matches) > 1:
        listing = "; ".join(matches[:5])
        raise AmbiguousError(f"Há mais de um '{text}': {listing}. Informe o caminho completo.")
    return ctx.paths.normalize(matches[0])


def new_path(ctx: ToolContext, raw: str) -> str:
    """Where to create something that may not exist yet."""
    text = (raw or "").strip().strip('"').strip()
    if not text:
        raise ToolError("Informe o nome do arquivo.")
    candidate = _alias_path(ctx, text) or (text if ctx.paths.flavour.isabs(text) else None)
    if candidate is None:
        parts = _split(text)
        if len(parts) > 1:
            existing = next((base for base in _search_bases(ctx)
                             if os.path.isdir(ctx.paths.flavour.join(base, parts[0]))), None)
            candidate = ctx.paths.flavour.join(existing, *parts) if existing else None
        if candidate is None:
            folder = ctx.config.files.default_new_folder
            base = _alias_path(ctx, folder) or ctx.paths.flavour.join(ctx.paths.home, folder)
            candidate = ctx.paths.flavour.join(base, *parts)
    return ctx.paths.normalize(candidate)


def _folder(ctx: ToolContext, raw: str) -> str:
    text = (raw or "").strip().strip('"')
    if fold(text) in ("", "~", "usuario", "pasta do usuario", "home"):
        return ctx.paths.home
    path = _alias_path(ctx, text) or (text if ctx.paths.flavour.isabs(text) else None)
    if path is None:
        matches = [p for p in _search_by_name(ctx, text) if os.path.isdir(p)]
        if not matches:
            raise ToolError(f"Não encontrei a pasta '{text}'.")
        path = matches[0]
    if not os.path.isdir(path):
        raise ToolError(f"'{path}' não é uma pasta.")
    return ctx.paths.check_read(path)


def _name(path: str) -> str:
    return os.path.basename(path.rstrip("\\/")) or path


def _size_text(size: float) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "bytes" else f"{size:.1f} {unit}".replace(".", ",")
        size /= 1024
    return str(size)


def _recycle(ctx: ToolContext, path: str) -> None:
    """Move to the Recycle Bin, refusing when Windows would delete for good."""
    problem = ctx.desktop.shell.recycle_problem(path)
    if problem:
        raise SafetyError(f"Não apaguei '{_name(path)}': {problem}.")
    ctx.desktop.shell.recycle(path)
    if os.path.exists(path):
        raise ToolError(f"Não consegui mandar '{path}' para a Lixeira (arquivo em uso?).")


def _write(path: str, content: str, mode: str) -> None:
    try:
        with open(path, mode, encoding="utf-8") as handle:
            handle.write(content)
    except FileExistsError:
        raise ToolError(f"'{path}' apareceu agora há pouco; não sobrescrevi.") from None
    except OSError as exc:
        raise ToolError(f"Não consegui gravar '{path}': {exc.strerror or exc}.") from exc


# --------------------------------------------------------------------------------- tools
def _search_files(args: dict, ctx: ToolContext) -> ToolResult:
    query = args["query"].strip()
    bases = [_folder(ctx, args["folder"])] if args.get("folder") else _search_bases(ctx)
    pattern = fold(query) if any(c in query for c in "*?") else None
    wanted = words(query)
    if not pattern and not wanted:
        raise ToolError("Diga o que procurar.")
    found: list[str] = []
    total = 0
    for entry, _ in _walk(ctx, bases, ctx.config.files.search_depth):
        name = fold(entry.name)
        if fnmatch.fnmatch(name, pattern) if pattern else all(word in name for word in wanted):
            total += 1
            if len(found) < 30:
                found.append(entry.path + ("  [pasta]" if entry.is_dir() else ""))
    if not found:
        return ToolResult(True, f"Nenhum arquivo encontrado para '{query}'.")
    return ToolResult(True, f"Encontrei {total} item(ns) para '{query}'.",
                      {"text": wrap_untrusted("\n".join(found))})


def _list_folder(args: dict, ctx: ToolContext) -> ToolResult:
    folder = _folder(ctx, args["folder"])
    try:
        with os.scandir(folder) as scan:
            entries = sorted(scan, key=lambda e: (not e.is_dir(), e.name.casefold()))
    except OSError as exc:
        raise ToolError(f"Não consegui abrir a pasta: {exc.strerror or exc}.") from exc
    visible = [e for e in entries if not e.name.startswith((".", "$")) and e.name.lower() != "desktop.ini"]
    lines = [e.name + (" [pasta]" if e.is_dir() else "") for e in visible[:60]]
    more = " (mostrando 60)" if len(visible) > 60 else ""
    data = {"text": wrap_untrusted("\n".join(lines))} if lines else None
    return ToolResult(True, f"A pasta '{_name(folder)}' tem {len(visible)} item(ns){more}.", data)


def _read_file(args: dict, ctx: ToolContext) -> ToolResult:
    path = ctx.paths.check_read(find_existing(ctx, args["path"]))
    if os.path.isdir(path):
        raise ToolError(f"'{path}' é uma pasta; use list_folder.")
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as handle:
            raw = handle.read(_MAX_READ_BYTES)
    except OSError as exc:
        raise ToolError(f"Não consegui ler '{path}': {exc.strerror or exc}.") from exc
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        content = raw.decode("utf-16", "replace")
    elif b"\x00" in raw[:4096]:
        raise ToolError(f"'{_name(path)}' não é um arquivo de texto; posso abri-lo com open_file.")
    else:
        try:
            content = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            content = raw.decode("cp1252", "replace")
    content = content.replace("\r\n", "\n").replace("\r", "\n")
    if len(content) > _MAX_CONTENT or size > len(raw):
        content = content[:_MAX_CONTENT] + "\n[…arquivo cortado…]"
    return ToolResult(True, f"Li '{path}' ({_size_text(size)}).", {"text": content or "(vazio)"}, untrusted=True)


def _prepare_create(args: dict, ctx: ToolContext) -> Prepared:
    path = ctx.paths.check_modify(new_path(ctx, args["path"]))
    ctx.paths.check_write_extension(path)
    if os.path.isdir(path):
        raise ToolError(f"Já existe uma pasta chamada '{path}'.")
    exists = os.path.exists(path)
    question = f"'{path}' já existe. Substituir o conteúdo? (o atual vai para a Lixeira)" if exists else None
    return Prepared(dict(args, _path=path, _overwrite=exists), confirm=question,
                    spoken=f"{_name(path)} já existe. Posso substituir?")


def _create_file(args: dict, ctx: ToolContext) -> ToolResult:
    path, content = args["_path"], args.get("content", "")
    parent = os.path.dirname(path)
    try:
        os.makedirs(parent, exist_ok=True)
    except OSError as exc:
        raise ToolError(f"Não consegui criar a pasta '{parent}': {exc.strerror or exc}.") from exc
    if args["_overwrite"] and os.path.exists(path):
        _recycle(ctx, path)
    _write(path, content, "x")
    if not os.path.isfile(path):
        raise ToolError(f"O arquivo '{path}' não apareceu depois de criado.")
    return ToolResult(True, f"Criei '{path}' ({_size_text(os.path.getsize(path))}).")


def _prepare_folder(args: dict, ctx: ToolContext) -> Prepared:
    path = ctx.paths.check_modify(new_path(ctx, args["path"]))
    if os.path.exists(path):
        raise ToolError(f"'{path}' já existe.")
    return Prepared(dict(args, _path=path))


def _create_folder(args: dict, ctx: ToolContext) -> ToolResult:
    path = args["_path"]
    try:
        os.makedirs(path)
    except OSError as exc:
        raise ToolError(f"Não consegui criar a pasta: {exc.strerror or exc}.") from exc
    return ToolResult(True, f"Criei a pasta '{path}'.")


def _prepare_append(args: dict, ctx: ToolContext) -> Prepared:
    try:
        path = find_existing(ctx, args["path"])
    except AmbiguousError:
        raise
    except ToolError:
        path = new_path(ctx, args["path"])
    path = ctx.paths.check_modify(path)
    ctx.paths.check_write_extension(path)
    if os.path.isdir(path):
        raise ToolError(f"'{path}' é uma pasta.")
    return Prepared(dict(args, _path=path))


def _append_to_file(args: dict, ctx: ToolContext) -> ToolResult:
    path, content = args["_path"], args["content"]
    prefix = ""
    try:
        if os.path.exists(path) and os.path.getsize(path):
            with open(path, "rb") as handle:
                handle.seek(-1, os.SEEK_END)
                if handle.read(1) not in (b"\n", b"\r"):
                    prefix = "\n"
        os.makedirs(os.path.dirname(path), exist_ok=True)
    except OSError as exc:
        raise ToolError(f"Não consegui abrir '{path}': {exc.strerror or exc}.") from exc
    _write(path, prefix + content, "a")
    return ToolResult(True, f"Acrescentei o texto em '{path}'.")


def _check_destination(ctx: ToolContext, source: str, destination: str) -> Prepared:
    flavour = ctx.paths.flavour
    destination = ctx.paths.check_modify(destination)
    if source == destination:
        raise ToolError("A origem e o destino são iguais.")
    if os.path.isdir(source) and ctx.paths.within(destination, source) and not ctx.paths.same(source, destination):
        raise ToolError("Não dá para mover uma pasta para dentro dela mesma.")
    if flavour.splitext(source)[1].lower() != flavour.splitext(destination)[1].lower():
        ctx.paths.check_write_extension(destination)
    overwrite = os.path.exists(destination) and not ctx.paths.same(source, destination)
    if overwrite and (os.path.isdir(destination) or os.path.isdir(source)):
        raise ToolError(f"Já existe '{destination}'. Escolha outro nome.")
    question = (f"'{destination}' já existe. Substituir? (o atual vai para a Lixeira)" if overwrite else None)
    return Prepared({"_source": source, "_destination": destination, "_overwrite": overwrite},
                    confirm=question, spoken=f"{_name(destination)} já existe. Posso substituir?")


def _prepare_move(args: dict, ctx: ToolContext) -> Prepared:
    source = ctx.paths.check_modify(find_existing(ctx, args["source"]))
    text = args["destination"].strip().strip('"')
    folder = _alias_path(ctx, text) or (text if ctx.paths.flavour.isabs(text) else None)
    if folder is None:
        try:
            folder = _folder(ctx, text)
        except (SafetyError, AmbiguousError):
            raise
        except ToolError:
            if not ctx.paths.flavour.splitext(text)[1]:
                raise ToolError(f"A pasta '{text}' não existe. Crie-a com create_folder primeiro.") from None
            folder = ctx.paths.flavour.join(ctx.paths.flavour.dirname(source), text)
    destination = ctx.paths.normalize(folder)
    if os.path.isdir(destination):
        destination = ctx.paths.flavour.join(destination, _name(source))
    elif not os.path.isdir(ctx.paths.flavour.dirname(destination)):
        raise ToolError(f"A pasta '{ctx.paths.flavour.dirname(destination)}' não existe.")
    return _check_destination(ctx, source, destination)


def _prepare_rename(args: dict, ctx: ToolContext) -> Prepared:
    source = ctx.paths.check_modify(find_existing(ctx, args["path"]))
    name = ctx.paths.check_name(args["new_name"])
    extension = ctx.paths.flavour.splitext(source)[1]
    if os.path.isfile(source) and extension and not ctx.paths.flavour.splitext(name)[1]:
        name += extension  # "renomeie relatorio.txt para final" keeps .txt
    destination = ctx.paths.flavour.join(ctx.paths.flavour.dirname(source), name)
    return _check_destination(ctx, source, destination)


def _transfer(args: dict, ctx: ToolContext, verb: str) -> ToolResult:
    source, destination = args["_source"], args["_destination"]
    if not os.path.exists(source):
        raise ToolError(f"'{source}' não existe mais.")
    if os.path.exists(destination) and not ctx.paths.same(source, destination):
        if not args["_overwrite"]:
            raise ToolError(f"'{destination}' apareceu agora há pouco; não sobrescrevi.")
        _recycle(ctx, destination)
    try:
        shutil.move(source, destination)
    except (OSError, shutil.Error) as exc:
        raise ToolError(f"Não consegui: {getattr(exc, 'strerror', None) or exc}.") from exc
    if not os.path.exists(destination):
        raise ToolError("A operação não deu resultado.")
    return ToolResult(True, f"{verb} '{_name(source)}' para '{destination}'.")


def _move_file(args: dict, ctx: ToolContext) -> ToolResult:
    return _transfer(args, ctx, "Movi")


def _rename_file(args: dict, ctx: ToolContext) -> ToolResult:
    return _transfer(args, ctx, "Renomeei")


def _prepare_delete(args: dict, ctx: ToolContext) -> Prepared:
    path = ctx.paths.check_delete(find_existing(ctx, args["path"]))
    problem = ctx.desktop.shell.recycle_problem(path)
    if problem:
        raise SafetyError(f"Não apago '{_name(path)}': {problem}.")
    if os.path.isdir(path):
        size, count = _tree_size(path, 5000)
        what = f"a pasta '{path}' com {'mais de ' if count >= 5000 else ''}{count} arquivo(s)"
        spoken = f"Mandar a pasta {_name(path)}, com {count} arquivos, para a Lixeira?"
    else:
        what = f"'{path}' ({_size_text(os.path.getsize(path))})"
        spoken = f"Mandar o arquivo {_name(path)} para a Lixeira?"
    return Prepared(dict(args, _path=path), confirm=f"Mandar para a Lixeira {what}?", spoken=spoken)


def _delete_file(args: dict, ctx: ToolContext) -> ToolResult:
    path = args["_path"]
    if not os.path.exists(path):
        raise ToolError(f"'{path}' não existe mais.")
    _recycle(ctx, path)
    return ToolResult(True, f"Mandei '{path}' para a Lixeira.")


def _prepare_open(args: dict, ctx: ToolContext) -> Prepared:
    path = ctx.paths.check_read(find_existing(ctx, args["path"]))
    if not os.path.isdir(path):
        extension = ctx.paths.flavour.splitext(path)[1].lower()
        if extension not in SAFE_OPEN_EXTENSIONS:
            raise SafetyError(f"Não abro arquivos {extension or 'sem extensão'}: podem executar programas.")
    return Prepared(dict(args, _path=path))


def _open_file(args: dict, ctx: ToolContext) -> ToolResult:
    path = args["_path"]
    before = {w.handle for w in ctx.desktop.windows.list_windows()}
    try:
        ctx.desktop.shell.start(path)
    except OSError as exc:
        raise ToolError(f"Não consegui abrir '{path}': {exc.strerror or exc}.") from exc
    stem = os.path.splitext(_name(path))[0]
    window, matched = wait_for_new_window(
        ctx, before, lambda w: len(stem) >= 3 and match_score(w, stem) >= 1, timeout=OPEN_TIMEOUT)
    if window is not None and matched:
        ctx.session.turn_window = ctx.session.last_window = window.handle
        ctx.cancel.sleep(0.5)
        return ToolResult(True, f"Abri '{path}' (janela '{truncate(window.title, 60)}').")
    return ToolResult(True, f"Pedi ao Windows para abrir '{path}'.")


def tools() -> list[Tool]:
    path = {"type": "string", "maxLength": 500, "description": "Nome ou caminho, ex.: 'teste.txt' ou "
                                                             "'Documentos\\\\notas.txt'"}
    content = {"type": "string", "maxLength": 20000}
    return [
        Tool("search_files", "Procura arquivos e pastas pelo nome.",
             schema({"query": {"type": "string", "maxLength": 200},
                     "folder": {"type": "string", "maxLength": 500}}, ("query",)),
             _search_files, risk="read"),
        Tool("list_folder", "Lista o conteúdo de uma pasta.",
             schema({"folder": {"type": "string", "maxLength": 500}}, ("folder",)),
             _list_folder, risk="read"),
        Tool("read_file", "Lê um arquivo de texto.", schema({"path": path}, ("path",)),
             _read_file, risk="read"),
        Tool("create_file", "Cria um arquivo de texto (se existir, pede confirmação).",
             schema({"path": path, "content": content}, ("path",)),
             _create_file, prepare=_prepare_create, once=True),
        Tool("create_folder", "Cria uma pasta.", schema({"path": path}, ("path",)),
             _create_folder, prepare=_prepare_folder, once=True),
        Tool("append_to_file", "Acrescenta texto no fim de um arquivo de texto.",
             schema({"path": path, "content": content}, ("path", "content")),
             _append_to_file, prepare=_prepare_append, once=True),
        Tool("move_file", "Move um arquivo ou pasta para outra pasta.",
             schema({"source": path, "destination": path}, ("source", "destination")),
             _move_file, prepare=_prepare_move, once=True),
        Tool("rename_file", "Renomeia um arquivo ou pasta.",
             schema({"path": path, "new_name": {"type": "string", "maxLength": 200}}, ("path", "new_name")),
             _rename_file, prepare=_prepare_rename, once=True),
        Tool("delete_file", "Manda um arquivo ou pasta para a Lixeira (pede confirmação).",
             schema({"path": path}, ("path",)), _delete_file, risk="destructive",
             prepare=_prepare_delete, once=True),
        Tool("open_file", "Abre um arquivo ou pasta com o programa padrão.",
             schema({"path": path}, ("path",)), _open_file, prepare=_prepare_open, once=True),
    ]
