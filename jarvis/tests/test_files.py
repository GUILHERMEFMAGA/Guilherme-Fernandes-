"""File tools against a temporary user folder; the Recycle Bin is a fake."""
from __future__ import annotations

from core.cancel import CancelToken
from core.tools import Session, ToolContext


def run(env, tool, /, approve=False, tainted=False, **args):
    """Validate and execute one tool call exactly as the agent loop does."""
    env.answers = [approve]
    clean, error = env.registry.check(tool, args)
    assert error is None, error
    context = ToolContext(env.config, env.assistant.brain.context_factory(CancelToken()).desktop, env.paths,
                          env.timers, CancelToken(),
                          confirm=lambda q, s=None: env.assistant.confirmer.ask(q, s), session=Session(),
                          tainted=tainted)
    return env.registry.execute(tool, clean, context)


def test_create_read_and_append(env):
    created = run(env, "create_file", path="notas.txt", content="leite")
    path = env.desktop_dir / "notas.txt"
    assert created.ok and path.read_text(encoding="utf-8") == "leite"
    assert run(env, "append_to_file", path="notas.txt", content="pão").ok
    assert path.read_text(encoding="utf-8") == "leite\npão"
    read = run(env, "read_file", path="notas.txt")
    assert read.ok and read.untrusted and read.data["text"] == "leite\npão"


def test_folder_aliases_and_new_folders(env):
    assert run(env, "create_folder", path="Documentos\\Projetos").ok
    assert (env.documents / "Projetos").is_dir()
    assert run(env, "create_file", path="Documentos/Projetos/a.txt", content="x").ok
    assert (env.documents / "Projetos" / "a.txt").exists()


def test_overwrite_needs_confirmation_and_keeps_a_copy(env):
    path = env.desktop_dir / "a.txt"
    path.write_text("antigo", encoding="utf-8")
    denied = run(env, "create_file", approve=False, path="a.txt", content="novo")
    assert denied.denied and path.read_text(encoding="utf-8") == "antigo"
    assert run(env, "create_file", approve=True, path="a.txt", content="novo").ok
    assert path.read_text(encoding="utf-8") == "novo"
    assert env.shell.recycled == [str(path)]  # the old version went to the Recycle Bin


def test_rename_keeps_the_extension(env):
    (env.documents / "relatorio.txt").write_text("x", encoding="utf-8")
    result = run(env, "rename_file", path="relatorio.txt", new_name="final")
    assert result.ok and (env.documents / "final.txt").exists()


def test_rename_onto_existing_file_asks(env):
    (env.desktop_dir / "a.txt").write_text("A", encoding="utf-8")
    (env.desktop_dir / "b.txt").write_text("B", encoding="utf-8")
    assert run(env, "rename_file", path="a.txt", new_name="b.txt").denied
    assert (env.desktop_dir / "b.txt").read_text(encoding="utf-8") == "B"


def test_cannot_rename_to_a_program(env):
    (env.desktop_dir / "a.txt").write_text("del *", encoding="utf-8")
    result = run(env, "rename_file", path="a.txt", new_name="a.bat")
    assert not result.ok and (env.desktop_dir / "a.txt").exists()
    assert not run(env, "create_file", path="x.ps1", content="x").ok


def test_move_into_a_folder(env):
    (env.desktop_dir / "foto.png").write_bytes(b"123")
    result = run(env, "move_file", source="foto.png", destination="Imagens")
    assert result.ok and (env.home / "Pictures" / "foto.png").exists()


def test_move_to_unknown_folder_is_an_error(env):
    (env.desktop_dir / "a.txt").write_text("x", encoding="utf-8")
    result = run(env, "move_file", source="a.txt", destination="Antigos")
    assert not result.ok and "create_folder" in result.message


def test_delete_goes_to_the_recycle_bin(env):
    (env.documents / "velho.txt").write_text("x", encoding="utf-8")
    result = run(env, "delete_file", approve=True, path="velho.txt")
    assert result.ok and result.confirmation == "approved"
    assert env.shell.recycled == [str(env.documents / "velho.txt")]


def test_delete_refused_when_windows_would_not_recycle(env):
    (env.desktop_dir / "grande.iso").write_bytes(b"x")
    env.shell.problem = "é grande demais para a Lixeira"
    result = run(env, "delete_file", approve=True, path="grande.iso")
    assert not result.ok and (env.desktop_dir / "grande.iso").exists()
    assert env.questions == []


def test_cannot_delete_whole_user_folders_or_system(env):
    assert not run(env, "delete_file", approve=True, path="Desktop").ok
    (env.system_dir / "sys.txt").write_text("x", encoding="utf-8")
    assert not run(env, "delete_file", approve=True, path=str(env.system_dir / "sys.txt")).ok
    assert env.shell.recycled == []


def test_links_cannot_reach_protected_folders(env):
    (env.system_dir / "secret.txt").write_text("x", encoding="utf-8")
    (env.desktop_dir / "atalho").symlink_to(env.system_dir, target_is_directory=True)
    assert not run(env, "read_file", path=str(env.desktop_dir / "atalho" / "secret.txt")).ok


def test_ambiguous_names_ask_for_the_full_path(env):
    (env.desktop_dir / "a.txt").write_text("1", encoding="utf-8")
    (env.documents / "a.txt").write_text("2", encoding="utf-8")
    result = run(env, "delete_file", approve=True, path="a.txt")
    assert not result.ok and "Há mais de um" in result.message


def test_search_and_list(env):
    (env.documents / "trabalho").mkdir()
    (env.documents / "trabalho" / "Relatório Anual.docx").write_bytes(b"x")
    found = run(env, "search_files", query="relatorio anual")
    assert found.ok and "Relatório Anual.docx" in found.data["text"]
    listing = run(env, "list_folder", folder="Documentos")
    assert listing.ok and "trabalho [pasta]" in listing.data["text"]
    # names are found recursively even without the folder
    assert run(env, "read_file", path="Relatório Anual.docx").ok


def test_binary_files_are_not_read(env):
    (env.desktop_dir / "img.dat").write_bytes(b"\x00\x01\x02")
    result = run(env, "read_file", path="img.dat")
    assert not result.ok and "não é um arquivo de texto" in result.message


def test_open_file_only_for_safe_types(env):
    (env.desktop_dir / "a.pdf").write_bytes(b"%PDF")
    (env.desktop_dir / "b.exe").write_bytes(b"MZ")
    assert run(env, "open_file", path="a.pdf").ok
    assert not run(env, "open_file", path="b.exe").ok
    assert env.shell.started == [str(env.desktop_dir / "a.pdf")]


def test_tainted_requests_confirm_every_change(env):
    denied = run(env, "create_file", approve=False, tainted=True, path="x.txt", content="y")
    assert denied.denied and not (env.desktop_dir / "x.txt").exists()
    assert run(env, "read_file", tainted=True, path="x.txt").denied is False
