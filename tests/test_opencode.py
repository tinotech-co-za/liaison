"""OpenCode: its database is read read-only, two tables only, both sides of the chat."""

import hashlib
import json
import sqlite3

import pytest

from liaison import capture, conversations, opencode
from liaison.store import Store

SECRET = "CANARY-DO-NOT-READ"


class _OpenCode:
    """A throwaway OpenCode install with the real (v2.0.15) table layout, including
    the credential table that sits in the same file."""

    def __init__(self, root):
        self.dir = root / "opencode"
        self.dir.mkdir(parents=True)
        self.path = self.dir / "opencode.db"
        self.db = sqlite3.connect(self.path)
        self.db.execute("pragma journal_mode=wal")
        self.db.execute(
            "create table session_v2 (id text primary key, project_id text not null, parent_id text, "
            "directory text not null, title text, time_created integer not null, time_updated integer not null)"
        )
        self.db.execute(
            "create table session_message (id text primary key, session_id text not null, type text not null, "
            "seq integer not null, time_created integer not null, time_updated integer not null, data text not null)"
        )
        self.db.execute("create table credential (id text primary key, label text, value text)")
        self.db.execute("insert into credential values ('c1', 'provider', ?)", (SECRET,))
        self.db.commit()
        self.n = 0

    def session(self, sid, directory="/work/alpha", title=None, parent=None):
        self.db.execute(
            "insert or replace into session_v2 values (?,?,?,?,?,?,?)",
            (sid, "p1", parent, directory, title, 1_790_000_000_000, 1_790_000_000_000),
        )
        self.db.commit()

    def say(self, sid, who, content, at=1_790_000_001_000, model="glm-x"):
        self.n += 1
        if who == "user":
            data = {"time": {"created": at}, "text": content, "files": []}
        elif who == "assistant":
            data = {
                "time": {"created": at},
                "agent": "build",
                "model": {"id": model, "providerID": "p"},
                "content": content,
                "finish": "stop",
            }
        else:  # system / synthetic / idle rows
            data = {"time": {"created": at}, "text": "x", "content": content}
        self.db.execute(
            "insert or replace into session_message values (?,?,?,?,?,?,?)",
            (f"msg_{self.n:04d}", sid, who, self.n, at + self.n, at + self.n, json.dumps(data)),
        )
        self.db.commit()

    def close(self):
        self.db.close()


@pytest.fixture
def oc(tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OPENCODE_DATA_DIR", str(tmp_path / "opencode"))
    c = _OpenCode(tmp_path)
    yield c
    c.close()


def _chat(oc, sid="ses_1", **kw):
    oc.session(sid, **kw)
    oc.say(sid, "user", "which approach?")
    oc.say(
        sid,
        "assistant",
        [
            {"type": "reasoning", "text": "HIDDEN-THINKING"},
            {"type": "tool", "id": "t", "name": "shell", "state": {"status": "completed"}},
            {"type": "text", "text": "Options: (1) queue (2) retry inline"},
        ],
    )
    oc.say(sid, "user", "use the second option")


def test_both_sides_are_captured_with_roles_and_the_model(oc, tmp_path):
    _chat(oc, title="Retry design")
    s = Store("target", root=tmp_path)
    saved = opencode.capture(oc.path, store=s)
    assert [(e.role, e.body) for e in saved] == [
        ("user", "which approach?"),
        ("assistant", "Options: (1) queue (2) retry inline"),
        ("user", "use the second option"),
    ]
    assert all(e.provenance.agent == "opencode" for e in saved)
    assert saved[1].provenance.model == "glm-x" and saved[1].provenance.session == "ses_1"


def test_reasoning_and_tool_parts_are_never_stored(oc, tmp_path):
    _chat(oc)
    s = Store("target", root=tmp_path)
    opencode.capture(oc.path, store=s)
    assert "HIDDEN-THINKING" not in " ".join(e.body + e.title for e in s.all())


def test_harness_rows_are_not_the_conversation(oc, tmp_path):
    oc.session("ses_1")
    oc.say("ses_1", "user", "real question")
    oc.say("ses_1", "system", [{"type": "text", "text": "SYSTEM-NOISE"}])
    oc.say("ses_1", "synthetic", [{"type": "text", "text": "SYNTHETIC-NOISE"}])
    oc.say("ses_1", "idle", [{"type": "text", "text": "IDLE-NOISE"}])
    oc.say("ses_1", "assistant", [{"type": "tool", "id": "t", "name": "shell"}])  # a tool call with no words
    oc.say("ses_1", "user", "<system-reminder>plumbing</system-reminder>")
    s = Store("target", root=tmp_path)
    assert [e.body for e in opencode.capture(oc.path, store=s)] == ["real question"]


def test_subagent_sessions_are_skipped(oc, tmp_path):
    _chat(oc, "ses_main")
    oc.session("ses_child", parent="ses_main")
    oc.say("ses_child", "user", "delegated task text")
    s = Store("target", root=tmp_path)
    opencode.capture(oc.path, store=s)
    assert "delegated task text" not in " ".join(e.body for e in s.all())


def test_long_replies_are_stored_whole(oc, tmp_path):
    long = "finding " * 2000
    oc.session("ses_1")
    oc.say("ses_1", "user", "explain")
    oc.say("ses_1", "assistant", [{"type": "text", "text": long.strip()}])
    s = Store("target", root=tmp_path)
    opencode.capture(oc.path, store=s)
    assert any(e.body == long.strip() for e in s.all())


def test_capture_is_idempotent_and_incremental(oc, tmp_path):
    _chat(oc)
    s = Store("target", root=tmp_path)
    assert len(opencode.capture(oc.path, store=s)) == 3
    assert opencode.capture(oc.path, store=s) == []
    oc.say("ses_1", "assistant", [{"type": "text", "text": "done"}])
    assert [e.body for e in opencode.capture(oc.path, store=s)] == ["done"]


def test_sessions_go_to_the_project_they_were_in_and_get_a_conversation_entry(oc, tmp_path, monkeypatch):
    proj = tmp_path / "work" / "alpha"
    (proj / ".git").mkdir(parents=True)
    _chat(oc, directory=str(proj), title="Retry design")
    opencode.capture(oc.path)
    st = Store("alpha")
    assert [e.role for e in st.all() if e.kind == "transcript"] == ["user", "assistant", "user"]
    (c,) = conversations.gather()
    assert c.client == "opencode" and c.client_name == "OpenCode" and c.title == "Retry design" and c.turns == 3
    assert "retry inline" in conversations.excerpt(c)


def test_an_untitled_session_is_named_by_what_was_asked(oc, tmp_path):
    _chat(oc, title=None)
    opencode.capture(oc.path, store=Store("alpha"))
    (c,) = conversations.gather()
    assert c.title == "which approach?"


def test_it_reads_only_the_two_session_tables_never_credentials(oc, tmp_path, monkeypatch):
    _chat(oc)
    touched = set()
    real = opencode._connect

    def spying(path):
        db = real(path)
        if db is not None:
            db.set_authorizer(
                lambda action, a, b, dbname, src: (
                    (touched.add(a) if action == sqlite3.SQLITE_READ else None) or sqlite3.SQLITE_OK
                )
            )
        return db

    monkeypatch.setattr(opencode, "_connect", spying)
    s = Store("target", root=tmp_path)
    opencode.capture(oc.path, store=s)
    assert touched and touched <= {"session_v2", "session_message"}, touched
    assert SECRET not in " ".join(f.read_text(errors="ignore") for f in (tmp_path / "target").rglob("*") if f.is_file())


def test_capture_never_modifies_the_database(oc, tmp_path):
    _chat(oc)
    oc.db.commit()
    oc.db.execute("pragma wal_checkpoint(truncate)")
    oc.close()
    before = hashlib.sha256(oc.path.read_bytes()).hexdigest()
    s = Store("target", root=tmp_path)
    opencode.capture(oc.path, store=s)
    assert hashlib.sha256(oc.path.read_bytes()).hexdigest() == before
    oc.db = sqlite3.connect(oc.path)  # so the fixture can close it


def test_it_reads_a_live_wal_database(oc, tmp_path):
    _chat(oc)  # the connection stays open: -wal and -shm exist
    assert (tmp_path / "opencode" / "opencode.db-wal").exists()
    s = Store("target", root=tmp_path)
    assert len(opencode.capture(oc.path, store=s)) == 3


def test_an_unrecognised_layout_is_not_an_error(tmp_path, monkeypatch):
    d = tmp_path / "opencode"
    d.mkdir()
    db = sqlite3.connect(d / "opencode.db")
    db.execute("create table something_else (x)")
    db.commit()
    db.close()
    monkeypatch.setenv("OPENCODE_DATA_DIR", str(d))
    assert opencode.capture(d / "opencode.db", store=Store("t", root=tmp_path)) == []


def test_absent_is_not_an_error(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENCODE_DATA_DIR", str(tmp_path / "nope"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "nowhere"))
    assert opencode.state_db() is None


def test_opencode_joins_the_scheduled_scan(oc, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "none"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "none"))
    monkeypatch.setenv("CURSOR_USER_DIR", str(tmp_path / "none"))
    proj = tmp_path / "work" / "alpha"
    (proj / ".git").mkdir(parents=True)
    _chat(oc, directory=str(proj))
    got = capture.capture_all(since_hours=1e6)
    assert any(v["client"] == "opencode" and v["captured"] == 3 for v in got.values())
    assert capture.capture_all(since_hours=1e6) == {}  # untouched: nothing re-read


@pytest.mark.parametrize("wal", [True, False])
def test_the_connection_cannot_write(oc, tmp_path, wal):
    _chat(oc)
    if not wal:  # editor closed: no -shm, so it is opened immutable
        oc.db.execute("pragma wal_checkpoint(truncate)")
        oc.close()
    db = opencode._connect(oc.path)
    try:
        with pytest.raises(sqlite3.OperationalError):
            db.execute("create table intruder (x)")
        with pytest.raises(sqlite3.OperationalError):
            db.execute("delete from session_message")
    finally:
        db.close()
        if not wal:
            oc.db = sqlite3.connect(oc.path)
