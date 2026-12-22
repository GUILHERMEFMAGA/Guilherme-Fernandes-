"""Load ``config/settings.yaml`` on top of built-in defaults."""
from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).resolve().parents[1]
SETTINGS_PATH = ROOT_DIR / "config" / "settings.yaml"


class ConfigError(Exception):
    """settings.yaml is invalid. The message is user-facing (Portuguese)."""


@dataclass
class LLMConfig:
    model: str = "auto"
    model_low_ram: str = "qwen3.5:4b"
    model_high_ram: str = "qwen3.5:9b"
    ram_threshold_gb: float = 15.0
    host: str = "http://127.0.0.1:11434"
    num_ctx: int = 8192
    temperature: float = 0.2
    think: bool = False
    keep_alive: str = "30m"
    timeout_seconds: int = 300


@dataclass
class AgentConfig:
    max_steps: int = 8
    history_turns: int = 4


@dataclass
class VoiceConfig:
    enabled: bool = True
    speak_replies: bool = True
    stt_model: str = "small"
    wake_model: str = "base"  # faster model that waits for the wake word and hears yes/no
    language: str = "pt"
    tts_voice: str = "pt_BR-faber-medium"
    wake_enabled: bool = True
    wake_word: str = "jarvis"
    listen_seconds_after_wake: float = 6.0
    silence_seconds: float = 0.8
    max_utterance_seconds: float = 15.0
    min_rms: float = 250.0
    input_device: int | str | None = None
    output_device: int | str | None = None


@dataclass
class SafetyConfig:
    confirm_timeout_seconds: int = 60


@dataclass
class FilesConfig:
    default_new_folder: str = "Desktop"
    search_depth: int = 4


@dataclass
class Config:
    llm: LLMConfig = field(default_factory=LLMConfig)
    agent: AgentConfig = field(default_factory=AgentConfig)
    voice: VoiceConfig = field(default_factory=VoiceConfig)
    safety: SafetyConfig = field(default_factory=SafetyConfig)
    files: FilesConfig = field(default_factory=FilesConfig)
    root_dir: Path = ROOT_DIR

    @property
    def data_dir(self) -> Path:
        return self.root_dir / "data"

    @property
    def models_dir(self) -> Path:
        return self.root_dir / "models"

    @property
    def logs_dir(self) -> Path:
        return self.root_dir / "logs"

    @property
    def whisper_dir(self) -> Path:
        return self.models_dir / f"whisper-{self.voice.stt_model}"

    @property
    def piper_model_path(self) -> Path:
        return self.models_dir / "piper" / f"{self.voice.tts_voice}.onnx"


_SECTIONS = ("llm", "agent", "voice", "safety", "files")


def _coerce(section: str, name: str, value: Any, default: Any) -> Any:
    label = f"{section}.{name}"
    if default is None or name in ("input_device", "output_device"):
        if value is None or isinstance(value, (int, str)):
            return value
        raise ConfigError(f"settings.yaml: '{label}' deve ser um número, um nome ou null.")
    if isinstance(default, bool):
        if isinstance(value, bool):
            return value
        raise ConfigError(f"settings.yaml: '{label}' deve ser true ou false.")
    if isinstance(default, int):
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        raise ConfigError(f"settings.yaml: '{label}' deve ser um número inteiro.")
    if isinstance(default, float):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
        raise ConfigError(f"settings.yaml: '{label}' deve ser um número.")
    if isinstance(default, str):
        if isinstance(value, (str, int, float)):
            return str(value)
        raise ConfigError(f"settings.yaml: '{label}' deve ser um texto.")
    return value


def load_config(path: Path | None = None, environ: dict[str, str] | None = None) -> Config:
    """Read settings, ignoring (but logging) unknown keys and validating types."""
    path = Path(path) if path else SETTINGS_PATH
    env = os.environ if environ is None else environ
    data: Any = {}
    if path.exists():
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
        except (yaml.YAMLError, UnicodeDecodeError) as exc:
            raise ConfigError(f"Não consegui ler {path.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError("settings.yaml precisa ter seções como 'llm:' e 'voice:'.")

    config = Config()
    for section_name, values in data.items():
        if section_name not in _SECTIONS:
            log.warning("settings.yaml: seção desconhecida ignorada: %s", section_name)
            continue
        if values is None:
            continue
        if not isinstance(values, dict):
            raise ConfigError(f"settings.yaml: a seção '{section_name}' está mal formatada.")
        section = getattr(config, section_name)
        known = {f.name: f for f in fields(section)}
        for name, value in values.items():
            if name not in known:
                log.warning("settings.yaml: chave desconhecida ignorada: %s.%s", section_name, name)
                continue
            setattr(section, name, _coerce(section_name, name, value, getattr(section, name)))

    # Environment override, handy for tests and troubleshooting.
    if env.get("JARVIS_MODEL"):
        config.llm.model = env["JARVIS_MODEL"]

    if not 1 <= config.agent.max_steps <= 8:
        raise ConfigError("settings.yaml: 'agent.max_steps' deve ficar entre 1 e 8.")
    if config.llm.num_ctx < 2048:
        raise ConfigError("settings.yaml: 'llm.num_ctx' deve ser pelo menos 2048.")
    return config


def total_ram_bytes() -> int:
    import psutil

    return psutil.virtual_memory().total


def resolve_model(llm: LLMConfig, ram_bytes: int | None = None) -> str:
    """"auto" picks the bigger model on machines with 16 GB of RAM or more."""
    if llm.model and llm.model.strip().lower() != "auto":
        return llm.model.strip()
    ram = total_ram_bytes() if ram_bytes is None else ram_bytes
    gib = ram / 1024**3
    return llm.model_high_ram if gib >= llm.ram_threshold_gb else llm.model_low_ram


def ascii_safe_path(path: str | Path) -> str:
    """Return the 8.3 short form of a non-ASCII Windows path.

    espeak-ng and CTranslate2 use narrow (ANSI) file APIs, which break for user
    folders such as ``C:\\Users\\João``. Elsewhere the path is returned as is.
    """
    text = str(path)
    if sys.platform != "win32" or text.isascii():
        return text
    import ctypes

    get_short = ctypes.windll.kernel32.GetShortPathNameW
    size = get_short(text, None, 0)
    if not size:
        return text
    buffer = ctypes.create_unicode_buffer(size)
    if not get_short(text, buffer, size):
        return text
    return buffer.value if buffer.value.isascii() else text
