"""A brief for a person who only had auto-capture: the last conversation is in it.

Capture records what was said without anyone calling `liaison_note`. The CLI brief
is the fallback for a chat window that cannot call tools, so it must carry that
conversation itself rather than "None recorded" twice.
"""

import json
from pathlib import Path

import pytest

from liaison import capture
from liaison.cli import main
from liaison.handoff import CONVERSATION_MAX_CHARS, build_brief
from liaison.store import Store

FIXTURE = Path(__file__).parent / "fixtures" / "fresh-install" / "claude-transcript.jsonl"

DECISION_ONE = "we will stream the export row by row"
DECISION_TWO = "return text/csv with a chunked response"
QUESTION = "should credit notes appear in the same file as invoices"
SECTION = "## Last captured conversation"


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A project directory with the fixture transcript captured and nothing noted."""
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("LIAISON_AUTOSAVE", "off")
    monkeypatch.delenv("LIAISON_WORKSPACE", raising=False)
    proj = tmp_path / "invoices"
    (proj / ".git").mkdir(parents=True)
    transcript = tmp_path / "session.jsonl"
    # The path goes into JSON text, so a Windows path needs its backslashes escaped.
    cwd = json.dumps(str(proj))[1:-1]
    transcript.write_text(FIXTURE.read_text(encoding="utf-8").replace("@PROJECT_DIR@", cwd), encoding="utf-8")
    monkeypatch.chdir(proj)
    written = capture.capture(transcript, agent="claude-code")
    assert written
    return proj


def _cli_brief(capsys, *args):
    assert main([*args, "brief"]) == 0
    return capsys.readouterr().out


def _handoff_brief():
    import liaison.server as server

    server._RECORDER = None
    out = server.liaison_handoff(reason="manual", agent="claude-code")
    server._RECORDER = None
    return out


def test_cli_brief_carries_the_captured_conversation(project, capsys):
    brief = _cli_brief(capsys)
    assert SECTION in brief
    for text in (DECISION_ONE, DECISION_TWO, QUESTION):
        assert text in brief
    assert "Plan the invoice export" in brief and "Claude Code" in brief
    assert "verbatim captured text, not curated decisions" in brief
    assert "Nothing was recorded with `liaison_note`; the conversation below is the record." in brief


def test_handoff_brief_carries_the_captured_conversation(project):
    brief = _handoff_brief()
    assert SECTION in brief
    for text in (DECISION_ONE, DECISION_TWO, QUESTION):
        assert text in brief
    assert "Nothing was recorded with `liaison_note`; the conversation below is the record." in brief


def test_noted_decisions_drop_the_nothing_recorded_sentence(project, capsys):
    store = Store("invoices", Path(project).parent / "home")
    from liaison.schema import Entry

    store.append(Entry(workspace="invoices", kind="decision", title="Stream the CSV", body="memory"))
    store.append(Entry(workspace="invoices", kind="question", title="Credit notes in the file?", body="ask"))
    brief = _cli_brief(capsys)
    assert SECTION in brief
    assert "Nothing was recorded with" not in brief
    assert "Curated decisions and open questions come from `liaison_note`" in brief


def test_the_section_is_bounded_and_keeps_the_end(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("LIAISON_WORKSPACE", "long")
    rows = []
    for i in range(40):
        stamp = f"2026-12-01T09:{i:02d}:00.000Z"
        role = "user" if i % 2 == 0 else "assistant"
        text = f"turn {i} " + "padding words " * 400 + f"END-OF-TURN-{i}"
        content = text if role == "user" else [{"type": "text", "text": text}]
        rows.append(
            {
                "type": role,
                "uuid": f"r{i}",
                "timestamp": stamp,
                "sessionId": "long-1",
                "cwd": str(tmp_path),
                "message": {"role": role, "content": content},
            }
        )
    f = tmp_path / "long.jsonl"
    f.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    capture.capture(f, agent="claude-code", store=Store("long"))
    brief = _cli_brief(capsys)
    start = brief.index(SECTION)
    section = brief[start : brief.index("\n---\n", start)]
    assert len(section) <= CONVERSATION_MAX_CHARS
    assert "turn 39" in section  # the end of the conversation survives
    assert "turn 1 " not in section  # a middle turn is left out


def test_a_workspace_with_no_conversation_is_unchanged(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("LIAISON_WORKSPACE", "plain")
    from liaison.schema import Entry

    store = Store("plain")
    store.append(Entry(workspace="plain", kind="decision", title="Use SQLite", body="small"))
    expected = build_brief(store, from_agent="the CLI")
    assert _cli_brief(capsys) == expected + "\n"
    assert SECTION not in expected


def test_another_workspaces_conversation_does_not_leak_in(project, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LIAISON_WORKSPACE", "elsewhere")
    from liaison.schema import Entry

    Store("elsewhere").append(Entry(workspace="elsewhere", kind="decision", title="Unrelated", body="x"))
    brief = _cli_brief(capsys)
    assert SECTION not in brief
    assert DECISION_ONE not in brief and QUESTION not in brief
    monkeypatch.setenv("LIAISON_WORKSPACE", "elsewhere")
    assert SECTION not in _handoff_brief()


def test_resume_uses_capture_until_there_are_notes_and_keeps_its_picker(project, monkeypatch):
    import liaison.server as server
    from liaison.schema import Entry

    monkeypatch.setattr(server, "_RECORDER", None)
    out = server.liaison_resume(agent="codex")
    assert "Your recent conversations" in out
    excerpt = out.split(SECTION, 1)[1]
    assert all(text in excerpt for text in (DECISION_ONE, DECISION_TWO, QUESTION))
    assert "Ask the user where things stand" not in out

    Store("invoices").append(Entry(workspace="invoices", kind="decision", title="Use CSV"))
    out = server.liaison_resume(agent="codex")
    assert "Use CSV" in out and "Your recent conversations" in out
    assert SECTION not in out
    assert DECISION_ONE not in out
