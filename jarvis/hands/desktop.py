"""Bundle of the operating system services used by the tools (replaced by fakes in tests)."""
from __future__ import annotations

import ntpath
import os
import sys
from dataclasses import dataclass
from typing import Any

from core.safety import PathPolicy, windows_protected_roots


@dataclass
class Desktop:
    windows: Any
    keyboard: Any
    apps: Any
    system: Any
    shell: Any
    web: Any


def create_windows_desktop() -> Desktop:
    if sys.platform != "win32":
        raise RuntimeError("O JARVIS controla apenas o Windows 10 ou 11.")
    from hands.apps import WindowsAppCatalog
    from hands.files import WindowsShell
    from hands.input import Win32Keyboard
    from hands.system import Win32System
    from hands.web import WebFetcher
    from hands.windows import Win32WindowManager

    return Desktop(Win32WindowManager(), Win32Keyboard(), WindowsAppCatalog(), Win32System(),
                   WindowsShell(), WebFetcher())


def create_path_policy(app_dir: str) -> PathPolicy:
    from hands.files import windows_drives, windows_is_fixed_drive, windows_known_folders

    home = os.path.expanduser("~")
    protected = windows_protected_roots(dict(os.environ), windows_drives(), app_dir, home)
    return PathPolicy(home, windows_known_folders(), protected, ntpath, windows_is_fixed_drive)
