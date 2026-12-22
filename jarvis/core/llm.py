"""Minimal, cancellable client for the local Ollama server (standard library only)."""
from __future__ import annotations

import http.client
import json
import logging
import os
import queue
import shutil
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from core.cancel import CancelToken

log = logging.getLogger(__name__)

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}
_METRICS = ("prompt_eval_count", "prompt_eval_duration", "eval_count", "eval_duration", "load_duration",
            "total_duration")


class LLMError(Exception):
    """The local model could not answer. The message is user-facing (Portuguese)."""


class ToolParseError(LLMError):
    """Ollama could not parse a tool call produced by the model."""


@dataclass
class ToolCall:
    name: str
    arguments: Any = field(default_factory=dict)


@dataclass
class LLMResponse:
    content: str = ""
    thinking: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)  # token counts and durations (ns) from Ollama


def find_ollama() -> str | None:
    """Locate the Ollama executable, including the default Windows install folder."""
    found = shutil.which("ollama")
    if found:
        return found
    for variable, parts in (("LOCALAPPDATA", ("Programs", "Ollama")), ("ProgramFiles", ("Ollama",))):
        base = os.environ.get(variable)
        if base:
            candidate = Path(base, *parts, "ollama.exe")
            if candidate.exists():
                return str(candidate)
    return None


class OllamaClient:
    def __init__(
        self,
        host: str,
        model: str,
        *,
        num_ctx: int = 8192,
        temperature: float = 0.2,
        think: bool = False,
        keep_alive: str = "2h",
        timeout: float = 300,
        num_predict: int = 768,
    ) -> None:
        parts = urlsplit(host if "://" in host else f"http://{host}")
        hostname = parts.hostname or "127.0.0.1"
        self.hostname = "127.0.0.1" if hostname == "0.0.0.0" else hostname
        self.port = parts.port or 11434
        self.model = model
        self.num_ctx = num_ctx
        self.temperature = temperature
        self.think = think
        self.keep_alive = keep_alive
        self.timeout = timeout
        self.num_predict = num_predict

    # ------------------------------------------------------------------ server
    def _request_json(self, method: str, path: str, body: dict | None = None, timeout: float = 10) -> dict:
        connection = http.client.HTTPConnection(self.hostname, self.port, timeout=timeout)
        try:
            data = json.dumps(body).encode() if body is not None else None
            connection.request(method, path, body=data, headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            payload = response.read()
            if response.status != 200:
                raise self._http_error(response.status, payload)
            return json.loads(payload or b"{}")
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise LLMError(f"Ollama indisponível em {self.hostname}:{self.port} ({exc}).") from exc
        finally:
            connection.close()

    def is_running(self) -> bool:
        try:
            self._request_json("GET", "/api/version", timeout=3)
            return True
        except LLMError:
            return False

    def installed_models(self) -> list[str]:
        data = self._request_json("GET", "/api/tags", timeout=10)
        return [item.get("name", "") for item in data.get("models", [])]

    def has_model(self, name: str | None = None) -> bool:
        wanted = name or self.model
        if ":" not in wanted:
            wanted += ":latest"
        return wanted in self.installed_models()

    def preload(self) -> None:
        """Load the model into memory now, so the first request is not slow."""
        self._request_json("POST", "/api/chat", {"model": self.model, "messages": [], "stream": False,
                                                 "keep_alive": self.keep_alive,
                                                 "options": {"num_ctx": self.num_ctx}}, timeout=self.timeout)

    def unload(self) -> None:
        """Free the RAM used by the model."""
        self._request_json("POST", "/api/generate", {"model": self.model, "keep_alive": 0, "stream": False},
                           timeout=10)

    def ensure_server(self, ollama_exe: str | None = None, wait_seconds: float = 60) -> bool:
        """Start ``ollama serve`` (fixed arguments, never LLM input) if it is not running."""
        if self.is_running():
            return True
        executable = ollama_exe or find_ollama()
        if not executable or self.hostname not in _LOCAL_HOSTS:
            return False
        environment = dict(os.environ, OLLAMA_HOST=f"{self.hostname}:{self.port}")
        flags = 0
        if sys.platform == "win32":
            # no console window, and Ctrl+C in text mode must not kill the server
            flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            subprocess.Popen(  # noqa: S603 - fixed command line
                [executable, "serve"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=environment,
                creationflags=flags,
            )
        except OSError:
            log.exception("Could not start Ollama")
            return False
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            if self.is_running():
                return True
            time.sleep(0.5)
        return False

    # -------------------------------------------------------------------- chat
    def _http_error(self, status: int, payload: bytes) -> LLMError:
        try:
            message = json.loads(payload).get("error", "")
        except (ValueError, AttributeError):
            message = payload.decode("utf-8", "replace")[:300]
        return self._error_from_message(message, status)

    def _error_from_message(self, message: str, status: int = 0) -> LLMError:
        lowered = message.lower()
        if status == 404 or ("model" in lowered and "not found" in lowered):
            return LLMError(f"O modelo '{self.model}' não está instalado. Rode o setup.bat ou "
                            f"'ollama pull {self.model}'.")
        if "pars" in lowered and ("tool" in lowered or "function" in lowered):
            return ToolParseError(f"Chamada de ferramenta inválida: {message}")
        if "memory" in lowered:
            return LLMError("Memória insuficiente para o modelo. Feche outros programas ou use "
                            "um modelo menor no settings.yaml.")
        return LLMError(f"Erro do Ollama: {message or status}")

    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        cancel: CancelToken | None = None,
        num_predict: int | None = None,
    ) -> LLMResponse:
        """Stream one completion. Raises ``Cancelled`` as soon as ``cancel`` fires."""
        cancel = cancel or CancelToken()
        cancel.raise_if_cancelled()
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "think": self.think,
            "keep_alive": self.keep_alive,
            "options": {
                "num_ctx": self.num_ctx,
                "temperature": self.temperature,
                "num_predict": num_predict or self.num_predict,
            },
        }
        if tools:
            payload["tools"] = tools

        chunks: queue.Queue = queue.Queue()
        sockets: list[socket.socket] = []

        def abort() -> None:
            for sock in sockets:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        unsubscribe = cancel.on_cancel(abort)
        worker = threading.Thread(
            target=self._stream, args=(payload, cancel, sockets, chunks), daemon=True, name="ollama-chat"
        )
        worker.start()
        response = LLMResponse()
        try:
            while True:
                cancel.raise_if_cancelled()
                try:
                    kind, value = chunks.get(timeout=0.05)
                except queue.Empty:
                    continue
                if kind == "error":
                    cancel.raise_if_cancelled()
                    raise value
                if kind == "done":
                    return response
                message = value.get("message") or {}
                response.content += message.get("content") or ""
                response.thinking += message.get("thinking") or ""
                for call in message.get("tool_calls") or []:
                    function = call.get("function") or {}
                    response.tool_calls.append(ToolCall(function.get("name") or "", function.get("arguments")))
                if value.get("done"):
                    response.metrics = {key: value[key] for key in _METRICS if key in value}
        finally:
            unsubscribe()

    def _stream(self, payload: dict, cancel: CancelToken, sockets: list, chunks: queue.Queue) -> None:
        connection = http.client.HTTPConnection(self.hostname, self.port, timeout=self.timeout)
        try:
            connection.connect()
            sockets.append(connection.sock)
            if cancel.cancelled:
                return
            connection.request(
                "POST", "/api/chat", body=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}
            )
            response = connection.getresponse()
            if response.status != 200:
                raise self._http_error(response.status, response.read())
            finished = False
            for line in response:
                if cancel.cancelled:
                    return
                if not line.strip():
                    continue
                item = json.loads(line)
                if item.get("error"):
                    raise self._error_from_message(str(item["error"]))
                chunks.put(("chunk", item))
                if item.get("done"):
                    finished = True
                    break
            if not finished:
                raise LLMError("O Ollama encerrou a resposta antes do fim.")
            chunks.put(("done", None))
        except LLMError as exc:
            chunks.put(("error", exc))
        except ConnectionRefusedError:
            chunks.put(("error", LLMError("O Ollama não está em execução. Abra o Ollama e tente de novo.")))
        except (socket.timeout, TimeoutError):
            chunks.put(("error", LLMError("O modelo demorou demais para responder.")))
        except (OSError, http.client.HTTPException, ValueError) as exc:
            chunks.put(("error", LLMError(f"Falha na comunicação com o Ollama: {exc}")))
        except Exception as exc:  # never leave the caller waiting forever
            log.exception("Unexpected LLM streaming error")
            chunks.put(("error", LLMError(f"Erro inesperado ao falar com o modelo: {exc}")))
        finally:
            connection.close()
