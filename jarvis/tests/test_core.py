"""Configuration, argument validation, memory and text helpers."""
from __future__ import annotations

import pytest

from core.config import ConfigError, LLMConfig, load_config, resolve_model
from core.memory import Memory
from core.text import is_stop_command, parse_yes_no
from core.tools import schema, validate_arguments


def test_default_settings_file_is_valid():
    config = load_config(environ={})
    assert config.llm.model == "auto" and config.voice.stt_model == "small"
    assert config.voice.tts_voice == "pt_BR-faber-medium" and config.agent.max_steps == 8


def test_model_by_ram():
    llm = LLMConfig()
    assert resolve_model(llm, 8 * 1024**3) == "qwen3.5:4b"
    assert resolve_model(llm, int(15.7 * 1024**3)) == "qwen3.5:9b"  # "16 GB" machines report a bit less
    llm.model = "llama3:8b"
    assert resolve_model(llm, 8 * 1024**3) == "llama3:8b"


def test_settings_override_and_validation(tmp_path):
    path = tmp_path / "settings.yaml"
    path.write_text("llm:\n  model: qwen3.5:9b\nvoice:\n  input_device: 2\n  nada: 1\n", encoding="utf-8-sig")
    config = load_config(path, environ={})
    assert config.llm.model == "qwen3.5:9b" and config.voice.input_device == 2
    for bad in ("agent:\n  max_steps: 20\n", "voice:\n  enabled: talvez\n", "llm: [1]\n", "a: [\n"):
        path.write_text(bad, encoding="utf-8")
        with pytest.raises(ConfigError):
            load_config(path, environ={})


def test_argument_validation():
    parameters = schema({"level": {"type": "integer", "maximum": 100},
                         "mode": {"type": "string", "enum": ["on", "off"]},
                         "ok": {"type": "boolean", "default": False}}, ("level",))
    assert validate_arguments(parameters, {"level": "50%", "mode": "ON"}) == {"level": 50, "mode": "on",
                                                                                "ok": False}
    assert validate_arguments(parameters, '{"level": 5, "ok": "sim"}') == {"level": 5, "ok": True}
    for bad in ({"level": "muito"}, {"level": 5, "extra": 1}, {}, {"level": 101}, "{", [1], {"level": True}):
        with pytest.raises(ValueError):
            validate_arguments(parameters, bad)


def test_memory_keeps_recent_turns(tmp_path):
    memory = Memory(tmp_path / "data" / "memory.db")
    for index in range(6):
        memory.add_turn(f"pedido {index}", "ok", [{"role": "user", "content": f"pedido {index}"}])
    def sent():
        return [m["content"] for m in memory.history_messages(2)]

    def add(index):
        memory.add_turn(f"pedido {index}", "ok", [{"role": "user", "content": f"pedido {index}"}])

    assert sent() == ["pedido 4", "pedido 5"]  # more than twice the size: cut back at once
    add(6)
    add(7)
    assert sent() == ["pedido 4", "pedido 5", "pedido 6", "pedido 7"]  # only grows at the end
    add(8)
    assert sent() == ["pedido 7", "pedido 8"]
    assert memory.history_messages(4, fits=lambda messages: len(messages) < 2) == [
        {"role": "user", "content": "pedido 8"}]  # too big: the older half goes
    memory.log_action("create_file", {"content": "x" * 1000}, True, "ok", "approved")
    assert len(memory.actions()[0]["args"]["content"]) == 201
    memory.clear_history()
    assert memory.history_messages(4) == []
    memory.close()


@pytest.mark.parametrize("text,expected", [("sim", True), ("Pode sim!", True), ("não", False),
                                           ("não, cancela", False), ("claro que não", False),
                                           ("talvez", None), ("abre o chrome agora por favor para mim", None)])
def test_yes_no(text, expected):
    assert parse_yes_no(text) is expected


def test_stop_commands():
    assert is_stop_command("Para!") and is_stop_command("pare tudo")
    assert not is_stop_command("para que serve isso?")
