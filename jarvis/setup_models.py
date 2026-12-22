"""Segunda etapa do setup.bat: Ollama, modelo de linguagem e modelos de voz."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import urllib.request
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("HF_HUB_VERBOSITY", "error")  # no token is needed; hide that warning
warnings.filterwarnings("ignore", message=".*local_dir_use_symlinks.*")

from core.config import ConfigError, load_config, resolve_model  # noqa: E402
from core.llm import LLMError, OllamaClient, find_ollama  # noqa: E402

VCREDIST = ("Instale o 'Microsoft Visual C++ Redistributable' (winget install -e --id "
            "Microsoft.VCRedist.2015+.x64 ou https://aka.ms/vs/17/release/vc_redist.x64.exe).")
_WHISPER_FILES = ("config.json", "model.bin", "tokenizer.json")


class SetupError(Exception):
    """A step failed; the message says how to fix it."""


def say(message: str) -> None:
    print(message, flush=True)


def check_native_libraries() -> None:
    for name in ("ctranslate2", "onnxruntime", "av"):
        try:
            __import__(name)
        except (ImportError, OSError) as exc:
            raise SetupError(f"A biblioteca {name} não carregou ({exc}). {VCREDIST}") from exc


def ensure_ollama(ask=input) -> str:
    executable = find_ollama()
    if executable:
        return executable
    say("O Ollama não está instalado. É o programa que roda o modelo de linguagem (grátis, no seu PC).")
    if shutil.which("winget"):
        try:
            answer = ask("Instalar o Ollama agora com o winget? [s/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower().startswith("s"):
            subprocess.run(["winget", "install", "-e", "--id", "Ollama.Ollama"], check=False)
            executable = find_ollama()
            if executable:
                return executable
    raise SetupError("Instale o Ollama em https://ollama.com/download/windows e rode o setup.bat de novo.")


def pull_model(config, executable: str) -> None:
    llm = OllamaClient(config.llm.host, resolve_model(config.llm))
    say(f"Verificando o Ollama e o modelo {llm.model}...")
    if not llm.ensure_server(executable):
        raise SetupError("Não consegui iniciar o Ollama. Abra o aplicativo Ollama e rode o setup.bat de novo.")
    if llm.has_model():
        say(f"  Modelo {llm.model} já instalado.")
        return
    say(f"  Baixando o modelo {llm.model} (alguns GB; pode demorar bastante)...")
    environment = dict(os.environ, OLLAMA_HOST=f"{llm.hostname}:{llm.port}")
    result = subprocess.run([executable, "pull", llm.model], env=environment, check=False)
    if result.returncode != 0 or not llm.has_model():
        raise SetupError(f"Não consegui baixar o modelo {llm.model}. Verifique a internet e o espaço em disco. "
                         "Se o Ollama pedir uma versão mais nova, atualize-o e rode o setup.bat de novo.")


def whisper_complete(folder: Path) -> bool:
    return all((folder / name).is_file() for name in _WHISPER_FILES) and any(folder.glob("vocabulary.*"))


def download_whisper(config, size: str) -> None:
    target = config.models_dir / f"whisper-{size}"
    if whisper_complete(target):
        say(f"  Reconhecimento de voz '{size}' já instalado.")
        return
    say(f"  Baixando o reconhecimento de voz '{size}' (sem barra de progresso; aguarde)...")
    from faster_whisper.utils import download_model

    try:
        download_model(size, output_dir=str(target))
    except Exception as exc:
        raise SetupError(f"Falha ao baixar o modelo '{size}': {exc}") from exc
    if not whisper_complete(target):
        raise SetupError(f"O download do modelo '{size}' ficou incompleto. Rode o setup.bat de novo.")


def download_file(url: str, target: Path) -> None:
    """Download to a temporary file and only rename it when it is complete."""
    partial = target.with_name(target.name + ".part")
    try:
        with urllib.request.urlopen(url, timeout=60) as response, open(partial, "wb") as output:  # noqa: S310
            expected = int(response.headers.get("Content-Length") or 0)
            received = 0
            while chunk := response.read(1 << 20):
                output.write(chunk)
                received += len(chunk)
                if expected > 5_000_000:
                    print(f"\r    {received / 1e6:6.1f} de {expected / 1e6:.1f} MB", end="", flush=True)
        if expected > 5_000_000:
            print()
        if not received or (expected and received != expected):
            raise SetupError("O download foi interrompido.")
        os.replace(partial, target)
    except OSError as exc:
        raise SetupError(f"Falha no download ({exc}). Verifique a internet e rode o setup.bat de novo.") from exc
    finally:
        partial.unlink(missing_ok=True)


def download_piper(config) -> None:
    from piper.download_voices import URL_FORMAT, VOICE_PATTERN

    voice = config.voice.tts_voice
    match = VOICE_PATTERN.match(voice)
    if not match:
        raise SetupError(f"Nome de voz inválido no settings.yaml: {voice}")
    fields = {"lang_family": match["lang_family"], "lang_code": f"{match['lang_family']}_{match['lang_region']}",
              "voice_name": match["voice_name"], "voice_quality": match["voice_quality"]}
    folder = config.piper_model_path.parent
    folder.mkdir(parents=True, exist_ok=True)
    for extension in (".onnx.json", ".onnx"):
        target = folder / f"{voice}{extension}"
        if target.is_file() and target.stat().st_size:
            say(f"  {target.name} já instalado.")
            continue
        say(f"  Baixando {target.name}...")
        download_file(URL_FORMAT.format(extension=extension, **fields), target)


def main() -> int:
    try:
        config = load_config()
        check_native_libraries()
        say("\n[1/3] Modelo de linguagem (Ollama)")
        pull_model(config, ensure_ollama())
        say("\n[2/3] Reconhecimento de voz (faster-whisper)")
        config.models_dir.mkdir(parents=True, exist_ok=True)
        for size in dict.fromkeys((config.voice.stt_model, config.voice.wake_model)):
            download_whisper(config, size)
        say("\n[3/3] Voz do JARVIS (Piper)")
        download_piper(config)
    except (SetupError, ConfigError, LLMError) as exc:
        say(f"\nERRO: {exc}")
        return 1
    except KeyboardInterrupt:
        say("\nInstalação interrompida. Rode o setup.bat de novo para continuar.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
