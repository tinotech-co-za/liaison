"""Things a Windows laptop or an unusual setup does to a tool that edits other programs' config.

Each test names a way a real machine differs from a tidy Linux one: a path with a
space and backslashes, or text a careless truncation has broken. They run
everywhere by simulating the difference.
"""

import pytest

from liaison import setup
from liaison.schema import Entry


def test_a_windows_path_makes_valid_codex_toml(tmp_path, monkeypatch):
    tomllib = pytest.importorskip("tomllib")  # Python 3.11+ has the parser
    win = r"C:\Users\Example User\AppData\Local\Liaison\venv\Scripts\liaison-mcp.exe"
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(setup, "_tool", lambda name: win)
    step = setup._codex()
    assert step.state == "todo"
    step.apply()
    parsed = tomllib.loads((tmp_path / "config.toml").read_text(encoding="utf-8"))
    assert parsed["mcp_servers"]["liaison"]["command"] == win


def test_the_claude_hook_quotes_a_windows_path_with_a_space(monkeypatch):
    win = r"C:\Users\Example User\AppData\Local\Liaison\venv\Scripts\liaison.exe"
    monkeypatch.setattr(setup, "_tool", lambda name: win)
    monkeypatch.setattr(setup.sys, "platform", "win32")
    hook = setup._stop_hook_command()
    assert hook == '"C:/Users/Example User/AppData/Local/Liaison/venv/Scripts/liaison.exe" capture --quiet'


def test_a_lone_surrogate_in_a_note_is_replaced_not_fatal(tmp_path):
    from liaison.store import Store

    entry = Entry(workspace="proj", kind="fact", title="half an emoji \ud83d", body="and \ude00 here")
    assert "�" in entry.title and "\ud83d" not in entry.title and "�" in entry.body
    Store("proj", root=tmp_path).append(entry)  # writes as UTF-8
    entry.model_dump_json().encode("utf-8")  # and serialises as JSON


def test_a_damaged_byte_in_the_log_is_skipped_not_fatal(tmp_path):
    from liaison import locate
    from liaison.store import Store

    store = Store("proj", root=tmp_path)
    store.append(Entry(workspace="proj", kind="fact", title="before"))
    with store.log_path.open("ab") as fh:
        fh.write(b"\xff\xfe not utf-8 \xc3\n")
    store.append(Entry(workspace="proj", kind="fact", title="after"))
    assert [e.title for e in store.all()] == ["before", "after"]
    assert [w["entries"] for w in locate.list_workspaces(tmp_path)] == [2]


def test_a_note_written_after_a_half_written_last_line_is_kept(tmp_path):
    from liaison.store import Store

    store = Store("proj", root=tmp_path)
    store.append(Entry(workspace="proj", kind="fact", title="before"))
    with store.log_path.open("ab") as fh:
        fh.write(b'{"id": "cafe00000000", "kind": "fact", "title": "cut off by a kill')  # no newline
    store.append(Entry(workspace="proj", kind="fact", title="after the cut"))
    assert [e.title for e in store.all()] == ["before", "after the cut"]
    store.append(Entry(workspace="proj", kind="fact", title="and one more"))
    lines = store.log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 4  # the fragment, plus three entries: a clean line break is added only when needed


def test_a_store_that_cannot_be_written_is_a_one_line_error(tmp_path, monkeypatch, capsys):
    from liaison import cli

    not_a_directory = tmp_path / "file"
    not_a_directory.write_text("x", encoding="utf-8")
    monkeypatch.setenv("LIAISON_HOME", str(not_a_directory))
    assert cli.main(["--workspace", "proj", "note", "fact", "cannot be saved"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("liaison: ") and "Traceback" not in err and len(err.splitlines()) == 2


def test_an_os_error_outside_the_store_does_not_blame_the_store(tmp_path, monkeypatch, capsys):
    from liaison import cli

    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "home"))

    def unreadable(argv=None):
        raise PermissionError(13, "Permission denied", str(tmp_path / "codex" / "config.toml"))

    monkeypatch.setattr(cli, "_main", unreadable)
    assert cli.main(["status"]) == 1
    err = capsys.readouterr().err
    assert err.splitlines() == [f"liaison: Permission denied: {tmp_path / 'codex' / 'config.toml'}"]


def test_an_mcp_tool_that_cannot_write_the_store_says_why(tmp_path, monkeypatch):
    from liaison import server

    not_a_directory = tmp_path / "file"
    not_a_directory.write_text("x", encoding="utf-8")
    monkeypatch.setenv("LIAISON_HOME", str(not_a_directory))
    monkeypatch.setenv("LIAISON_WORKSPACE", "proj")
    for text in (
        server.liaison_note(kind="fact", title="cannot be saved"),
        server.liaison_handoff(note="x"),
    ):
        assert text.startswith("liaison: ") and "writable" in text and text.endswith("Nothing was recorded.")
        assert "Traceback" not in text


def test_a_line_that_is_json_but_not_an_entry_does_not_break_the_report(tmp_path, monkeypatch):
    from liaison.report import store_report
    from liaison.store import Store

    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    store = Store("proj")
    store.append(Entry(workspace="proj", kind="fact", title="real"))
    with store.log_path.open("a", encoding="utf-8") as fh:
        fh.write('[1, 2, 3]\n42\n"text"\n')
    assert store_report()["stores"] == 1


def test_a_note_from_undecodable_argument_bytes_is_stored_with_replacement_characters(tmp_path, monkeypatch, capsys):
    from liaison import cli
    from liaison.store import Store

    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    # What argv holds when a terminal passes bytes that are not UTF-8: Python keeps each as a lone surrogate.
    bad = b"bad \xff byte".decode("utf-8", errors="surrogateescape")
    assert cli.main(["--workspace", "proj", "note", "fact", bad, "--body", bad]) == 0
    capsys.readouterr()
    (entry,) = Store("proj").all()
    assert "�" in entry.title and "�" in entry.body
    assert entry.title.encode("utf-8") and "\udcff" not in entry.body
