"""Unusual but valid input is never silently lost, and never stops a reader.

A log or transcript can hold characters and rows the reader did not expect: a
Unicode line separator inside a string, a line that is valid JSON but not an
object, or a link to a transcript that has gone.
"""

import json
import os

import pytest

from _platform import symlink_or_skip
from liaison import cli, migrate, registry, report
from liaison.capture import capture, discover, find_transcript, read_transcript
from liaison.locate import list_workspaces, resolve
from liaison.schema import Entry
from liaison.store import Store

# str.splitlines() breaks on these, and the JSON writer leaves them unescaped.
SEPARATORS = ["\u2028", "\u2029", "\x85"]
NOT_OBJECTS = ["null", "3", '"x"', "[]"]


def _turn(uuid="1", text="hi"):
    return json.dumps({"type": "user", "uuid": uuid, "message": {"content": text}})


def _projects(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    directory = tmp_path / "claude" / "projects" / "p"
    directory.mkdir(parents=True)
    return directory


# --- Unicode line separators ----------------------------------------------------


@pytest.mark.parametrize("sep", SEPARATORS)
def test_entry_with_a_unicode_separator_is_read_back_by_every_reader(sep, monkeypatch, capsys):
    store = Store("proj")
    written = store.append(Entry(workspace="proj", kind="decision", title=f"keep{sep}me", body=f"a{sep}b"))

    assert [(e.title, e.body) for e in store.all()] == [(f"keep{sep}me", f"a{sep}b")]
    assert [w["entries"] for w in list_workspaces()] == [1]
    assert [w["name"] for w in resolve(written.id)] == ["proj"]
    assert report.store_report()["entries"] == 1

    monkeypatch.setenv("LIAISON_WORKSPACE", "proj")
    assert cli.main(["status"]) == 0
    assert "entries: 1 (1 current)" in capsys.readouterr().out

    # Last, because once "proj" is linked to "target" every lookup of "proj" goes to "target".
    registry.register_alias("proj", "target")
    assert [row["entries"] for row in migrate.plan()] == [1]


def test_log_with_windows_line_endings_is_still_read():
    store = Store("proj")
    store.append(Entry(workspace="proj", kind="fact", title="one"))
    store.append(Entry(workspace="proj", kind="fact", title="two"))
    store.log_path.write_bytes(store.log_path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))

    assert [e.title for e in store.all()] == ["one", "two"]
    assert [w["entries"] for w in list_workspaces()] == [2]


# --- rows that are not objects --------------------------------------------------


@pytest.mark.parametrize("row", NOT_OBJECTS)
def test_non_object_row_in_a_transcript_is_skipped(row, tmp_path):
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(f"{row}\n{_turn()}\n", encoding="utf-8")

    assert len(capture(transcript, store=Store("proj"))) == 1


@pytest.mark.parametrize("row", NOT_OBJECTS)
def test_non_object_row_in_the_codex_session_index_is_skipped(row, tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    (tmp_path / "codex").mkdir()
    index = json.dumps({"id": "s1", "thread_name": "A thread"})
    (tmp_path / "codex" / "session_index.jsonl").write_text(f"{row}\n{index}\n", encoding="utf-8")
    rollout = tmp_path / "rollout.jsonl"
    meta = json.dumps({"type": "session_meta", "payload": {"id": "s1"}})
    rollout.write_text(f"{meta}\n", encoding="utf-8")

    assert read_transcript(rollout)[1]["title"] == "A thread"


@pytest.mark.parametrize("row", NOT_OBJECTS)
def test_non_object_line_in_a_log_is_skipped(row):
    store = Store("proj")
    written = store.append(Entry(workspace="proj", kind="fact", title="x"))
    with store.log_path.open("a", encoding="utf-8") as fh:
        fh.write(f"{row}\n")

    assert [w["entries"] for w in list_workspaces()] == [1]
    assert [w["name"] for w in resolve(written.id)] == ["proj"]
    assert [e.title for e in store.all()] == ["x"]


# --- transcripts that cannot be stat'ed -----------------------------------------


def test_broken_symlink_does_not_stop_discovery(tmp_path, monkeypatch):
    directory = _projects(tmp_path, monkeypatch)
    (directory / "real.jsonl").write_text(_turn() + "\n", encoding="utf-8")
    symlink_or_skip(directory / "gone.jsonl", tmp_path / "nowhere")

    assert [f["path"].name for f in discover()] == ["real.jsonl"]


def test_broken_symlink_in_codex_sessions_does_not_stop_discovery(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    sessions = tmp_path / "codex" / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "rollout-real.jsonl").write_text("", encoding="utf-8")
    symlink_or_skip(sessions / "rollout-gone.jsonl", tmp_path / "nowhere")

    assert [f["path"].name for f in discover()] == ["rollout-real.jsonl"]


def test_broken_symlink_does_not_stop_finding_a_transcript(tmp_path, monkeypatch):
    project = tmp_path / "work"
    project.mkdir()
    base = _projects(tmp_path, monkeypatch).parent
    directory = base / str(project.resolve()).replace(os.sep, "-")
    directory.mkdir()
    (directory / "real.jsonl").write_text(_turn() + "\n", encoding="utf-8")
    symlink_or_skip(directory / "gone.jsonl", tmp_path / "nowhere")

    assert find_transcript(cwd=str(project)) == directory / "real.jsonl"
