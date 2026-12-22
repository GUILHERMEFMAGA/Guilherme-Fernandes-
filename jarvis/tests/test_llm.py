"""The Ollama client against a small fake server speaking the same protocol."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from core.cancel import CancelToken, Cancelled
from core.llm import LLMError, OllamaClient, ToolParseError


class Server(ThreadingHTTPServer):
    daemon_threads = True
    mode = "tools"
    requests: list = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/api/version":
            self._json(200, {"version": "0.40.25"})
        else:
            self._json(200, {"models": [{"name": "qwen3.5:4b"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(body)
        mode = self.server.mode
        if mode == "missing":
            return self._json(404, {"error": "model 'x' not found"})
        if mode == "memory":
            return self._json(500, {"error": "model requires more system memory than is available"})
        self.send_response(200)
        self.end_headers()
        if mode == "tools":
            chunks = [
                {"message": {"role": "assistant", "content": "", "tool_calls": [
                    {"function": {"name": "set_volume", "arguments": {"level": 30}}}]}, "done": False},
                {"message": {"role": "assistant", "content": ""}, "done": True, "prompt_eval_count": 3000,
                 "eval_count": 20},
            ]
        elif mode == "text":
            chunks = [{"message": {"content": "Ol"}, "done": False}, {"message": {"content": "á"}, "done": True}]
        elif mode == "parse-error":
            chunks = [{"error": "error parsing tool call: invalid character"}]
        elif mode == "truncated":
            chunks = [{"message": {"content": "Ol"}, "done": False}]
        else:  # "slow": the model takes a long time to start
            time.sleep(5)
            chunks = [{"message": {"content": "tarde"}, "done": True}]
        for chunk in chunks:
            self.wfile.write(json.dumps(chunk).encode() + b"\n")
            self.wfile.flush()


@pytest.fixture
def server():
    instance = Server(("127.0.0.1", 0), Handler)
    instance.requests = []
    threading.Thread(target=instance.serve_forever, daemon=True).start()
    yield instance
    instance.shutdown()
    instance.server_close()


def client(server, **options):
    return OllamaClient(f"http://127.0.0.1:{server.server_address[1]}", "qwen3.5:4b", **options)


def test_tool_call_from_an_early_chunk(server):
    response = client(server).chat([{"role": "user", "content": "x"}], tools=[{"type": "function"}])
    assert [(c.name, c.arguments) for c in response.tool_calls] == [("set_volume", {"level": 30})]
    assert response.metrics == {"prompt_eval_count": 3000, "eval_count": 20}
    sent = server.requests[0]
    assert sent["think"] is False and sent["stream"] is True and sent["tools"]
    assert sent["options"]["num_ctx"] == 8192 and "format" not in sent


def test_streamed_text(server):
    server.mode = "text"
    assert client(server).chat([]).content == "Olá"


def test_server_and_model_checks(server):
    llm = client(server)
    assert llm.is_running() and llm.has_model() and llm.ensure_server()
    assert not OllamaClient(f"127.0.0.1:{server.server_address[1]}", "outro:1b").has_model()


@pytest.mark.parametrize("mode,expected", [("missing", "não está instalado"), ("memory", "Memória insuficiente"),
                                           ("truncated", "antes do fim")])
def test_errors_in_portuguese(server, mode, expected):
    server.mode = mode
    with pytest.raises(LLMError, match=expected):
        client(server).chat([])


def test_unparseable_tool_call(server):
    server.mode = "parse-error"
    with pytest.raises(ToolParseError):
        client(server).chat([])


def test_cancel_returns_immediately(server):
    server.mode = "slow"
    token = CancelToken()
    threading.Timer(0.2, token.cancel).start()
    started = time.monotonic()
    with pytest.raises(Cancelled):
        client(server).chat([], cancel=token)
    assert time.monotonic() - started < 2


def test_ollama_not_running():
    with pytest.raises(LLMError, match="não está em execução"):
        OllamaClient("127.0.0.1:1", "x").chat([])
    assert not OllamaClient("127.0.0.1:1", "x").is_running()
