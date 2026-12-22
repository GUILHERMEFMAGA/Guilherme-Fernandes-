"""The controller (threads, confirmations, stop) and the command line entry points."""
from __future__ import annotations

import builtins
import threading
import time

import main
from hands.desktop import Desktop
from tests.conftest import ScriptedLLM, call, say


def wait_for(condition, timeout=3):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


def asks_in_background(env):
    """Use the real confirmation handler (not the scripted one from the fixtures)."""
    env.assistant.confirmer.handler = env.assistant._ask
    env.assistant.start()


def replies(env):
    return [payload["text"] for kind, payload in env.events if kind == "reply"]


def test_confirm_by_typing_or_speaking_yes(env):
    target = env.desktop_dir / "teste.txt"
    target.write_text("x", encoding="utf-8")
    asks_in_background(env)
    env.llm.push(call("delete_file", path="teste.txt"), say("Apaguei para a Lixeira."))
    env.assistant.submit("apaga teste.txt")
    wait_for(lambda: env.assistant.confirmer.pending is not None)
    env.assistant.submit("o que?", source="voice")  # not an answer: keep waiting
    assert target.exists()
    env.assistant.submit("sim", source="voice")
    wait_for(lambda: replies(env))
    assert not target.exists() and replies(env) == ["Apaguei para a Lixeira."]
    assert any(kind == "confirm" for kind, _ in env.events)
    env.assistant.shutdown()


def test_stop_while_waiting_for_confirmation(env):
    target = env.desktop_dir / "teste.txt"
    target.write_text("x", encoding="utf-8")
    asks_in_background(env)
    env.llm.push(call("delete_file", path="teste.txt"))
    env.assistant.submit("apaga teste.txt")
    wait_for(lambda: env.assistant.confirmer.pending is not None)
    env.assistant.stop()
    wait_for(lambda: replies(env))
    assert target.exists() and replies(env)[0].startswith("Parei")
    env.assistant.shutdown()


def test_requests_wait_for_the_warm_up(env):
    ready = threading.Event()

    def slow_model(messages, cancel):
        ready.wait(3)
        return say("")

    env.llm.push(slow_model, say("Pronto para ajudar."))
    env.assistant.run_in_background(env.assistant.brain.warm_up)
    env.assistant.start()
    wait_for(lambda: env.llm.calls)
    env.assistant.submit("oi")
    env.assistant.stop()  # drops queued requests, not the preparation of the model
    env.assistant.submit("oi de novo")
    time.sleep(0.2)
    assert len(env.llm.calls) == 1  # nothing is sent while warming up
    ready.set()
    wait_for(lambda: replies(env))
    assert replies(env) == ["Pronto para ajudar."] and len(env.llm.calls) == 2
    assert ("notice", {"text": "Na fila: oi de novo"}) in env.events
    env.assistant.shutdown()


def test_stop_word_cancels_and_clears_the_queue(env):
    def slow(messages, cancel):
        cancel.sleep(10)

    env.assistant.start()
    env.llm.push(slow)
    env.assistant.submit("demora")
    wait_for(lambda: env.assistant.state == "thinking")
    env.assistant.submit("segundo pedido")
    assert ("notice", {"text": "Na fila: segundo pedido"}) in env.events
    env.assistant.submit("para")
    wait_for(lambda: env.assistant.state == "idle")
    assert replies(env) == ["Parei tudo."] and not env.assistant.busy
    env.assistant.shutdown()


def test_speaker_reads_replies_and_questions(env):
    spoken = []

    class Speaker:
        def say(self, text):
            spoken.append(text)

        def stop(self):
            pass

    env.assistant.speaker = Speaker()
    original = env.assistant._ask
    env.assistant.confirmer.handler = lambda request: (original(request), request.resolve(False))
    (env.desktop_dir / "a.txt").write_text("x", encoding="utf-8")
    env.llm.push(call("delete_file", path="a.txt"))
    env.ask("apaga a.txt")
    assert spoken[0].startswith("Mandar o arquivo a.txt") and spoken[0].endswith("Diga sim ou não.")
    assert spoken[-1] == "Ok, cancelado. Não fiz nada."


def test_text_mode_end_to_end(env, monkeypatch, capsys):
    target = env.desktop_dir / "teste.txt"
    target.write_text("x", encoding="utf-8")
    env.llm.push(call("get_system_info"), say("80% de bateria."),
                 call("delete_file", path="teste.txt"), say("Pronto, foi para a Lixeira."))
    typed = iter(["quanto de bateria?", "apaga teste.txt", "s", "sair"])
    monkeypatch.setattr(builtins, "input", lambda prompt="": next(typed))
    monkeypatch.setattr("core.hotkeys.start_hotkeys", lambda *args: None)
    assert main.run_text(env.config, assistant=env.assistant) == 0
    output = capsys.readouterr().out
    assert "JARVIS: 80% de bateria." in output and "> delete_file(path='teste.txt')" in output
    assert not target.exists()


def test_build_wires_everything(env, tmp_path):
    env.llm.push(say("Olá!"))
    assistant = main.build(env.config, llm=env.llm, paths=env.paths, memory=env.memory,
                           desktop=Desktop(env.windows, env.keyboard, env.apps, env.system, env.shell, env.web))
    assert assistant.handle_text("oi").reply == "Olá!"


def test_warm_up_reports_errors(env):
    class Llm:
        def preload(self):
            raise main.LLMError("sem memória")

    assert main.warm_up(Llm(), env.assistant) == "sem memória"


def test_llm_problem_messages():
    class Offline:
        model = "qwen3.5:4b"

        def ensure_server(self):
            return False

    class NoModel(Offline):
        def ensure_server(self):
            return True

        def has_model(self):
            return False

    assert "Ollama não está em execução" in main.llm_problem(Offline())
    assert "ollama pull qwen3.5:4b" in main.llm_problem(NoModel())


def test_check_reports_what_is_missing(env, monkeypatch, capsys):
    monkeypatch.setattr(main, "make_llm", lambda config: ScriptedLLM())
    monkeypatch.setattr(main, "llm_problem", lambda llm: "O Ollama não está em execução.")
    assert main.run_check(env.config) == 1
    output = capsys.readouterr().out
    assert "[FALHA] modelo" in output and "[OK] biblioteca faster_whisper" in output


def test_voice_controller_without_models(env):
    posted = []
    controller = main.VoiceController(env.config, env.assistant, lambda kind, payload: posted.append((kind, payload)))
    controller.start_speaker()
    controller.start_listener()
    controller.talk()
    controller.close()
    texts = " ".join(p.get("text", "") for _, p in posted)
    assert "Rode o setup.bat" in texts and "Voz indisponível" in texts
    assert env.assistant.speaker is None
