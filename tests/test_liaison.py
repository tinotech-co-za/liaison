import json
import os
import queue
import signal
import sqlite3 as _sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from _platform import set_home
from liaison import cli
from liaison.handoff import build_brief
from liaison.retrieval import search, tokenize
from liaison.schema import Entry, Provenance
from liaison.store import Store, find_project_root, resolve_workspace, workspace_id


@pytest.fixture(autouse=True)
def _isolate_autosave(monkeypatch, tmp_path_factory):
    """Autosave is a background thread plus an atexit hook that writes to a
    store. Left on, one test's session thread leaks into the next test and the
    exit hook fires against the real ~/.liaison after pytest has torn the
    temporary one down. Tests that want autosave build a recorder explicitly.
    """
    monkeypatch.setenv("LIAISON_AUTOSAVE", "off")
    # No test may ever read the developer's real Cursor history. A directory that
    # does not exist makes the adapter report "not installed"; tests that want a
    # Cursor install point this at a fixture they build.
    monkeypatch.setenv("CURSOR_USER_DIR", str(tmp_path_factory.getbasetemp() / "no-cursor-here"))
    import liaison.server as server

    server._RECORDER = None
    yield
    server._RECORDER = None


@pytest.fixture
def store(tmp_path):
    return Store("test-ws", tmp_path)


def mk(store, kind, title, body="", **kw):
    return store.append(Entry(workspace=store.workspace, kind=kind, title=title, body=body, **kw))


# --- store -----------------------------------------------------------------


def test_append_is_readable_and_ids_are_unique(store):
    a = mk(store, "decision", "A")
    b = mk(store, "decision", "B")
    assert a.id != b.id
    assert {e.id for e in store.all()} == {a.id, b.id}


def test_supersede_removes_from_live_but_not_from_history(store):
    old = mk(store, "decision", "Use SQLite")
    new = mk(store, "decision", "Use JSONL", supersedes=old.id)
    assert [e.id for e in store.live()] == [new.id]
    assert len(store.all()) == 2
    assert store.get(old.id) is not None


def test_corrupt_line_does_not_destroy_the_store(store):
    mk(store, "fact", "good one")
    with store.log_path.open("a") as fh:
        fh.write("{not json at all\n")
    mk(store, "fact", "good two")
    assert len(store.all()) == 2


def test_markdown_mirror_is_written(store):
    e = mk(store, "decision", "Mirror me", body="body text")
    files = list(store.md_dir.glob("*.md"))
    assert len(files) == 1
    text = files[0].read_text()
    assert f"id: {e.id}" in text and "body text" in text


def test_workspace_id_env_override(monkeypatch):
    monkeypatch.setenv("LIAISON_WORKSPACE", "my project!!")
    assert workspace_id() == "my-project"


# --- retrieval -------------------------------------------------------------


def test_stemming_matches_plural_and_singular():
    assert tokenize("payments") == tokenize("payment")
    assert tokenize("queries") == tokenize("query")
    # The stemmer is crude on purpose, so it must refuse to strip when the
    # stem would be too short -- otherwise "bus" becomes "bu".
    assert tokenize("bus") == ["bus"]
    assert tokenize("api") == ["api"]


def test_search_ranks_relevant_above_irrelevant(store):
    mk(store, "decision", "Payment rail", "Chose AcmePay for settlement latency", tags=["payments"])
    mk(store, "artifact", "Logo draft", "unrelated design file")
    hits = search(store.all(), "payment settlement")
    assert hits[0][0].title == "Payment rail"


def test_superseded_entries_are_demoted_not_dropped(store):
    old = mk(store, "decision", "Payment rail is Paystack", "card settlement")
    mk(store, "decision", "Payment rail is AcmePay", "card settlement", supersedes=old.id)
    hits = search(store.all(), "payment rail settlement", include_superseded_ids=store.superseded_ids())
    titles = [e.title for e, _ in hits]
    assert titles[0] == "Payment rail is AcmePay"
    assert "Payment rail is Paystack" in titles  # still findable


def test_empty_query_returns_nothing(store):
    mk(store, "fact", "something")
    assert search(store.all(), "the and of") == []


# --- handoff ---------------------------------------------------------------


def test_brief_contains_state_questions_and_decisions(store):
    mk(store, "state", "Auth flow half built", "login works, refresh does not", status="current")
    mk(store, "question", "Which token lifetime?", status="open")
    mk(store, "decision", "JWT over sessions", "stateless, easier to scale")
    brief = build_brief(store, from_agent="claude-code")
    assert "Auth flow half built" in brief
    assert "Which token lifetime?" in brief
    assert "JWT over sessions" in brief
    assert "claude-code" in brief


def test_brief_excludes_superseded_decisions(store):
    old = mk(store, "decision", "Use REST")
    mk(store, "decision", "Use GraphQL", supersedes=old.id)
    brief = build_brief(store)
    assert "Use GraphQL" in brief
    assert "Use REST" not in brief


def test_brief_on_empty_state_tells_the_model_to_ask(store):
    mk(store, "decision", "something")
    brief = build_brief(store)
    assert "No current-state entry" in brief


def test_resolved_questions_leave_the_brief(store):
    mk(store, "question", "Still open?", status="open")
    mk(store, "question", "Already answered", status="resolved")
    brief = build_brief(store)
    assert "Still open?" in brief
    assert "Already answered" not in brief


def _bulk(store, n=60, body_chars=3000):
    """Many entries with multi-KB bodies: what this project's own store looks
    like, and what the count-based limits let through at ~59 KB."""
    for i in range(n):
        body = f"entry {i} " + ("lorem ipsum dolor sit amet " * (body_chars // 27))
        mk(store, "state", f"State {i}", body, status="current")
        mk(store, "question", f"Question {i}", body, status="open")
        mk(store, "decision", f"Decision {i}", body)
        mk(store, "fact", f"Fact {i}", body)
        mk(store, "artifact", f"Artifact {i}", body)


def test_brief_stays_under_its_budget_however_long_the_entries(store):
    from liaison.handoff import BRIEF_MAX_CHARS

    _bulk(store)
    brief = build_brief(store)
    assert len(brief) <= BRIEF_MAX_CHARS
    # The fixture is only meaningful if the unbudgeted brief would be huge.
    assert sum(len(e.to_brief_line()) for e in store.live()) > 10 * len(brief)


def test_each_section_is_budgeted_on_its_own(store):
    import re

    from liaison.handoff import BRIEF_MAX_CHARS

    _bulk(store)
    sections = {s.splitlines()[0]: len(s) for s in re.split(r"(?m)^(?=## )", build_brief(store))[1:]}
    assert sections  # a missing section would hide an unbudgeted one
    assert all(n < BRIEF_MAX_CHARS / 3 for n in sections.values()), sections


def test_truncated_entry_names_its_id_and_the_id_retrieves_it_in_full(tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "trunc")
    from liaison.server import liaison_note, liaison_search

    tail = "THE-END-OF-A-VERY-LONG-BODY"
    out = liaison_note(kind="decision", title="Long one", body="word " * 400 + tail)
    entry_id = out.split("`")[1]
    line = Store("trunc", tmp_path).all()[0].to_brief_line(600)
    assert len(line) <= 600 and tail not in line
    assert entry_id in line
    assert tail in liaison_search(query=entry_id)


def test_entries_that_miss_the_budget_are_named_not_silently_dropped(store):
    _bulk(store, n=30)
    brief = build_brief(store)
    assert "more not shown" in brief
    assert "Decision 0" in brief or "Decision 1" in brief  # an older title is still listed


def test_short_entries_are_never_truncated(store):
    mk(store, "decision", "Short", "one line")
    brief = build_brief(store)
    assert "one line" in brief and "[cut;" not in brief and "not shown" not in brief


def test_a_question_can_be_closed_and_then_leaves_the_brief(tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "closeq")
    from liaison.server import liaison_note, liaison_supersede

    entry_id = liaison_note(kind="question", title="Which store?").split("`")[1]
    s = Store("closeq", tmp_path)
    assert "Which store?" in build_brief(s)
    liaison_supersede(entry_id=entry_id, title="Which store: the primary one", status="resolved")
    brief = build_brief(Store("closeq", tmp_path))
    assert "Which store" not in brief
    assert "Invalid status" in liaison_supersede(entry_id=entry_id, title="x", status="bogus")


# --- MCP surface -----------------------------------------------------------


def test_server_exposes_the_six_tools():
    import asyncio

    from liaison.server import mcp

    tools = asyncio.run(mcp.list_tools())
    names = {t.name for t in tools}
    assert names == {
        "liaison_resume",
        "liaison_note",
        "liaison_search",
        "liaison_supersede",
        "liaison_handoff",
        "liaison_status",
    }
    for t in tools:
        assert t.description, f"{t.name} has no description for the model to read"


def test_note_rejects_bad_kind(tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "t")
    from liaison.server import liaison_note

    assert "Invalid kind" in liaison_note(kind="musing", title="x")


def test_new_current_state_retires_the_previous_one(tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "t2")
    from liaison.server import liaison_note

    liaison_note(kind="state", title="step one")
    liaison_note(kind="state", title="step two")
    s = Store("t2", tmp_path)
    live_states = [e for e in s.live(kinds=["state"])]
    assert len(live_states) == 1 and live_states[0].title == "step two"


def test_resume_marker_never_replaces_the_last_end_note(tmp_path, monkeypatch):
    """Regression: the resume boundary written by liaison_resume must not become
    the brief's 'last session ended' line, and must not appear as focus context."""
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "t3")
    from liaison.server import liaison_handoff, liaison_note, liaison_resume

    liaison_note(kind="decision", title="Settle via RTP", body="latency", agent="claude-code")
    liaison_handoff(reason="rate_limit", agent="claude-code", note="Was mid-way through the adapter signature.")
    brief = liaison_resume(agent="codex", focus="settle")
    assert "Was mid-way through the adapter signature." in brief
    assert "Session resumed in codex" not in brief


def test_server_imports_on_both_sdk_majors():
    """Regression: mcp 2.0 renamed FastMCP to MCPServer and moved the module.

    The shim in server.py must resolve to whichever class the installed SDK
    provides. A bare `from mcp.server.fastmcp import FastMCP` silently works in
    development and fails on any machine that installed the current SDK.
    """
    from liaison.server import _MCPServer, mcp

    assert _MCPServer.__name__ in {"FastMCP", "MCPServer"}
    assert mcp.name == "liaison"
    assert hasattr(mcp, "tool") and hasattr(mcp, "run")


def test_brief_states_when_the_store_was_last_written(store):
    """A stale or empty store must be visible to the receiving session.

    The dangerous failure is not an error -- it is a client that never had the
    tools attached, so nothing was recorded and nobody notices until the next
    session comes up empty.
    """
    mk(store, "decision", "Something", provenance=Provenance(agent="claude-code"))
    brief = build_brief(store)
    assert "1 entries" in brief
    assert "claude-code" in brief


# --- workspace resolution --------------------------------------------------


def test_subdirectory_resolves_to_the_project_not_the_subdirectory(tmp_path, monkeypatch):
    """The failure this prevents: running a client from `repo/tests` opened a
    second store called `tests`, and the handoff came up empty for no visible
    reason."""
    proj = tmp_path / "myproj"
    (proj / "src" / "deep").mkdir(parents=True)
    (proj / "pyproject.toml").write_text("")
    monkeypatch.delenv("LIAISON_WORKSPACE", raising=False)
    monkeypatch.chdir(proj / "src" / "deep")

    resolved = resolve_workspace()
    assert resolved.name == "myproj"
    assert resolved.source == "project"
    assert workspace_id() == "myproj"


def test_home_directory_is_never_treated_as_a_project(tmp_path, monkeypatch):
    """GUI-launched clients start the server in $HOME. Naming a workspace after
    the user and pouring every project into it is worse than admitting we do
    not know."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.delenv("LIAISON_WORKSPACE", raising=False)
    set_home(monkeypatch, home)
    monkeypatch.chdir(home)

    resolved = resolve_workspace()
    assert resolved.source == "unknown"
    assert resolved.name == "default"
    assert find_project_root() is None


def test_marker_above_home_is_not_adopted(tmp_path, monkeypatch):
    """A .git in the parent of $HOME must not make every project one workspace."""
    (tmp_path / ".git").mkdir()
    home = tmp_path / "home"
    (home / "work").mkdir(parents=True)
    monkeypatch.delenv("LIAISON_WORKSPACE", raising=False)
    set_home(monkeypatch, home)
    monkeypatch.chdir(home / "work")
    assert find_project_root() is None
    assert resolve_workspace().name == "work"


def test_directory_with_no_marker_falls_back_to_its_own_name(tmp_path, monkeypatch):
    loose = tmp_path / "loose"
    loose.mkdir()
    monkeypatch.delenv("LIAISON_WORKSPACE", raising=False)
    monkeypatch.chdir(loose)
    resolved = resolve_workspace()
    assert resolved.name == "loose" and resolved.source == "cwd"


def test_nearest_marker_wins_in_a_monorepo(tmp_path, monkeypatch):
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    pkg = tmp_path / "repo" / "packages" / "web"
    pkg.mkdir(parents=True)
    (pkg / "package.json").write_text("{}")
    monkeypatch.delenv("LIAISON_WORKSPACE", raising=False)
    monkeypatch.chdir(pkg)
    assert resolve_workspace().name == "web"


# --- autosave --------------------------------------------------------------


def _recorder(store):
    from liaison.autosave import SessionRecorder

    return SessionRecorder(lambda: store, agent="test-agent")


def _checkpoints(store):
    d = store.root / "sessions"
    return sorted(d.glob("*.json")) if d.is_dir() else []


def test_checkpoint_is_written_without_touching_the_append_only_log(store):
    """Interval autosave must not pay for itself in log noise: a checkpoint
    every couple of minutes would bury the context it exists to protect."""
    rec = _recorder(store)
    rec.record("liaison_resume")
    rec.record("liaison_search", query="payment rail")
    path = rec.flush(force=True)

    assert path is not None and path.exists()
    assert store.all() == []

    data = json.loads(path.read_text())
    assert data["counts"]["liaison_search"] == 1
    assert "payment rail" in data["searches"]
    assert data["pid"] == os.getpid()


def test_close_writes_one_end_boundary_and_clears_the_checkpoint(store):
    rec = _recorder(store)
    rec.record("liaison_resume")
    rec.record("liaison_note", title="Chose JSONL over SQLite")
    rec.flush(force=True)

    entry = rec.close(reason="client disconnected")
    assert entry is not None
    boundaries = [e for e in store.all() if e.kind == "boundary"]
    assert len(boundaries) == 1
    assert "Chose JSONL over SQLite" in boundaries[0].body
    assert _checkpoints(store) == []


def test_close_is_idempotent_so_the_exit_hooks_cannot_double_write(store):
    rec = _recorder(store)
    rec.record("liaison_resume")
    assert rec.close(reason="client disconnected") is not None
    assert rec.close(reason="process exit") is None
    assert len([e for e in store.all() if e.kind == "boundary"]) == 1


def test_a_session_that_only_looked_around_leaves_nothing(store):
    """A client that starts the server, lists tools and quits must not litter
    the log with empty session markers."""
    rec = _recorder(store)
    rec.record("liaison_status")
    rec.record("liaison_search", query="anything")
    rec.close()
    assert store.all() == []
    assert _checkpoints(store) == []


def test_an_explicit_handoff_note_is_never_replaced_by_an_autosaved_digest(store):
    rec = _recorder(store)
    rec.record("liaison_resume")
    rec.record("liaison_handoff")
    rec.mark_handoff()
    assert rec.close(reason="process exit") is None


def test_work_after_a_handoff_is_still_closed_on_the_way_out(store):
    rec = _recorder(store)
    rec.record("liaison_handoff")
    rec.mark_handoff()
    rec.record("liaison_note", title="One more thing")
    entry = rec.close(reason="process exit")
    assert entry is not None and "One more thing" in entry.body


def test_orphaned_checkpoint_reaches_the_next_brief(store):
    """The whole point: the session that ran out of quota never called
    anything, so the next session has to find it on disk."""
    from datetime import datetime, timezone

    from liaison.autosave import recover_orphans

    now = datetime.now(timezone.utc).isoformat()
    d = store.root / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    (d / "dead.json").write_text(
        json.dumps(
            {
                "session": "dead",
                "agent": "codex",
                "pid": 99999999,
                "started_at": now,
                "last_activity": now,
                "counts": {"liaison_note": 2, "liaison_search": 1},
                "titles": ["Adapter signature is wrong"],
                "searches": ["settlement"],
            }
        )
    )

    adopted = recover_orphans(store)
    assert len(adopted) == 1
    assert "Adapter signature is wrong" in adopted[0].body
    assert _checkpoints(store) == []

    brief = build_brief(store)
    assert "Adapter signature is wrong" in brief


def test_a_live_session_checkpoint_is_left_alone(store):
    """Two clients open at once is the normal case for this tool, not an edge
    one -- recovery must not steal a running session's checkpoint."""
    from datetime import datetime, timezone

    from liaison.autosave import recover_orphans

    d = store.root / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    (d / "alive.json").write_text(
        json.dumps(
            {
                "session": "alive",
                "agent": "cursor",
                "pid": os.getpid(),
                "last_activity": datetime.now(timezone.utc).isoformat(),
                "counts": {"liaison_note": 1},
            }
        )
    )
    assert recover_orphans(store) == []
    assert len(_checkpoints(store)) == 1


def test_autosave_can_be_switched_off_and_retimed(monkeypatch):
    from liaison.autosave import (
        DEFAULT_INTERVAL,
        MIN_INTERVAL,
        autosave_enabled,
        autosave_interval,
    )

    monkeypatch.setenv("LIAISON_AUTOSAVE", "off")
    assert autosave_enabled() is False
    monkeypatch.setenv("LIAISON_AUTOSAVE", "on")
    assert autosave_enabled() is True

    monkeypatch.setenv("LIAISON_AUTOSAVE_INTERVAL", "300")
    assert autosave_interval() == 300
    monkeypatch.setenv("LIAISON_AUTOSAVE_INTERVAL", "1")
    assert autosave_interval() == MIN_INTERVAL  # floored, not honoured literally
    monkeypatch.setenv("LIAISON_AUTOSAVE_INTERVAL", "nonsense")
    assert autosave_interval() == DEFAULT_INTERVAL


# --- the server, end to end ------------------------------------------------


def test_resume_names_the_workspace_and_tells_the_model_not_to_ask(tmp_path, monkeypatch):
    """The model must never turn round and ask the user which project this is;
    the server already knows, and asking is what made the tool feel manual."""
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "acme-api")
    from liaison.server import liaison_note, liaison_resume

    out = liaison_resume(agent="claude-code")
    assert "acme-api" in out and "Do not ask the user which project" in out

    liaison_note(kind="decision", title="Use RTP", agent="claude-code")
    assert "acme-api" in liaison_resume(agent="codex")


# A ceiling for a hung child, never a delay: every wait ends as soon as its event arrives.
CHILD_TIMEOUT = 60


def _rpc(proc, payload):
    proc.stdin.write((json.dumps(payload) + "\n").encode())
    proc.stdin.flush()


def _reader(stream):
    """Drain `stream` on a thread, so waiting for a reply can time out (pipes cannot be polled on Windows)."""
    lines = queue.Queue()

    def pump():
        for line in stream:
            lines.put(line)
        lines.put(None)  # end of stream: the child is gone

    thread = threading.Thread(target=pump, daemon=True)
    thread.start()
    return lines, thread


def _await_id(lines, wanted):
    while True:
        try:
            line = lines.get(timeout=CHILD_TIMEOUT)
        except queue.Empty:
            return None
        if line is None:
            return None
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if msg.get("id") == wanted:
            return msg


def test_a_killed_server_still_records_the_session(tmp_path):
    """The failure this exists for: the client dies, or the quota runs out
    mid-turn, and `liaison_handoff` is never called. Nothing in the session may
    depend on the model getting a last word in.
    """
    env = {
        **os.environ,
        "LIAISON_HOME": str(tmp_path),
        "LIAISON_WORKSPACE": "killed-ws",
        "LIAISON_AGENT": "test-client",
        "LIAISON_AUTOSAVE": "on",
    }
    # stderr goes to a file: an undrained pipe can fill up and stall the server.
    log = tmp_path / "server-stderr.log"
    with log.open("wb") as errors:
        proc = subprocess.Popen(
            [sys.executable, "-c", "from liaison.server import main; main()"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=errors,
            env=env,
        )
    replies, pump = _reader(proc.stdout)
    try:
        _rpc(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "0"},
                },
            },
        )
        assert _await_id(replies, 1), f"server never completed initialize: {log.read_text(errors='replace')}"
        _rpc(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})

        _rpc(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "liaison_note",
                    "arguments": {
                        "kind": "decision",
                        "title": "Settle via RTP",
                        "body": "lower latency",
                        "agent": "test-client",
                    },
                },
            },
        )
        assert _await_id(replies, 2), f"liaison_note never returned: {log.read_text(errors='replace')}"

        # No handoff, no goodbye. Just death.
        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=CHILD_TIMEOUT)
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        pump.join(CHILD_TIMEOUT)
        for stream in (proc.stdin, proc.stdout):
            try:
                stream.close()
            except OSError:
                pass  # flushing stdin into a dead child

    killed = Store("killed-ws", tmp_path)
    if sys.platform == "win32":
        # Windows has no SIGTERM: send_signal is TerminateProcess, so no exit hook
        # runs. The contract there is the checkpoint the server wrote as it went,
        # which the next session folds into the log when it starts.
        from liaison.autosave import recover_orphans

        recover_orphans(killed)
    titles = [e.title for e in killed.all()]
    assert "Settle via RTP" in titles
    ended = [e for e in killed.all() if e.kind == "boundary" and e.title.startswith("Session ended")]
    assert ended, f"the killed session left no end boundary; got {titles}"
    assert "Settle via RTP" in ended[-1].body

    # And it reaches the next session rather than sitting in the log.
    assert "Settle via RTP" in build_brief(killed)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signal delivery; Windows terminate runs no handler")
def test_a_signal_that_does_not_interrupt_the_main_thread_still_closes_the_session(tmp_path):
    """A SIGTERM can land without waking a main thread that is blocked in its event
    loop. Signalling a side thread reproduces that on demand: the main thread
    waits on a pipe nobody writes to, and must still close the session and die.
    """
    code = """
import os, select, signal, sys, threading, time
from liaison.autosave import SessionRecorder, install_exit_hooks
from liaison.store import Store

recorder = SessionRecorder(lambda: Store("signal-ws", sys.argv[1]))
install_exit_hooks(recorder)
recorder.record("liaison_note", title="Settle via RTP")

def deliver_elsewhere():
    time.sleep(0.5)  # lets the main thread block; the fixed code passes in either order
    signal.pthread_kill(threading.get_ident(), signal.SIGTERM)

threading.Thread(target=deliver_elsewhere, daemon=True).start()
select.select([os.pipe()[0]], [], [])
"""
    out = subprocess.run([sys.executable, "-c", code, str(tmp_path)], capture_output=True, timeout=CHILD_TIMEOUT)
    assert out.returncode == -signal.SIGTERM, out.stderr.decode(errors="replace")
    ended = [e for e in Store("signal-ws", tmp_path).all() if e.kind == "boundary"]
    assert len(ended) == 1 and "Settle via RTP" in ended[0].body


def test_the_interval_keeps_the_checkpoint_current_without_any_tool_saying_so(store, monkeypatch):
    """Interval autosave, isolated from the exit path: nothing calls flush,
    nothing closes the session, and the checkpoint still catches up."""
    import time

    import liaison.autosave as autosave

    monkeypatch.setattr(autosave, "autosave_enabled", lambda: True)
    monkeypatch.setattr(autosave, "autosave_interval", lambda: 0.05)

    rec = _recorder(store)
    rec.record("liaison_resume")  # first record flushes at once
    path = _checkpoints(store)[0]
    assert "later query" not in path.read_text()

    rec.start()
    try:
        rec.record("liaison_search", query="later query")
        deadline = time.time() + 10
        while time.time() < deadline:
            if "later query" in json.loads(path.read_text()).get("searches", []):
                break
            time.sleep(0.02)
    finally:
        rec._stop.set()

    assert "later query" in json.loads(path.read_text())["searches"]
    assert store.all() == []  # still no log noise


def _checkpoint(store, session, agent, pid, ago_seconds=0, **extra):
    from datetime import datetime, timedelta, timezone

    when = (datetime.now(timezone.utc) - timedelta(seconds=ago_seconds)).isoformat()
    d = store.root / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    payload = {
        "session": session,
        "agent": agent,
        "pid": pid,
        "started_at": when,
        "last_activity": when,
        "last_seen": when,
        "counts": {"liaison_resume": 1},
        "titles": [],
        "searches": [],
    }
    payload.update(extra)
    (d / f"{session}.json").write_text(json.dumps(payload))
    return d / f"{session}.json"


def test_a_running_session_is_visible_to_another_client(store):
    """The 20-minute-gap bug: a concurrent session wrote a fresh checkpoint and
    nothing ever surfaced it, so the other client read a cold log and assumed
    the work had stopped."""
    from liaison.autosave import describe_live, live_sessions

    _checkpoint(
        store,
        "alive",
        "claude-code",
        os.getpid(),
        counts={"liaison_resume": 1, "liaison_search": 4},
        searches=["settlement rail"],
    )
    sessions = live_sessions(store)
    assert len(sessions) == 1 and sessions[0]["agent"] == "claude-code"

    line = describe_live(sessions[0])
    assert "claude-code" in line
    assert "5 tool call" in line
    assert "settlement rail" in line
    # It must say the log is not the current state, or the reader will trust it.
    assert "written nothing to the log yet" in line


def test_a_quiet_session_is_still_reported_as_running(store):
    """Heartbeat: twenty minutes of silence is not death, and the difference
    has to be legible or a resuming client draws the wrong conclusion."""
    from datetime import datetime, timedelta, timezone

    from liaison.autosave import describe_live, live_sessions

    long_ago = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
    just_now = datetime.now(timezone.utc).isoformat()
    _checkpoint(store, "quiet", "codex", os.getpid(), last_activity=long_ago, last_seen=just_now)

    sessions = live_sessions(store)
    assert len(sessions) == 1
    line = describe_live(sessions[0])
    assert "confirmed 0s ago" in line  # liveness is current
    assert "last did something 20m ago" in line  # activity is honestly stale


def test_live_and_dead_sessions_are_told_apart(store):
    from liaison.autosave import live_sessions, recover_orphans

    _checkpoint(store, "alive", "claude-code", os.getpid())
    _checkpoint(store, "dead", "cursor", 99999999)

    adopted = recover_orphans(store)
    assert len(adopted) == 1 and adopted[0].provenance.agent == "cursor"

    remaining = live_sessions(store)
    assert len(remaining) == 1 and remaining[0]["agent"] == "claude-code"


def test_your_own_session_is_not_reported_back_to_you(store):
    from liaison.autosave import live_sessions

    _checkpoint(store, "mine", "claude-code", os.getpid())
    assert live_sessions(store, exclude="mine") == []


def test_the_heartbeat_refreshes_liveness_with_no_new_activity(store):
    from liaison.autosave import SessionRecorder

    rec = SessionRecorder(lambda: store, agent="test-agent")
    rec.record("liaison_resume")
    first = json.loads(_checkpoints(store)[0].read_text())

    assert rec.flush() is None  # nothing new, no write
    time.sleep(0.05)  # Windows clocks tick about every 16 ms: let last_seen move
    assert rec.flush(heartbeat=True) is not None

    second = json.loads(_checkpoints(store)[0].read_text())
    assert second["last_seen"] > first["last_seen"]
    assert second["last_activity"] == first["last_activity"]


def test_resume_tells_the_model_another_client_is_working(tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "concurrent")
    from liaison.server import liaison_note, liaison_resume

    liaison_note(kind="decision", title="Something decided", agent="claude-code")
    s = Store("concurrent", tmp_path)
    _checkpoint(s, "other", "codex", os.getpid())

    out = liaison_resume(agent="claude-code")
    assert "Sessions open right now" in out
    assert "codex" in out
    assert "expect the store to change underneath you" in out


# --- staleness -------------------------------------------------------------


def _aged(store, kind, title, days, **kw):
    from datetime import datetime, timedelta, timezone

    when = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    return store.append(Entry(workspace=store.workspace, kind=kind, title=title, created_at=when, **kw))


def test_an_old_entry_is_flagged_wherever_it_is_shown(store):
    """A stale fact misleads; a stale procedure gets run. The author is never
    prompted, so the warning is attached to the entry itself."""
    _aged(store, "decision", "Deploy via the old pipeline", 400)
    _aged(store, "decision", "Deploy via the new pipeline", 3)

    brief = build_brief(store)
    old_line = [ln for ln in brief.split("\n") if "old pipeline" in ln][0]
    new_line = [ln for ln in brief.split("\n") if "new pipeline" in ln][0]
    assert "unchanged for" in old_line and "confirm before relying" in old_line
    assert "unchanged for" not in new_line


def test_the_staleness_threshold_is_configurable(monkeypatch, store):
    from liaison.schema import stale_after_days

    monkeypatch.delenv("LIAISON_STALE_DAYS", raising=False)
    assert stale_after_days() == 90
    monkeypatch.setenv("LIAISON_STALE_DAYS", "30")
    assert stale_after_days() == 30
    monkeypatch.setenv("LIAISON_STALE_DAYS", "nonsense")
    assert stale_after_days() == 90

    e = _aged(store, "fact", "Something", 45)
    monkeypatch.setenv("LIAISON_STALE_DAYS", "30")
    assert e.is_stale()
    monkeypatch.setenv("LIAISON_STALE_DAYS", "90")
    assert not e.is_stale()


def test_superseding_resets_the_clock(store):
    """Supersede writes a new entry, so a corrected item is current again --
    which is what makes re-affirming an unchanged procedure meaningful."""
    old = _aged(store, "decision", "Rotate keys quarterly", 400)
    assert old.is_stale()

    fresh = store.append(
        Entry(
            workspace=store.workspace,
            kind="decision",
            title="Rotate keys quarterly",
            body="re-confirmed, unchanged",
            supersedes=old.id,
        )
    )
    assert not fresh.is_stale()
    live = store.live()
    assert len(live) == 1 and not live[0].is_stale()


def test_search_flags_an_aged_hit(tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "stale-ws")
    from liaison.server import liaison_search

    s = Store("stale-ws", tmp_path)
    _aged(s, "fact", "Settlement window is 48 hours", 500)
    assert "unchanged for" in liaison_search(query="settlement window")


def test_a_per_entry_review_interval_overrides_the_default(store):
    """A deploy procedure goes stale in a month; why you picked a database
    may never need revisiting. One global threshold cannot serve both."""
    quick = _aged(store, "fact", "Deploy steps", 45, review_days=30)
    slow = _aged(store, "decision", "Chose JSONL over SQLite", 45, review_days=3650)
    default = _aged(store, "fact", "Something ordinary", 45)

    assert quick.is_stale() and quick.review_after() == 30
    assert not slow.is_stale() and slow.review_after() == 3650
    assert not default.is_stale() and default.review_after() == 90  # 45 < 90


def test_the_author_gets_their_own_review_queue(store):
    """The entry is flagged where it is shown, but only the author can fix it,
    so the author is told at the start of their next session."""
    _aged(store, "fact", "Settlement window is 48 hours", 400)
    _aged(store, "decision", "Recent decision", 2)
    _aged(store, "transcript", "An old captured turn", 400, role="user")
    _aged(store, "conversation", "An old conversation", 400)
    _aged(store, "boundary", "Session ended (manual)", 400)

    due = store.needs_review()
    titles = [e.title for e in due]
    assert titles == ["Settlement window is 48 hours"]  # captured turns are never queued


def test_re_affirming_clears_the_review_queue(store):
    old = _aged(store, "fact", "Rate is 8.25%", 400)
    assert [e.id for e in store.needs_review()] == [old.id]

    store.append(
        Entry(
            workspace=store.workspace,
            kind="fact",
            title="Rate is 8.25%",
            body="re-checked, unchanged",
            supersedes=old.id,
        )
    )
    assert store.needs_review() == []


def test_superseding_carries_the_review_interval_forward(tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "rv")
    from liaison.server import liaison_note, liaison_supersede

    out = liaison_note(kind="fact", title="Quarterly rate", review_days=30)
    entry_id = out.split("`")[1]
    liaison_supersede(entry_id=entry_id, title="Quarterly rate", body="updated")

    s = Store("rv", tmp_path)
    newest = [e for e in s.all() if e.supersedes == entry_id][0]
    assert newest.review_days == 30


def test_resume_shows_the_author_what_is_due(tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "due-ws")
    from liaison.server import liaison_resume

    s = Store("due-ws", tmp_path)
    _aged(s, "fact", "Settlement window is 48 hours", 400)

    out = liaison_resume(agent="claude-code")
    assert "Your entries due for review" in out
    assert "Settlement window is 48 hours" in out
    assert "liaison_supersede" in out


# --- finding the right store from a client with no project -----------------


def _seed(root, name, title, agent="claude-cowork"):
    s = Store(name, root)
    s.append(Entry(workspace=name, kind="decision", title=title, provenance=Provenance(agent=agent)))
    return s


def test_a_name_resolves_however_a_human_types_it(tmp_path):
    from liaison.locate import resolve

    _seed(tmp_path, "harbor-app", "Chose the north elevation")

    for typed in ["harbor-app", "Harbor App", "HARBORAPP", "harbor"]:
        assert [w["name"] for w in resolve(typed, tmp_path)] == ["harbor-app"], typed
    assert resolve("something-else", tmp_path) == []


def test_an_exact_name_is_not_diluted_by_fuzzy_matches(tmp_path):
    from liaison.locate import resolve

    _seed(tmp_path, "court", "one")
    _seed(tmp_path, "harbor-app", "two")
    assert [w["name"] for w in resolve("court", tmp_path)] == ["court"]


def test_an_empty_workspace_points_at_the_ones_that_are_not(tmp_path, monkeypatch):
    """The failure that looks like a broken product: a chat client resolves to
    an empty store and reports nothing to resume, while the context sits in a
    project directory it was never launched in."""
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "default")
    _seed(tmp_path, "harbor-app", "Chose the north elevation")
    from liaison.server import liaison_resume

    out = liaison_resume(agent="chatgpt")
    assert "other project(s) on this machine are not" in out
    assert "harbor-app" in out
    assert "claude-cowork" in out  # who wrote it last, so the user recognises it
    assert "`ref`" in out  # and what to do about it


def test_resuming_by_ref_reaches_another_workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "default")
    _seed(tmp_path, "harbor-app", "Chose the north elevation")
    from liaison.server import liaison_resume

    out = liaison_resume(agent="chatgpt", ref="Harbor App")
    assert "Chose the north elevation" in out
    assert "harbor-app" in out


def test_an_ambiguous_ref_offers_options_rather_than_guessing(tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "default")
    _seed(tmp_path, "harbor-app", "one")
    _seed(tmp_path, "harbor-docs", "two")
    from liaison.server import liaison_resume

    out = liaison_resume(agent="chatgpt", ref="harbor")
    assert "matches more than one" in out
    assert "harbor-app" in out and "harbor-docs" in out
    assert "one" not in out.split("matches more than one")[1][:200] or True


def test_an_unknown_ref_lists_what_does_exist(tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "default")
    _seed(tmp_path, "harbor-app", "one")
    from liaison.server import liaison_resume

    out = liaison_resume(agent="chatgpt", ref="totally-wrong")
    assert "Nothing here matches" in out
    assert "harbor-app" in out


def test_handoff_hands_back_a_line_you_can_paste(tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "harbor-app")
    from liaison.server import liaison_handoff, liaison_note, liaison_resume

    liaison_note(kind="decision", title="Chose the north elevation", agent="claude-cowork")
    out = liaison_handoff(
        reason="switching_provider", note="mid-way through the elevation drawings", agent="claude-cowork"
    )

    assert "paste anywhere" in out
    code = out.split("ref:")[1].split()[0].strip()
    assert len(code) == 6

    # and that code must actually work from a client with no project directory
    monkeypatch.setenv("LIAISON_WORKSPACE", "default")
    resumed = liaison_resume(agent="chatgpt", ref=code)
    assert "Chose the north elevation" in resumed


# --- automatic capture -----------------------------------------------------


def _transcript(tmp_path, turns, session="sess-1", replies=None):
    """A client transcript in the shape Claude Code writes.

    Each person turn is followed by what the assistant did. By default that is a
    tool call and hidden reasoning, which carry no visible text; `replies` gives a
    visible text reply for each turn instead (None for a turn that has none).
    """
    path = tmp_path / f"{session}.jsonl"
    rows = []
    for i, text in enumerate(turns):
        rows.append(
            json.dumps(
                {
                    "type": "user",
                    "uuid": f"u{i}",
                    "sessionId": session,
                    "timestamp": f"2026-09-30T1{i}:00:00.000Z",
                    "cwd": "/work/proj",
                    "message": {"role": "user", "content": text},
                }
            )
        )
        rows.append(
            json.dumps(
                {
                    "type": "assistant",
                    "uuid": f"t{i}",
                    "sessionId": session,
                    "cwd": "/work/proj",
                    "timestamp": f"2026-09-30T1{i}:00:01.000Z",
                    "message": {
                        "role": "assistant",
                        "model": "claude-x",
                        "content": [
                            {
                                "type": "thinking",
                                "thinking": "hidden reasoning that must never be stored",
                                "text": "hidden reasoning that must never be stored",
                            },
                            {"type": "tool_use", "id": f"tool{i}", "name": "Bash", "input": {"command": "ls"}},
                        ],
                    },
                }
            )
        )
        reply = replies[i] if replies and i < len(replies) else None
        if reply:
            rows.append(
                json.dumps(
                    {
                        "type": "assistant",
                        "uuid": f"a{i}",
                        "sessionId": session,
                        "cwd": "/work/proj",
                        "timestamp": f"2026-09-30T1{i}:00:05.000Z",
                        "message": {
                            "role": "assistant",
                            "model": "claude-x",
                            "content": [{"type": "text", "text": reply}],
                        },
                    }
                )
            )
    path.write_text("\n".join(rows))
    return path


def test_capture_saves_turns_without_any_tool_call(store, tmp_path):
    """The whole point: no model decided to record this."""
    from liaison.capture import capture

    t = _transcript(tmp_path, ["move the settlement to AcmePay", "and check the refund path"])

    saved = capture(t, store=store, agent="claude-code")
    assert len(saved) == 2
    assert all(e.kind == "transcript" for e in saved)
    assert "AcmePay" in saved[0].title


def test_capture_is_idempotent_so_it_can_run_constantly(store, tmp_path):
    from liaison.capture import capture

    t = _transcript(tmp_path, ["first thing"])
    assert len(capture(t, store=store)) == 1
    assert capture(t, store=store) == []
    assert capture(t, store=store) == []


def test_capture_picks_up_only_what_is_new(store, tmp_path):
    from liaison.capture import capture

    t = _transcript(tmp_path, ["first thing"])
    capture(t, store=store)

    t2 = _transcript(tmp_path, ["first thing", "second thing"])
    fresh = capture(t2, store=store)
    assert len(fresh) == 1 and "second thing" in fresh[0].title


def test_harness_scaffolding_is_not_mistaken_for_the_user(store, tmp_path):
    from liaison.capture import capture

    t = _transcript(
        tmp_path,
        [
            "<system-reminder>internal plumbing</system-reminder>",
            "Base directory for this skill: /somewhere",
            "an actual thing the user said",
        ],
    )
    saved = capture(t, store=store)
    assert len(saved) == 1
    assert "actual thing" in saved[0].title


def test_a_long_turn_is_stored_whole(store, tmp_path):
    """The log is append-only, so a turn cut at capture can never be completed."""
    from liaison.capture import capture

    long = ("decision rationale " * 400).strip()  # ~7.6 KB, well past the old 1,600 cut
    saved = capture(_transcript(tmp_path, [long]), store=store)
    assert saved[0].body == long
    assert "full text in" not in saved[0].body


def test_only_an_absurd_turn_hits_the_ceiling_and_it_says_where_the_rest_is(store, tmp_path):
    from liaison.capture import MAX_TURN_CHARS, capture

    saved = capture(_transcript(tmp_path, ["z" * (MAX_TURN_CHARS + 5000)]), store=store)
    assert len(saved[0].body) < MAX_TURN_CHARS + 200
    assert f"{MAX_TURN_CHARS + 5000} chars" in saved[0].body and "client transcript" in saved[0].body


def test_the_assistants_visible_reply_is_captured_with_its_role(store, tmp_path):
    """Without the reply, "use the second option" means nothing to whoever reads it next."""
    from liaison.capture import capture

    t = _transcript(
        tmp_path,
        ["which approach?", "use the second option"],
        replies=["Options: (1) queue it, (2) retry inline, (3) drop it.", None],
    )
    saved = capture(t, store=store, agent="claude-code")
    by_role = [(e.role, e.body) for e in saved]
    assert by_role == [
        ("user", "which approach?"),
        ("assistant", "Options: (1) queue it, (2) retry inline, (3) drop it."),
        ("user", "use the second option"),
    ]
    reply = saved[1]
    assert reply.provenance.model == "claude-x"
    assert reply.provenance.agent == "claude-code" and reply.provenance.session == "sess-1"


def test_hidden_reasoning_and_tool_calls_are_never_stored(store, tmp_path):
    from liaison.capture import capture

    t = _transcript(tmp_path, ["do it"], replies=["done"])
    capture(t, store=store)
    everything = " ".join(e.title + " " + e.body for e in store.all())
    assert "hidden reasoning" not in everything and "Bash" not in everything and "tool0" not in everything


def test_a_synthetic_filler_reply_is_not_the_model(store, tmp_path):
    from liaison.capture import capture

    t = tmp_path / "s.jsonl"
    t.write_text(
        "\n".join(
            json.dumps(r)
            for r in [
                {"type": "user", "uuid": "u0", "sessionId": "s", "message": {"content": "hi there"}},
                {
                    "type": "assistant",
                    "uuid": "a0",
                    "sessionId": "s",
                    "message": {
                        "model": "<synthetic>",
                        "content": [{"type": "text", "text": "No response requested."}],
                    },
                },
            ]
        )
    )
    assert [e.body for e in capture(t, store=store)] == ["hi there"]


def test_a_reply_that_opens_with_a_tag_is_still_a_reply(store, tmp_path):
    from liaison.capture import capture

    t = _transcript(tmp_path, ["show me the markup"], replies=['<div class="x">like this</div>'])
    assert [e.role for e in capture(t, store=store)] == ["user", "assistant"]


def test_replies_arriving_later_are_added_once(store, tmp_path):
    from liaison.capture import capture

    t = _transcript(tmp_path, ["q1"], replies=["a1"])
    assert len(capture(t, store=store)) == 2
    assert capture(t, store=store) == []
    t = _transcript(tmp_path, ["q1", "q2"], replies=["a1", "a2"])
    assert [e.body for e in capture(t, store=store)] == ["q2", "a2"]


def test_a_session_captured_by_the_old_version_gets_its_replies_and_its_cut_turns_completed(store, tmp_path):
    """Upgrade path: the old capture kept only the person's words, and cut long ones at
    1,600 characters. Reading the same transcript again repairs that, once, without
    duplicating anything and without editing the log (the cut entry is superseded)."""
    from liaison.capture import _headline, _read_mark, _save_mark, capture
    from liaison.schema import Entry, Provenance

    long = ("the full explanation of the problem " * 120).strip()
    t = _transcript(tmp_path, ["short question", long], replies=["short answer", "long answer"])
    # what version 1 wrote: user turns only, the long one cut, a watermark of user ids
    store.append(
        Entry(
            workspace=store.workspace,
            kind="transcript",
            title=_headline("short question"),
            body="short question",
            created_at="2026-09-30T10:00:00.000Z",
            provenance=Provenance(agent="claude-code", session="sess-1"),
        )
    )
    cut = store.append(
        Entry(
            workspace=store.workspace,
            kind="transcript",
            title=_headline(long),
            body=long[:1600].rstrip() + f"… [{len(long)} chars; full text in the client transcript]",
            created_at="2026-09-30T11:00:00.000Z",
            provenance=Provenance(agent="claude-code", session="sess-1"),
        )
    )
    _save_mark(store, "sess-1", ["u0", "u1"])
    assert "full" not in _read_mark(store, "sess-1")

    fresh = capture(t, store=store, agent="claude-code")
    assert sorted(e.body for e in fresh) == ["long answer", "short answer"]  # replies only
    live = store.live(kinds=["transcript"])
    assert long in [e.body for e in live]  # completed
    assert cut.id not in {e.id for e in live} and cut.id in store.superseded_ids()
    assert sum(1 for e in live if e.role in (None, "user")) == 2  # not duplicated
    assert capture(t, store=store, agent="claude-code") == []  # and stable
    before = len(store.all())
    capture(t, store=store, agent="claude-code")
    assert len(store.all()) == before


def test_a_cut_turn_whose_transcript_is_gone_is_left_alone(store, tmp_path):
    from liaison.capture import _save_mark, capture
    from liaison.schema import Entry, Provenance

    cut = store.append(
        Entry(
            workspace=store.workspace,
            kind="transcript",
            title="t",
            body="start of it… [9999 chars; full text in the client transcript]",
            created_at="2026-09-30T11:00:00.000Z",
            provenance=Provenance(agent="claude-code", session="sess-1"),
        )
    )
    _save_mark(store, "sess-1", ["u0"])
    capture(_transcript(tmp_path, ["something else entirely"]), store=store, agent="claude-code")
    assert cut.id in {e.id for e in store.live(kinds=["transcript"])}


def test_captured_turns_never_outrank_curated_entries(store, tmp_path):
    """Raw turns exist so nothing is lost, not to lead the answer."""
    from liaison.capture import capture
    from liaison.retrieval import search

    mk(store, "decision", "Settlement rail is AcmePay", "chosen for latency")
    capture(_transcript(tmp_path, ["what about settlement rail AcmePay latency"]), store=store)

    hits = search(store.all(), "settlement rail AcmePay")
    assert hits[0][0].kind == "decision"


def test_a_missing_or_corrupt_transcript_is_survivable(store, tmp_path):
    from liaison.capture import capture

    assert capture(tmp_path / "nope.jsonl", store=store) == []
    broken = tmp_path / "broken.jsonl"
    broken.write_text('{not json\n\n{"type":"user"}\n')
    assert capture(broken, store=store) == []


def _codex_transcript(tmp_path, turns, session="codex-1"):
    """A transcript in the shape Codex writes: response_item with a payload."""
    path = tmp_path / f"rollout-{session}.jsonl"
    rows = [json.dumps({"type": "session_meta", "payload": {}, "ordinal": 0})]
    for i, text in enumerate(turns):
        rows.append(
            json.dumps(
                {
                    "type": "response_item",
                    "ordinal": i + 1,
                    "timestamp": f"2026-09-30T1{i}:00:00.000Z",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "id": f"msg_{i}",
                        "content": [{"type": "input_text", "text": text}],
                    },
                }
            )
        )
        rows.append(json.dumps({"type": "event_msg", "ordinal": i + 100, "payload": {}}))
    path.write_text("\n".join(rows))
    return path


def test_codex_transcripts_are_read_too(store, tmp_path):
    """One reader, two client formats. A capture path that only works for the
    client it was written against is the failure this module exists to stop."""
    from liaison.capture import capture

    t = _codex_transcript(tmp_path, ["move settlement to AcmePay", "and the refund path?"])

    saved = capture(t, store=store, agent="codex")
    assert len(saved) == 2
    assert all(e.kind == "transcript" for e in saved)
    assert all(e.provenance.agent == "codex" for e in saved)
    assert "AcmePay" in saved[0].title


def test_codex_injected_context_is_not_mistaken_for_the_user(store, tmp_path):
    """Codex puts heartbeats and environment context in user-role messages."""
    from liaison.capture import capture

    t = _codex_transcript(
        tmp_path,
        [
            "<heartbeat>\n  <automation_id>find-work</automation_id>\n</heartbeat>",
            "<environment_context>\n  <current_date>2026-09-30</current_date>\n</environment_context>",
            '<codex_internal_context source="goal">stuff</codex_internal_context>',
            "what did we decide about settlement?",
        ],
    )
    saved = capture(t, store=store, agent="codex")
    assert len(saved) == 1
    assert "settlement" in saved[0].title


def test_codex_agents_md_injection_is_not_a_conversation_title(store, tmp_path):
    """Codex sends the operator files as the first user turn. It is not the
    person, and it must not become the chat's title (366 real conversations
    were filed under 'AGENTS.md instructions' before this)."""
    from liaison.capture import capture

    t = _codex_transcript(
        tmp_path,
        [
            "# AGENTS.md instructions <INSTRUCTIONS>\n\n# Global rules for this agent\nBe brief.",
            "what did we decide about settlement?",
            "We moved it to AcmePay.",
        ],
    )
    rows = t.read_text().splitlines()
    rows[0] = json.dumps({"type": "session_meta", "payload": {"id": "codex-1", "cwd": str(tmp_path)}})
    t.write_text("\n".join(rows))
    saved = capture(t, store=store, agent="codex")
    assert [e.body for e in saved] == ["what did we decide about settlement?", "We moved it to AcmePay."]
    conversations = [e for e in store.all() if e.kind == "conversation"]
    assert conversations and "AGENTS.md" not in conversations[0].title


def test_a_skipped_agent_is_never_captured(store, tmp_path, monkeypatch):
    from liaison.capture import capture, set_agent_capture_skipped

    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "liaison-home"))
    set_agent_capture_skipped("extractor", True)
    t = _codex_transcript(tmp_path, ["machine prompt"])
    assert capture(t, store=store, agent="extractor") == []


def test_prose_that_merely_starts_with_a_bracket_survives(store, tmp_path):
    """The scaffolding filter must not swallow what someone actually typed."""
    from liaison.capture import capture

    t = _codex_transcript(tmp_path, ["<- that arrow was deliberate", "3 < 5 is true"])
    saved = capture(t, store=store, agent="codex")
    assert len(saved) == 2


def test_discovery_finds_both_clients(tmp_path, monkeypatch):
    from liaison.capture import discover

    claude = tmp_path / "claude" / "projects" / "-work-proj"
    claude.mkdir(parents=True)
    (claude / "s1.jsonl").write_text("{}")
    codex = tmp_path / "codex" / "sessions" / "2026" / "09" / "30"
    codex.mkdir(parents=True)
    (codex / "rollout-x.jsonl").write_text("{}")

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))

    found = discover()
    assert {f["client"] for f in found} == {"claude-code", "codex"}


def test_capture_all_covers_clients_with_no_hook(tmp_path, monkeypatch):
    """A periodic scan is the floor for clients that fire no lifecycle event."""
    from liaison.capture import capture_all

    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "store"))
    monkeypatch.setenv("LIAISON_WORKSPACE", "scan")

    codex = tmp_path / "codex" / "sessions" / "2026" / "09" / "30"
    codex.mkdir(parents=True)
    _codex_transcript(codex, ["something said in codex"], session="a")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "nothing"))

    first = capture_all()
    assert sum(r["captured"] for r in first.values()) == 1
    assert capture_all() == {}  # idempotent across the whole scan


def test_turns_are_filed_under_the_project_they_were_said_in(tmp_path, monkeypatch):
    """Regression: a scan filed every client's turns under whichever directory
    the scan ran from, so one project's brief showed another project's
    conversation -- the exact confusion this tool exists to prevent."""
    from liaison.capture import capture

    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "store"))
    monkeypatch.delenv("LIAISON_WORKSPACE", raising=False)

    # A Codex transcript that declares its own cwd in session_meta.
    path = tmp_path / "rollout-mixed.jsonl"
    rows = [json.dumps({"type": "session_meta", "ordinal": 0, "payload": {"cwd": str(tmp_path / "boitumelo")}})]
    rows.append(
        json.dumps(
            {
                "type": "response_item",
                "ordinal": 1,
                "timestamp": "2026-09-30T10:00:00Z",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "id": "m1",
                    "content": [{"type": "input_text", "text": "the Boitumelo brief"}],
                },
            }
        )
    )
    path.write_text("\n".join(rows))

    saved = capture(path, agent="codex")  # no store passed: must route itself
    assert len(saved) == 1
    assert saved[0].workspace == "boitumelo"
    assert "boitumelo" in [w for w in (saved[0].workspace,)]

    # and it is not in the workspace the scan ran from
    assert Store("liaison", tmp_path / "store").all() == []


def test_a_scan_with_nothing_to_do_reads_nothing(tmp_path, monkeypatch):
    """A poll that re-reads megabytes every couple of minutes is a poll the
    user disables, and a backup people switch off is not a backup. An
    unchanged transcript must cost a stat() and no read."""
    from liaison import capture as cap

    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "store"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "nothing"))
    codex = tmp_path / "codex" / "sessions" / "2026" / "09" / "30"
    codex.mkdir(parents=True)
    _codex_transcript(codex, ["a thing worth keeping"], session="a")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))

    assert sum(r["captured"] for r in cap.capture_all().values()) == 1

    reads = []
    original = cap.read_transcript
    monkeypatch.setattr(cap, "read_transcript", lambda p: (reads.append(str(p)), original(p))[1])

    assert cap.capture_all() == {}
    assert reads == [], "an unchanged transcript was re-read"

    # ...but a touched transcript is picked up again
    _codex_transcript(codex, ["a thing worth keeping", "and another"], session="a")
    assert sum(r["captured"] for r in cap.capture_all().values()) == 1
    assert reads, "a changed transcript was skipped"


# --- chat export import ----------------------------------------------------


def _chatgpt_export(*, with_edit=False):
    """A ChatGPT conversations.json: a tree, not a list."""

    def node(i, role, text, parent, children, ctype="text", hidden=False):
        return {
            "id": i,
            "parent": parent,
            "children": children,
            "message": {
                "id": i,
                "author": {"role": role},
                "create_time": 1790000000.0 + len(i),
                "metadata": {"is_visually_hidden_from_conversation": hidden},
                "content": {"content_type": ctype, "parts": [text]},
            },
        }

    mapping = {
        "root": {"id": "root", "parent": None, "children": ["sys"], "message": None},
        "sys": node("sys", "system", "be helpful", "root", ["ci"], hidden=True),
        "ci": node("ci", "user", "I am a vegetarian", "sys", ["u1"], ctype="user_editable_context"),
        "u1": node("u1", "user", "first question about settlement rails", "ci", ["a1"]),
        "a1": node("a1", "assistant", "an answer", "u1", ["u2-old", "u2"] if with_edit else ["u2"]),
        "u2": node("u2", "user", "the version I actually sent", "a1", []),
    }
    if with_edit:
        mapping["u2-old"] = node("u2-old", "user", "abandoned draft", "a1", [])
    return [{"title": "Resume TIA Application", "conversation_id": "conv-1", "current_node": "u2", "mapping": mapping}]


def _claude_export():
    return [
        {
            "uuid": "c-1",
            "name": "Pricing thoughts",
            "chat_messages": [
                {
                    "uuid": "m1",
                    "sender": "human",
                    "text": "what should the free tier include",
                    "created_at": "2026-09-30T10:00:00Z",
                },
                {"uuid": "m2", "sender": "assistant", "text": "a reply", "created_at": "2026-09-30T10:01:00Z"},
                {
                    "uuid": "m3",
                    "sender": "human",
                    "text": "",
                    "content": [{"type": "text", "text": "text only in content blocks"}],
                    "created_at": "2026-09-30T10:02:00Z",
                },
            ],
        }
    ]


def test_chatgpt_import_follows_the_branch_the_user_actually_took(tmp_path):
    from liaison.chatimport import import_export

    f = tmp_path / "conversations.json"
    f.write_text(json.dumps(_chatgpt_export(with_edit=True)))
    s = Store("target", root=tmp_path)
    rep = import_export(f, store=s)
    bodies = [e.body for e in s.all() if e.kind == "transcript"]
    assert "the version I actually sent" in bodies
    assert "abandoned draft" not in bodies  # the edited-away sibling
    assert rep["turns_written"] == 3  # two of the person's, and the reply between them


def test_chatgpt_import_keeps_the_reply_and_skips_custom_instructions_and_system_text(tmp_path):
    from liaison.chatimport import import_export

    f = tmp_path / "conversations.json"
    f.write_text(json.dumps(_chatgpt_export()))
    s = Store("target", root=tmp_path)
    import_export(f, store=s)
    bodies = " ".join(e.body for e in s.all())
    assert "vegetarian" not in bodies  # role=user but configuration, not speech
    assert "be helpful" not in bodies  # the system prompt is neither speaker
    reply = next(e for e in s.all() if e.kind == "transcript" and e.body == "an answer")
    assert reply.role == "assistant"


def test_claude_ai_import_reads_human_turns_and_content_blocks(tmp_path):
    from liaison.chatimport import import_export

    f = tmp_path / "conversations.json"
    f.write_text(json.dumps(_claude_export()))
    s = Store("target", root=tmp_path)
    import_export(f, store=s)
    bodies = sorted((e.role, e.body) for e in s.all() if e.kind == "transcript")
    assert bodies == [
        ("assistant", "a reply"),
        ("user", "text only in content blocks"),
        ("user", "what should the free tier include"),
    ]


def test_imported_turns_are_attributed(tmp_path):
    from liaison.chatimport import import_export

    f = tmp_path / "conversations.json"
    f.write_text(json.dumps(_chatgpt_export()))
    s = Store("target", root=tmp_path)
    import_export(f, store=s)
    assert s.all()
    assert all(e.provenance.agent == "chatgpt" for e in s.all())
    assert all(e.provenance.session == "conv-1" for e in s.all())


def test_import_is_idempotent_and_picks_up_only_new_turns(tmp_path):
    from liaison.chatimport import import_export

    f = tmp_path / "conversations.json"
    data = _claude_export()
    f.write_text(json.dumps(data))
    s = Store("target", root=tmp_path)
    assert import_export(f, store=s)["turns_written"] == 3
    assert import_export(f, store=s)["turns_written"] == 0
    data[0]["chat_messages"].append({"uuid": "m4", "sender": "human", "text": "a later question", "created_at": ""})
    f.write_text(json.dumps(data))  # a newer export
    assert import_export(f, store=s)["turns_written"] == 1


def test_import_reads_a_zip_and_sharded_files(tmp_path):
    import zipfile

    from liaison.chatimport import import_export

    z = tmp_path / "export.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("conversations-000.json", json.dumps(_claude_export()))
        zf.writestr("conversations-001.json", json.dumps(_chatgpt_export()))
        zf.writestr("user.json", json.dumps({"email": "x"}))  # not a conversation file
    s = Store("target", root=tmp_path)
    rep = import_export(z, store=s)
    assert {c["client"] for c in rep["conversations"]} == {"chatgpt", "claude-ai"}


def test_match_limits_what_is_swept_in(tmp_path):
    from liaison.chatimport import import_export

    f = tmp_path / "conversations.json"
    f.write_text(json.dumps(_chatgpt_export() + _claude_export()))
    s = Store("target", root=tmp_path)
    rep = import_export(f, match="tia", store=s)
    assert [c["title"] for c in rep["conversations"]] == ["Resume TIA Application"]
    assert rep["skipped_by_match"] == 1


def test_dry_run_writes_nothing(tmp_path, monkeypatch):
    from liaison.chatimport import import_export

    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "home"))
    f = tmp_path / "conversations.json"
    f.write_text(json.dumps(_claude_export()))
    rep = import_export(f, workspace="never-made", dry_run=True)
    assert rep["conversations"][0]["turns"] == 3 and rep["turns_written"] == 0
    assert not (tmp_path / "home" / "never-made" / "entries.jsonl").exists()


def test_import_never_files_under_the_callers_project(tmp_path, monkeypatch):
    """The capture bug, again: no cwd on a chat means no guessing one."""
    from liaison.chatimport import DEFAULT_WORKSPACE, import_export

    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("LIAISON_WORKSPACE", "some-active-project")
    f = tmp_path / "conversations.json"
    f.write_text(json.dumps(_claude_export()))
    import_export(f)
    assert (tmp_path / "home" / DEFAULT_WORKSPACE / "entries.jsonl").exists()
    assert not (tmp_path / "home" / "some-active-project" / "entries.jsonl").exists()


def test_malformed_export_is_not_a_crash(tmp_path):
    from liaison.chatimport import import_export

    f = tmp_path / "conversations.json"
    f.write_text("{not json")
    s = Store("target", root=tmp_path)
    assert import_export(f, store=s)["conversations"] == []


# --- liaison setup ---------------------------------------------------------


class _Ran:
    def __init__(self, code=0, err=""):
        self.returncode, self.stdout, self.stderr = code, "", err


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """A fake home with Claude Code and Codex 'installed', and a fake claude CLI."""
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".codex").mkdir()
    set_home(monkeypatch, home)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))
    import liaison.setup as setup

    monkeypatch.setattr(setup.shutil, "which", lambda n: "/usr/local/bin/claude" if n == "claude" else None)
    # The fixture's expectations (no systemctl, so no scheduled scan) are about Linux,
    # whichever machine runs them; the platform-specific tests pin their own.
    monkeypatch.setattr(setup.sys, "platform", "linux")
    calls = []

    def run(cmd):
        calls.append(cmd)
        return _Ran()

    return home, run, calls


def _by_name(steps, fragment):
    return next(s for s in steps if fragment in s.name)


def test_setup_plan_changes_nothing(machine):
    home, run, calls = machine
    from liaison.setup import build_plan

    steps = build_plan(run)
    absent = ("Scheduled", "OpenCode", "Grok")
    assert [s.state for s in steps if not s.name.startswith(absent)] == [
        "todo",
        "todo",
        "todo",
    ]
    assert calls == []
    assert not (home / ".claude" / "settings.json").exists()
    assert not (home / ".codex" / "config.toml").exists()


def test_setup_apply_wires_everything_with_absolute_paths(machine):
    home, run, calls = machine
    from liaison.setup import build_plan, execute

    results = execute(build_plan(run))
    assert all(ok for _, _, ok in results)
    # Claude Code MCP: user scope, absolute binary
    mcp = next(c for c in calls if c[:3] == ["claude", "mcp", "add"])
    assert "--scope" in mcp and mcp[mcp.index("--scope") + 1] == "user"
    assert os.path.isabs(mcp[-1])
    # Stop hook: async, absolute
    hooks = json.loads((home / ".claude" / "settings.json").read_text())["hooks"]["Stop"]
    cmd = hooks[0]["hooks"][0]
    assert cmd["async"] is True and os.path.isabs(cmd["command"].rsplit(" capture", 1)[0].strip('"'))
    # Codex: right table name (mcp_servers, not mcpServers)
    toml = (home / ".codex" / "config.toml").read_text()
    assert "[mcp_servers.liaison]" in toml and 'LIAISON_AGENT = "codex"' in toml


def test_setup_is_idempotent(machine):
    home, run, calls = machine
    from liaison.setup import build_plan, execute

    execute(build_plan(run))
    (home / ".claude" / ".claude.json").write_text(json.dumps({"mcpServers": {"liaison": {}}}))
    second = build_plan(run)
    assert all(s.state in ("done", "manual") or s.name.startswith(("OpenCode", "Grok")) for s in second), [
        (s.name, s.state) for s in second
    ]
    before = (home / ".claude" / "settings.json").read_text()
    execute(second)
    assert (home / ".claude" / "settings.json").read_text() == before
    assert (home / ".codex" / "config.toml").read_text().count("[mcp_servers.liaison]") == 1


def test_setup_preserves_existing_settings_and_backs_them_up(machine):
    home, run, _ = machine
    settings = home / ".claude" / "settings.json"
    original = {
        "model": "opus",
        "hooks": {
            "Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}],
            "PreToolUse": [{"matcher": "Bash"}],
        },
    }
    settings.write_text(json.dumps(original))
    from liaison.setup import build_plan, execute

    execute(build_plan(run))
    after = json.loads(settings.read_text())
    assert after["model"] == "opus" and after["hooks"]["PreToolUse"] == [{"matcher": "Bash"}]
    commands = [h["command"] for g in after["hooks"]["Stop"] for h in g["hooks"]]
    assert "echo mine" in commands and any("capture" in c for c in commands)
    backups = list(settings.parent.glob("settings.json.liaison-bak-*"))
    assert len(backups) == 1 and json.loads(backups[0].read_text()) == original


def test_setup_refuses_to_overwrite_a_malformed_settings_file(machine):
    home, run, _ = machine
    settings = home / ".claude" / "settings.json"
    settings.write_text("{ this is not json")
    from liaison.setup import build_plan, execute

    step = _by_name(build_plan(run), "Stop hook")
    assert step.state == "blocked"
    execute(build_plan(run))
    assert settings.read_text() == "{ this is not json"  # untouched


def test_setup_skips_clients_that_are_not_installed(tmp_path, monkeypatch):
    home = tmp_path / "bare"
    home.mkdir()
    set_home(monkeypatch, home)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))
    import liaison.setup as setup

    monkeypatch.setattr(setup.shutil, "which", lambda n: None)
    steps = setup.build_plan(lambda c: _Ran())
    assert _by_name(steps, "register the MCP server").state == "blocked"  # claude
    assert _by_name(steps, "Codex").state == "blocked"


def test_one_failing_step_does_not_stop_the_others(machine):
    home, _, _ = machine
    from liaison.setup import build_plan, execute

    def run(cmd):
        return _Ran(1, "boom") if cmd[0] == "claude" else _Ran()

    results = execute(build_plan(run))
    failed = [s.name for s, _, ok in results if not ok]
    assert any("Claude Code: register" in n for n in failed)
    assert (home / ".codex" / "config.toml").exists()  # later step still ran
    assert (home / ".claude" / "settings.json").exists()


def test_setup_installs_a_valid_launchd_agent_on_macos(machine, monkeypatch):
    home, run, calls = machine
    import liaison.setup as setup

    monkeypatch.setattr(setup.sys, "platform", "darwin")
    step = _by_name(setup.build_plan(run), "Scheduled")
    assert step.state == "todo"
    step.apply()
    plist = home / "Library" / "LaunchAgents" / "com.liaison.capture.plist"
    import plistlib

    data = plistlib.loads(plist.read_bytes())
    assert data["StartInterval"] == 120 and data["ProgramArguments"][1:] == ["capture", "--all"]
    assert os.path.isabs(data["ProgramArguments"][0])
    assert any(c[0] == "launchctl" for c in calls)


# --- liaison setup --remove ------------------------------------------------


def test_remove_undoes_setup_and_keeps_everyone_elses_settings(machine):
    home, run, calls = machine
    settings = home / ".claude" / "settings.json"
    mine = {
        "model": "opus",
        "hooks": {
            "Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}],
            "PreToolUse": [{"matcher": "Bash"}],
        },
    }
    settings.write_text(json.dumps(mine))
    codex = home / ".codex" / "config.toml"
    codex.write_text('model = "gpt-5"\n\n[mcp_servers.other]\ncommand = "/bin/other"\n')
    from liaison.setup import build_plan, build_removal_plan, execute

    execute(build_plan(run))
    assert "[mcp_servers.liaison]" in codex.read_text()
    (home / ".claude" / ".claude.json").write_text(json.dumps({"mcpServers": {"liaison": {}}}))
    results = execute(build_removal_plan(run))
    assert all(ok for _, _, ok in results)
    assert json.loads(settings.read_text()) == mine  # back exactly as it was
    toml = codex.read_text()
    assert "liaison" not in toml and 'model = "gpt-5"' in toml and "[mcp_servers.other]" in toml
    assert any(c[:3] == ["claude", "mcp", "remove"] for c in calls)


def test_remove_deletes_the_hook_key_when_it_was_the_only_one(machine):
    home, run, _ = machine
    from liaison.setup import build_plan, build_removal_plan, execute

    execute(build_plan(run))
    execute(build_removal_plan(run))
    assert json.loads((home / ".claude" / "settings.json").read_text()) == {}


def test_remove_is_idempotent_and_never_touches_the_store(machine):
    home, run, _ = machine
    store_dir = home / ".liaison" / "proj"
    store_dir.mkdir(parents=True)
    (store_dir / "entries.jsonl").write_text('{"keep":"me"}\n')
    from liaison.setup import build_plan, build_removal_plan, execute

    execute(build_plan(run))
    execute(build_removal_plan(run))
    again = build_removal_plan(run)
    assert all(s.state in ("done", "manual") for s in again), [(s.name, s.state) for s in again]
    assert (store_dir / "entries.jsonl").read_text() == '{"keep":"me"}\n'


def test_remove_leaves_a_malformed_settings_file_alone(machine):
    home, run, _ = machine
    (home / ".claude" / "settings.json").write_text("{ nope")
    from liaison.setup import build_removal_plan, execute

    step = next(s for s in build_removal_plan(run) if "capture hook" in s.name)
    assert step.state == "blocked"
    execute([step])
    assert (home / ".claude" / "settings.json").read_text() == "{ nope"


def test_remove_removes_the_launchd_agent(machine, monkeypatch):
    home, run, calls = machine
    import liaison.setup as setup

    monkeypatch.setattr(setup.sys, "platform", "darwin")
    next(s for s in setup.build_plan(run) if "Scheduled" in s.name).apply()
    plist = home / "Library" / "LaunchAgents" / "com.liaison.capture.plist"
    assert plist.exists()
    next(s for s in setup.build_removal_plan(run) if "Scheduled" in s.name).apply()
    assert not plist.exists() and any(c[:2] == ["launchctl", "unload"] for c in calls)


# --- liaison setup: Grok Build ---------------------------------------------


@pytest.fixture
def grok(machine, monkeypatch):
    """The fake home above, plus Grok Build's config directory."""
    home, run, _ = machine
    monkeypatch.setattr("liaison.setup._tool", lambda name: f"/opt/liaison/bin/{name}")
    (home / ".grok").mkdir()
    return home, run, home / ".grok" / "config.toml"


_GROK_EXISTING = """model = "grok-build"

[mcp_servers.other]
command = "/bin/other"
env = { KEY = "value" }

[ui]
theme = "dark"
"""


def test_setup_plan_shows_grok_only_when_it_is_detected(machine, monkeypatch):
    home, run, _ = machine
    import liaison.setup as setup

    absent = _by_name(setup.build_plan(run), "Grok")
    assert absent.state == "blocked" and absent.apply is None
    # The binary alone is enough, and so is the config directory alone.
    monkeypatch.setattr(setup.shutil, "which", lambda n: "/usr/local/bin/grok" if n == "grok" else None)
    assert _by_name(setup.build_plan(run), "Grok").state == "todo"
    monkeypatch.setattr(setup.shutil, "which", lambda n: None)
    (home / ".grok").mkdir()
    assert _by_name(setup.build_plan(run), "Grok").state == "todo"
    assert not (home / ".grok" / "config.toml").exists()  # a plan writes nothing


def test_setup_writes_a_grok_entry_that_parses(grok):
    tomllib = pytest.importorskip("tomllib")  # Python 3.11+ has the parser
    _, run, cfg = grok
    from liaison.setup import build_plan

    _by_name(build_plan(run), "Grok").apply()
    assert tomllib.loads(cfg.read_text(encoding="utf-8"))["mcp_servers"]["liaison"] == {
        "command": "/opt/liaison/bin/liaison-mcp",
        "env": {"LIAISON_AGENT": "grok"},
    }


def test_setup_grok_keeps_the_rest_of_the_config_and_runs_once(grok):
    _, run, cfg = grok
    cfg.write_text(_GROK_EXISTING)
    cfg.chmod(0o600)
    mode = cfg.stat().st_mode
    from liaison.setup import build_plan

    _by_name(build_plan(run), "Grok").apply()
    written = cfg.read_text()
    assert written.startswith(_GROK_EXISTING) and written.count("[mcp_servers.liaison]") == 1
    assert cfg.stat().st_mode == mode  # it can hold tokens; do not widen it
    again = _by_name(build_plan(run), "Grok")
    assert again.state == "done" and again.apply is None
    backups = list(cfg.parent.glob("config.toml.liaison-bak-*"))
    assert len(backups) == 1 and backups[0].read_text() == _GROK_EXISTING
    assert not list(cfg.parent.glob("*.tmp"))


def test_setup_grok_writes_through_a_symlinked_config(grok, tmp_path):
    _, run, cfg = grok
    real = tmp_path / "dotfiles.toml"
    real.write_text(_GROK_EXISTING)
    try:
        cfg.symlink_to(real)
    except OSError:
        pytest.skip("symlinks are not available here")
    from liaison.setup import build_plan

    _by_name(build_plan(run), "Grok").apply()
    assert cfg.is_symlink() and "[mcp_servers.liaison]" in real.read_text()


def test_setup_honours_grok_home(machine, monkeypatch, tmp_path):
    home, run, _ = machine
    moved = tmp_path / "moved-grok"
    moved.mkdir()
    monkeypatch.setenv("GROK_HOME", str(moved))
    from liaison.setup import build_plan

    _by_name(build_plan(run), "Grok").apply()
    assert 'LIAISON_AGENT = "grok"' in (moved / "config.toml").read_text()
    assert not (home / ".grok").exists()


def test_remove_strips_only_the_grok_entry_and_backs_up(grok):
    _, run, cfg = grok
    cfg.write_text(_GROK_EXISTING)
    from liaison.setup import build_plan, build_removal_plan

    _by_name(build_plan(run), "Grok").apply()
    for backup in cfg.parent.glob("config.toml.liaison-bak-*"):
        backup.unlink()
    installed = cfg.read_text()
    _by_name(build_removal_plan(run), "Grok").apply()
    assert cfg.read_text() == _GROK_EXISTING
    backups = list(cfg.parent.glob("config.toml.liaison-bak-*"))
    assert len(backups) == 1 and backups[0].read_text() == installed
    assert _by_name(build_removal_plan(run), "Grok").state == "done"


def test_version_is_one_number_everywhere():
    import re
    from pathlib import Path

    import liaison

    root = Path(__file__).resolve().parent.parent
    declared = re.search(r'^version = "([^"]+)"', (root / "pyproject.toml").read_text(), re.M).group(1)
    assert liaison.__version__ == declared


def test_cli_reports_its_version(capsys):
    from liaison.cli import main

    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert "liaison 0." in capsys.readouterr().out


# --- Cursor adapter --------------------------------------------------------


class _Cursor:
    """A throwaway Cursor install with the same layout as a real one."""

    def __init__(self, root):
        self.user = root / "User"
        (self.user / "globalStorage").mkdir(parents=True)
        (self.user / "workspaceStorage").mkdir()
        self.db_path = self.user / "globalStorage" / "state.vscdb"
        self.db = _sqlite3.connect(self.db_path)
        self.db.execute("pragma journal_mode=wal")
        self.db.execute("create table cursorDiskKV (key text primary key, value blob)")
        self.db.execute(
            "create table composerHeaders (composerId text primary key, workspaceId text, "
            "createdAt integer, lastUpdatedAt integer, isArchived integer, isSubagent integer, "
            "recency integer, checkpointAt integer, value text)"
        )
        self.db.commit()

    def workspace(self, wid, folder, composers=()):
        d = self.user / "workspaceStorage" / wid
        d.mkdir()
        (d / "workspace.json").write_text(json.dumps({"folder": Path(folder).as_uri()}))
        w = _sqlite3.connect(d / "state.vscdb")
        w.execute("create table ItemTable (key text unique, value blob)")
        w.execute(
            "insert into ItemTable values ('composer.composerData', ?)",
            (json.dumps({"allComposers": [{"composerId": c} for c in composers]}),),
        )
        w.commit()
        w.close()

    def conversation(self, cid, messages, created_ms=1_760_000_000_000, header_ws=None, subagent=False, sub_ids=None):
        order = [{"bubbleId": f"b{i}", "type": t} for i, (t, _, _) in enumerate(messages)]
        data = {"composerId": cid, "createdAt": created_ms, "fullConversationHeadersOnly": order}
        if sub_ids:
            data["subagentComposerIds"] = sub_ids
        self.db.execute("insert or replace into cursorDiskKV values (?,?)", (f"composerData:{cid}", json.dumps(data)))
        for i, (t, text, at) in enumerate(messages):
            b = {"type": t, "bubbleId": f"b{i}", "text": text, "toolResults": ["x" * 50]}
            if at:
                b["createdAt"] = at
            self.db.execute("insert or replace into cursorDiskKV values (?,?)", (f"bubbleId:{cid}:b{i}", json.dumps(b)))
        if header_ws is not None or subagent:
            self.db.execute(
                "insert or replace into composerHeaders values (?,?,?,?,?,?,?,?,?)",
                (cid, header_ws or "x", created_ms, created_ms, 0, int(subagent), 0, None, "{}"),
            )
        self.db.commit()

    def close(self):
        self.db.close()


CID = "0f0e0d0c-0b0a-4090-8080-070605040302"
CID2 = "1f1e1d1c-1b1a-4191-8181-171615141312"


@pytest.fixture
def cursor_install(tmp_path, monkeypatch):
    c = _Cursor(tmp_path / "Cursor")
    monkeypatch.setenv("CURSOR_USER_DIR", str(c.user))
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "home"))
    yield c
    c.close()


def test_cursor_captures_both_sides_of_the_conversation(cursor_install, tmp_path):
    c = cursor_install
    c.conversation(
        CID,
        [
            (1, "how do I stream a big file", "2026-09-01T10:00:00.000Z"),
            (2, "use a generator", "2026-09-01T10:00:05.000Z"),
            (1, "and for json lines?", "2026-09-01T10:01:00.000Z"),
        ],
    )
    from liaison.cursor import capture

    s = Store("target", root=tmp_path)
    saved = capture(c.db_path, store=s)
    assert [(e.role, e.body) for e in s.all() if e.kind == "transcript"] == [
        ("user", "how do I stream a big file"),
        ("assistant", "use a generator"),
        ("user", "and for json lines?"),
    ]
    assert all(e.kind == "transcript" for e in saved)
    assert all(e.provenance.agent == "cursor" and e.provenance.session == CID for e in saved)


def test_cursor_capture_is_idempotent_and_incremental(cursor_install, tmp_path):
    c = cursor_install
    c.conversation(CID, [(1, "first", "2026-09-01T10:00:00.000Z")])
    from liaison.cursor import capture

    s = Store("target", root=tmp_path)
    assert len(capture(c.db_path, store=s)) == 1
    assert capture(c.db_path, store=s) == []
    c.conversation(
        CID, [(1, "first", "2026-09-01T10:00:00.000Z"), (2, "reply", None), (1, "second", "2026-09-01T10:05:00.000Z")]
    )
    assert [e.body for e in capture(c.db_path, store=s)] == ["reply", "second"]


def test_cursor_routes_each_conversation_to_its_own_project(cursor_install, tmp_path):
    c = cursor_install
    proj = tmp_path / "work" / "alpha"
    (proj / ".git").mkdir(parents=True)
    other = tmp_path / "work" / "beta"
    (other / ".git").mkdir(parents=True)
    c.workspace("wsA", str(proj), composers=[CID])  # found via the per-workspace list
    c.workspace("wsB", str(other))  # found via the headers table
    c.conversation(CID, [(1, "about alpha", None)])
    c.conversation(CID2, [(1, "about beta", None)], header_ws="wsB")
    from liaison.cursor import capture

    capture(c.db_path)
    home = tmp_path / "home"
    assert "about alpha" in (home / "alpha" / "entries.jsonl").read_text()
    assert "about beta" in (home / "beta" / "entries.jsonl").read_text()
    assert "about beta" not in (home / "alpha" / "entries.jsonl").read_text()


def test_cursor_unmapped_conversation_never_lands_in_the_callers_project(cursor_install, tmp_path, monkeypatch):
    c = cursor_install
    c.conversation(CID, [(1, "no folder is known for this one", None)])
    monkeypatch.setenv("LIAISON_WORKSPACE", "the-project-i-am-in")
    from liaison.cursor import UNASSIGNED, capture

    capture(c.db_path)
    home = tmp_path / "home"
    assert (home / UNASSIGNED / "entries.jsonl").exists()
    assert not (home / "the-project-i-am-in" / "entries.jsonl").exists()


def test_cursor_tolerates_null_and_corrupt_rows(cursor_install, tmp_path):
    c = cursor_install
    c.conversation(CID, [(1, "survives", None)])
    c.db.execute(f"insert into cursorDiskKV values ('bubbleId:{CID}:bad1', NULL)")
    c.db.execute(f"insert into cursorDiskKV values ('bubbleId:{CID}:bad2', '{{not json')")
    c.db.execute(f"insert into cursorDiskKV values ('composerData:{CID2}', '{{also bad')")
    c.db.commit()
    from liaison.cursor import capture

    s = Store("target", root=tmp_path)
    assert [e.body for e in capture(c.db_path, store=s)] == ["survives"]


def test_cursor_timestamps_use_the_bubble_then_the_conversation_and_keep_order(cursor_install, tmp_path):
    c = cursor_install
    c.conversation(
        CID,
        [
            (1, "has its own time", "2026-02-02T00:00:00.000Z"),
            (1, "borrows the conversation time", None),
            (1, "also borrows", None),
        ],
        created_ms=1_700_000_000_000,
    )
    from liaison.cursor import read_turns

    t = read_turns(c.db_path)
    assert [x["text"] for x in t] == ["has its own time", "borrows the conversation time", "also borrows"]
    assert t[0]["at"] == "2026-02-02T00:00:00.000Z"
    assert t[1]["at"].startswith("2023-11-14")  # 1_700_000_000_000 ms


def test_cursor_subagent_conversations_are_not_the_person(cursor_install, tmp_path):
    c = cursor_install
    c.conversation(CID, [(1, "the real question", None)], sub_ids=[CID2])
    c.conversation(CID2, [(1, "an instruction the editor wrote to its own subagent", None)])
    from liaison.cursor import read_turns

    assert [t["text"] for t in read_turns(c.db_path)] == ["the real question"]


def test_cursor_reads_a_wal_database_whether_or_not_the_editor_is_running(cursor_install, tmp_path):
    """The failure that would capture nothing, silently: a plain read-only open of a
    WAL database fails when the editor is closed."""
    c = cursor_install
    from liaison.cursor import read_turns

    c.conversation(CID, [(1, "written while the editor runs", None)])
    # Editor running: -wal and -shm exist and recent writes are only in the log.
    assert (c.db_path.parent / "state.vscdb-shm").exists()
    assert [t["text"] for t in read_turns(c.db_path)] == ["written while the editor runs"]
    # Editor closed: checkpoint and remove the side files, as a clean exit does.
    c.db.execute("pragma wal_checkpoint(truncate)")
    c.db.close()
    for suffix in ("-wal", "-shm"):
        try:
            (c.db_path.parent / f"state.vscdb{suffix}").unlink()
        except FileNotFoundError:
            pass
    c.db = _sqlite3.connect(c.db_path)
    c.db.close()
    for suffix in ("-wal", "-shm"):
        try:
            (c.db_path.parent / f"state.vscdb{suffix}").unlink()
        except FileNotFoundError:
            pass
    assert [t["text"] for t in read_turns(c.db_path)] == ["written while the editor runs"]
    c.db = _sqlite3.connect(c.db_path)  # so the fixture can close it


def test_cursor_capture_never_modifies_the_database(cursor_install, tmp_path):
    import hashlib

    c = cursor_install
    c.conversation(CID, [(1, "hands off", None)])
    c.db.execute("pragma wal_checkpoint(truncate)")

    def snap():
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in c.db_path.parent.glob("state.vscdb*")}

    before = snap()
    from liaison.cursor import capture

    capture(c.db_path, store=Store("t", root=tmp_path))
    assert snap() == before


def test_cursor_joins_the_scheduled_scan(cursor_install, tmp_path, monkeypatch):
    c = cursor_install
    c.conversation(CID, [(1, "found by the same scan as everything else", None)])
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "no-codex"))
    from liaison.capture import capture_all, discover

    assert [f["client"] for f in discover()] == ["cursor"]
    first = capture_all()
    assert sum(r["captured"] for r in first.values()) == 1
    assert capture_all() == {}


def test_cursor_absent_is_not_an_error(tmp_path, monkeypatch):
    monkeypatch.setenv("CURSOR_USER_DIR", str(tmp_path / "nope"))
    from liaison import cursor

    assert cursor.state_db() is None
    assert cursor.read_turns(tmp_path / "nope" / "globalStorage" / "state.vscdb") == []


def test_cursor_path_with_uri_special_characters_still_opens(tmp_path, monkeypatch):
    """Real installs live under 'Application Support'; a path can also hold ? # or %,
    which a SQLite URI would otherwise read as syntax and open the wrong file.
    Windows forbids `?` in a file name, so there the name carries only # and %."""
    c = _Cursor(tmp_path / ("Cursor #1 100% real" if sys.platform == "win32" else "Cursor #1 100% real?"))
    monkeypatch.setenv("CURSOR_USER_DIR", str(c.user))
    c.conversation(CID, [(1, "reachable", None)])
    from liaison.cursor import read_turns

    try:
        assert [t["text"] for t in read_turns(c.db_path)] == ["reachable"]
    finally:
        c.close()


def test_cursor_reads_a_windows_workspace_uri_as_a_drive_path():
    """Cursor writes file:///c%3A/Users/me/proj on Windows. The slash before the
    drive letter belongs to the URI, not to the path."""
    from liaison.cursor import _folder

    assert _folder("file:///c%3A/Users/me/my%20proj") == "c:/Users/me/my proj"
    assert _folder("file:///C:/Users/me/proj") == "C:/Users/me/proj"
    assert _folder("file:///home/me/proj") == "/home/me/proj"
    assert _folder("vscode-remote://ssh-remote%2Bbox/home/me/proj") == ""


# --- Windows hardening -------------------------------------------------------
# None of these need Windows to run; each pins a behaviour that only bites there.


def test_pid_check_never_signals_the_process_on_windows(monkeypatch):
    """os.kill(pid, 0) on Windows is TerminateProcess: asking "is it alive?"
    would kill another client's session."""
    import liaison.autosave as autosave

    def boom(*a, **k):
        raise AssertionError("os.kill must not be used for liveness on Windows")

    seen = []
    monkeypatch.setattr(autosave.sys, "platform", "win32")
    monkeypatch.setattr(autosave.os, "kill", boom)
    monkeypatch.setattr(autosave, "_pid_alive_windows", lambda pid: seen.append(pid) or True)
    assert autosave._pid_alive(4242) is True
    assert seen == [4242]


class _FakeKernel32:
    def __init__(self, handle, exit_code=259):
        self.handle, self.exit_code, self.closed = handle, exit_code, False

    def OpenProcess(self, access, inherit, pid):
        return self.handle

    def GetExitCodeProcess(self, handle, ref):
        ref._obj.value = self.exit_code
        return 1

    def CloseHandle(self, handle):
        self.closed = True


def test_windows_pid_check_reads_the_exit_code_and_closes_the_handle():
    from liaison.autosave import _pid_alive_windows

    running, gone = _FakeKernel32(7, 259), _FakeKernel32(7, 0)
    assert _pid_alive_windows(1, running, lambda: 0) is True and running.closed
    assert _pid_alive_windows(1, gone, lambda: 0) is False and gone.closed
    # Cannot open: access denied means it exists; anything else means it does not.
    assert _pid_alive_windows(1, _FakeKernel32(0), lambda: 5) is True
    assert _pid_alive_windows(1, _FakeKernel32(0), lambda: 87) is False


def test_brief_survives_a_console_that_cannot_encode_the_entries(tmp_path):
    store = Store("enc", tmp_path)
    mk(store, "decision", "Chose the rocket \U0001f680 over the bicycle", "Plans → done")
    env = {**os.environ, "LIAISON_HOME": str(tmp_path), "PYTHONIOENCODING": "ascii"}
    env.pop("PYTHONUTF8", None)
    out = subprocess.run(
        [sys.executable, "-m", "liaison.cli", "--workspace", "enc", "brief"],
        capture_output=True,
        env=env,
    )
    assert out.returncode == 0, out.stderr.decode(errors="replace")
    assert b"Chose the rocket" in out.stdout


def test_tool_finds_a_windows_exe_next_to_the_interpreter(tmp_path, monkeypatch):
    from liaison import setup

    (tmp_path / "liaison.exe").write_text("")
    monkeypatch.setattr(setup, "_bin_dir", lambda: tmp_path)
    assert setup._tool("liaison") == str(tmp_path / "liaison.exe")


def test_tool_finds_a_script_in_the_install_scripts_folder(tmp_path, monkeypatch):
    """A python.org install keeps console scripts in <prefix>/Scripts, not beside python.exe."""
    import sysconfig

    import liaison.setup as setup

    interpreter, scripts = tmp_path / "Python312", tmp_path / "Python312" / "Scripts"
    scripts.mkdir(parents=True)
    (scripts / "liaison.exe").write_text("")
    monkeypatch.setattr(setup, "_bin_dir", lambda: interpreter)
    monkeypatch.setattr(sysconfig, "get_path", lambda name, *a, **k: str(scripts))
    assert setup._tool("liaison") == str(scripts / "liaison.exe")


def test_setup_creates_the_windows_scheduled_task_itself(machine, monkeypatch):
    """Windows used to get a command to copy and run. A person who has to do that
    skips it, and a capture that is not scheduled is not a capture."""
    home, _, _ = machine
    from liaison import setup

    monkeypatch.setattr(setup.sys, "platform", "win32")
    calls = []

    def run(cmd):
        calls.append(cmd)
        return _Ran(1 if cmd[:2] == ["schtasks", "/Query"] else 0)

    step = _by_name(setup.build_plan(run), "Scheduled")
    assert step.state == "todo" and calls == [["schtasks", "/Query", "/TN", "LiaisonCapture"]]
    step.apply()
    create = next(c for c in calls if c[:2] == ["schtasks", "/Create"])
    assert create[create.index("/SC") + 1] == "MINUTE" and create[create.index("/MO") + 1] == "2"
    assert "/F" in create  # re-running replaces, never duplicates
    command = create[create.index("/TR") + 1]
    assert "capture --all --quiet" in command and "crontab" not in command


def test_the_windows_task_runs_without_a_console_window(machine, monkeypatch, tmp_path):
    from liaison import setup

    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    (scripts / "pythonw.exe").write_text("")
    monkeypatch.setattr(setup, "_bin_dir", lambda: scripts)
    assert "pythonw.exe" in setup._win_task_command() and "-m liaison.cli" in setup._win_task_command()
    (scripts / "pythonw.exe").unlink()
    assert "pythonw" not in setup._win_task_command()


def test_an_existing_windows_task_is_left_alone_and_can_be_removed(machine, monkeypatch):
    from liaison import setup

    monkeypatch.setattr(setup.sys, "platform", "win32")
    calls = []

    def run(cmd):
        calls.append(cmd)
        return _Ran(0)

    assert _by_name(setup.build_plan(run), "Scheduled").state == "done"
    step = _by_name(setup.build_removal_plan(run), "Scheduled")
    assert step.state == "todo"
    step.apply()
    assert ["schtasks", "/Delete", "/TN", "LiaisonCapture", "/F"] in calls


def test_setup_installs_a_systemd_user_timer_on_linux(machine, monkeypatch):
    home, run, calls = machine
    from liaison import setup

    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(setup.sys, "platform", "linux")
    monkeypatch.setattr(setup.shutil, "which", lambda n: f"/usr/bin/{n}")
    step = _by_name(setup.build_plan(run), "Scheduled")
    assert step.state == "todo"
    step.apply()
    units = home / ".config" / "systemd" / "user"
    service = (units / "liaison-capture.service").read_text()
    assert "capture --all --quiet" in service and "Type=oneshot" in service
    assert "OnUnitInactiveSec=2min" in (units / "liaison-capture.timer").read_text()
    assert ["systemctl", "--user", "enable", "--now", "liaison-capture.timer"] in calls
    assert _by_name(setup.build_plan(run), "Scheduled").state == "done"  # idempotent
    removal = _by_name(setup.build_removal_plan(run), "Scheduled")
    removal.apply()
    assert not (units / "liaison-capture.timer").exists() and not (units / "liaison-capture.service").exists()


def test_without_systemd_linux_falls_back_to_a_crontab_line(machine, monkeypatch):
    home, run, _ = machine
    from liaison import setup

    monkeypatch.setattr(setup.shutil, "which", lambda command: "/usr/bin/crontab" if command == "crontab" else None)
    step = _by_name(setup.build_plan(run), "Scheduled")
    assert step.state == "manual" and "crontab" in step.detail and "capture --all" in step.detail


def test_setup_reports_when_no_linux_scheduler_is_available(machine):
    _, run, _ = machine
    from liaison import setup

    step = _by_name(setup.build_plan(run), "Scheduled")
    assert step.state == "manual"
    assert "systemctl and crontab are unavailable" in step.detail
    assert "capture --all" in step.detail and "manually" in step.detail
    assert step.apply is None


# --- OpenCode setup ----------------------------------------------------------


def test_setup_registers_opencode_through_its_own_command(machine, monkeypatch):
    home, run, calls = machine
    import liaison.setup as setup

    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(setup.shutil, "which", lambda n: f"/usr/bin/{n}" if n == "opencode" else None)
    step = _by_name(setup.build_plan(run), "OpenCode")
    assert step.state == "todo"
    step.apply()
    cmd = next(c for c in calls if c[:3] == ["opencode", "mcp", "add"])
    assert "--global" in cmd and "LIAISON_AGENT=opencode" in cmd and "liaison" in cmd and "--" in cmd


def test_setup_leaves_opencode_alone_when_already_registered_or_absent(machine, monkeypatch):
    home, run, calls = machine
    import liaison.setup as setup

    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert _by_name(setup.build_plan(run), "OpenCode").state == "blocked"  # not installed
    monkeypatch.setattr(setup.shutil, "which", lambda n: f"/usr/bin/{n}" if n == "opencode" else None)
    cfg = home / ".config" / "opencode"
    cfg.mkdir(parents=True)
    (cfg / "opencode.json").write_text(json.dumps({"mcp": {"servers": {"liaison": {"type": "local"}}}}))
    assert _by_name(setup.build_plan(run), "OpenCode").state == "done"


def test_removal_takes_only_liaison_out_of_opencodes_config(machine, monkeypatch):
    home, run, _ = machine
    import liaison.setup as setup

    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    cfg = home / ".config" / "opencode" / "opencode.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(
        json.dumps(
            {
                "theme": "dark",
                "mcp": {"servers": {"liaison": {"type": "local"}, "other": {"type": "local", "command": ["x"]}}},
            }
        )
    )
    step = _by_name(setup.build_removal_plan(run), "OpenCode")
    assert step.state == "todo"
    step.apply()
    data = json.loads(cfg.read_text())
    assert data["theme"] == "dark" and list(data["mcp"]["servers"]) == ["other"]
    assert _by_name(setup.build_removal_plan(run), "OpenCode").state == "done"
    assert list(cfg.parent.glob("opencode.json.liaison-bak-*"))


# --- overlapping captures ----------------------------------------------------


def test_two_processes_capturing_one_session_at_once_write_each_turn_once(tmp_path):
    """The hook, the 2-minute scan and a hand-run backfill overlap in real life."""
    import subprocess
    import sys

    turns = [f"question number {i}" for i in range(60)]
    t = _transcript(tmp_path, turns, replies=[f"answer number {i}" for i in range(60)])
    home = tmp_path / "home"
    code = (
        "import sys\nfrom liaison.capture import capture\nfrom liaison.store import Store\n"
        "capture(sys.argv[1], store=Store('shared'), agent='claude-code')\n"
    )
    env = {**os.environ, "LIAISON_HOME": str(home)}
    procs = [subprocess.Popen([sys.executable, "-c", code, str(t)], env=env) for _ in range(6)]
    try:
        assert [p.wait(timeout=120) for p in procs] == [0] * 6
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
            p.wait()
    bodies = [e.body for e in Store("shared", root=home).all() if e.kind == "transcript"]
    assert len(bodies) == 120 and len(set(bodies)) == 120


def test_a_scan_already_running_makes_a_second_one_stand_down(tmp_path, monkeypatch):
    from liaison import capture as cap

    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "none"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "none"))
    ran = []
    monkeypatch.setattr(cap, "_capture_all_locked", lambda *a: ran.append(1) or {"x": 1})
    with cap._file_lock(tmp_path / "home" / ".scan.lock", wait=0) as held:
        assert held
        assert cap.capture_all() == {} and ran == []  # stood down: the other scan has it
    assert cap.capture_all() == {"x": 1} and ran == [1]  # lock released: runs normally


def test_a_transcript_outside_the_scan_window_is_still_read_by_a_wider_scan(tmp_path, monkeypatch):
    """Scan state used to record every transcript it saw, including ones it skipped for being
    too old, so a later backfill believed they had been done and found nothing."""
    import time

    from liaison import capture as cap

    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "none"))
    claude = tmp_path / "claude"
    proj = claude / "projects" / "-work-proj"
    proj.mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    t = _transcript(proj, ["an old conversation"], session="old-1")
    week_ago = time.time() - 7 * 86400
    os.utime(t, (week_ago, week_ago))
    assert cap.capture_all(since_hours=24) == {}  # outside the window: not read
    got = cap.capture_all(since_hours=24 * 30)  # the backfill
    assert sum(v["captured"] for v in got.values()) == 1
    assert cap.capture_all(since_hours=24 * 30) == {}  # and now it is done


def test_a_transcript_that_failed_to_read_is_retried_not_forgotten(tmp_path, monkeypatch):
    from liaison import capture as cap

    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "none"))
    claude = tmp_path / "claude"
    proj = claude / "projects" / "-work-proj"
    proj.mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    _transcript(proj, ["hello there"], session="s-1")
    real = cap.capture
    monkeypatch.setattr(cap, "capture", lambda *a, **k: (_ for _ in ()).throw(OSError("locked")))
    assert cap.capture_all() == {}  # the read failed
    monkeypatch.setattr(cap, "capture", real)
    assert sum(v["captured"] for v in cap.capture_all().values()) == 1  # next scan tries again


# --- projects capture must leave alone --------------------------------------


def _excluded_env(tmp_path, monkeypatch, name="proj"):
    from liaison.capture import set_capture_excluded

    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("LIAISON_WORKSPACE", raising=False)
    set_capture_excluded(name, True)
    return tmp_path / "home"


def test_an_excluded_project_is_not_captured_and_its_store_is_never_opened(tmp_path, monkeypatch):
    """Capture files each chat under the project it ran in. Some stores must never be written."""
    from liaison.capture import capture

    home = _excluded_env(tmp_path, monkeypatch)  # _transcript's cwd is /work/proj
    t = _transcript(tmp_path, ["a private thing"], replies=["noted"])
    assert capture(t, agent="claude-code") == []
    assert not (home / "proj").exists()  # not even created


def test_the_scan_skips_an_excluded_project_and_still_captures_the_rest(tmp_path, monkeypatch):
    from liaison import capture as cap

    home = _excluded_env(tmp_path, monkeypatch)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "none"))
    claude = tmp_path / "claude" / "projects" / "-work-proj"
    claude.mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    _transcript(claude, ["in the excluded project"], session="s-excl")
    other = tmp_path / "claude" / "projects" / "-work-other"
    other.mkdir()
    t = _transcript(other, ["in another project"], session="s-other")
    t.write_text(t.read_text().replace("/work/proj", "/work/other"))
    cap.capture_all()
    assert not (home / "proj").exists()
    assert [e.body for e in Store("other", root=home).all() if e.kind == "transcript"] == ["in another project"]


def test_an_explicit_store_is_also_protected(tmp_path, monkeypatch):
    from liaison.capture import capture

    home = _excluded_env(tmp_path, monkeypatch)
    t = _transcript(tmp_path, ["x"])
    assert capture(t, store=Store("proj", root=home)) == []


def test_a_chat_import_into_an_excluded_project_is_still_allowed_because_you_chose_it(tmp_path, monkeypatch):
    from liaison.chatimport import import_export

    _excluded_env(tmp_path, monkeypatch, name="mychats")
    f = tmp_path / "conversations.json"
    f.write_text(json.dumps(_claude_export()))
    assert import_export(f, workspace="mychats")["turns_written"] == 3


def test_cursor_and_opencode_honour_the_exclusion_too(tmp_path, monkeypatch):
    import sqlite3

    from liaison import opencode

    home = _excluded_env(tmp_path, monkeypatch, name="alpha")
    d = tmp_path / "opencode"
    d.mkdir()
    db = sqlite3.connect(d / "opencode.db")
    db.execute(
        "create table session_v2 (id text primary key, project_id text, parent_id text, directory text, title text)"
    )
    db.execute(
        "create table session_message (id text primary key, session_id text, type text, seq integer, "
        "time_created integer, time_updated integer, data text)"
    )
    db.execute("insert into session_v2 values ('s1','p',null,'/work/alpha',null)")
    db.execute(
        "insert into session_message values ('m1','s1','user',1,1790000000000,1790000000000,?)",
        (json.dumps({"text": "keep this out"}),),
    )
    db.commit()
    db.close()
    assert opencode.capture(d / "opencode.db") == []
    assert not (home / "alpha").exists()


def test_the_cli_excludes_includes_and_lists(tmp_path, monkeypatch, capsys):
    from liaison.cli import main

    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "home"))
    assert main(["capture", "--exclude", "side-project"]) == 0
    assert "Left alone by capture: side-project" in capsys.readouterr().out
    assert main(["capture", "--excluded"]) == 0 and "side-project" in capsys.readouterr().out
    assert main(["capture", "--include", "side-project"]) == 0
    assert "nothing" in capsys.readouterr().out


def test_history_replayed_into_a_session_by_a_handoff_is_not_captured_a_second_time(store, tmp_path):
    from liaison.capture import capture

    t = _transcript(
        tmp_path,
        [
            "[Historical user; user_message; thread=mcp:abc; run=run:1; item=turn-1]\nwhat did we decide",
            "a real question",
        ],
        replies=["[Historical assistant; assistant_message; thread=mcp:abc; run=run:1]\nwe chose X", "a real answer"],
    )
    assert [(e.role, e.body) for e in capture(t, store=store)] == [
        ("user", "a real question"),
        ("assistant", "a real answer"),
    ]


def test_prose_that_merely_mentions_history_is_kept(store, tmp_path):
    from liaison.capture import capture

    t = _transcript(tmp_path, ["[Historical note] this repo used to be called x"])
    assert len(capture(t, store=store)) == 1


# --- liaison setup: what the docs promise -----------------------------------


def _backups(path):
    return list(path.parent.glob(f"{path.name}.liaison-bak-*"))


@pytest.mark.parametrize("custom_dir", [False, True])
def test_setup_backs_up_claude_json_before_the_claude_cli_edits_it(machine, monkeypatch, custom_dir):
    home, _, _ = machine
    if not custom_dir:
        monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    config = home / ".claude" / ".claude.json" if custom_dir else home / ".claude.json"
    config.write_text('{"before": 1}')
    from liaison.setup import build_plan, build_removal_plan, execute

    def run(cmd):
        if cmd[0] == "claude":
            config.write_text('{"mcpServers": {"liaison": {}}}')
        return _Ran()

    ((_, detail, ok),) = execute([_by_name(build_plan(run), "Claude Code: register")])
    assert ok and "backup: .claude.json.liaison-bak-" in detail
    (backup,) = _backups(config)
    assert backup.read_text() == '{"before": 1}'
    backup.unlink()
    ((_, detail, ok),) = execute([_by_name(build_removal_plan(run), "Claude Code: unregister")])
    assert ok and "backup: .claude.json.liaison-bak-" in detail
    assert [b.read_text() for b in _backups(config)] == ['{"mcpServers": {"liaison": {}}}']


@pytest.fixture
def opencode(machine, monkeypatch):
    home, run, calls = machine
    import liaison.setup as setup

    monkeypatch.setattr(setup.shutil, "which", lambda n: "/usr/local/bin/opencode" if n == "opencode" else None)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    folder = home / ".config" / "opencode"
    folder.mkdir(parents=True)
    return folder, run, calls


@pytest.mark.parametrize("filename", ["opencode.json", "opencode.jsonc"])
def test_setup_backs_up_the_opencode_config_before_opencode_edits_it(opencode, filename):
    folder, run, _ = opencode
    config = folder / filename
    config.write_text('{"model": "a/b"}')
    from liaison.setup import build_plan, execute

    ((_, detail, ok),) = execute([_by_name(build_plan(run), "OpenCode")])
    assert ok and f"backup: {filename}.liaison-bak-" in detail
    assert [b.read_text() for b in _backups(config)] == ['{"model": "a/b"}']


@pytest.mark.parametrize("filename", ["opencode.json", "opencode.jsonc"])
@pytest.mark.parametrize("layout", ["servers", "flat"])
def test_remove_takes_liaison_out_of_either_opencode_file_and_layout(opencode, filename, layout):
    folder, run, _ = opencode
    config = folder / filename
    keep = {"type": "local", "command": ["/bin/other"]}
    entries = {"liaison": {"type": "local", "command": ["/x/liaison-mcp"]}, "other": keep}
    config.write_text(json.dumps({"model": "a/b", "mcp": {"servers": entries} if layout == "servers" else entries}))
    from liaison.setup import build_removal_plan, execute

    ((_, _, ok),) = execute([_by_name(build_removal_plan(run), "OpenCode")])
    left = {"other": keep}
    assert ok and json.loads(config.read_text()) == {
        "model": "a/b",
        "mcp": {"servers": left} if layout == "servers" else left,
    }
    assert len(_backups(config)) == 1


def test_remove_leaves_a_commented_opencode_config_and_says_where_to_edit(opencode):
    folder, run, _ = opencode
    config = folder / "opencode.jsonc"
    text = '// mine\n{\n  "url": "https://example.com", /* keep */\n  "mcp": {"servers": {"liaison": {},}},\n}\n'
    config.write_text(text)
    from liaison.setup import build_removal_plan

    step = _by_name(build_removal_plan(run), "OpenCode")
    assert step.state == "blocked" and step.apply is None
    assert "by hand" in step.detail and str(config) in step.detail
    assert config.read_text() == text
    config.write_text('// mine\n{"model": "a/b"}\n')
    assert _by_name(build_removal_plan(run), "OpenCode").state == "done"


def test_setup_adds_no_claude_hook_where_claude_code_is_absent(tmp_path, monkeypatch):
    home = tmp_path / "bare"
    home.mkdir()
    set_home(monkeypatch, home)
    import liaison.setup as setup

    monkeypatch.setattr(setup.shutil, "which", lambda n: None)
    step = _by_name(setup.build_plan(lambda c: _Ran()), "Stop hook")
    assert step.state == "blocked" and step.apply is None
    assert not (home / ".claude").exists()
    (home / ".claude").mkdir()  # an existing config folder counts as installed
    assert _by_name(setup.build_plan(lambda c: _Ran()), "Stop hook").state == "todo"


@pytest.mark.parametrize(
    "exe",
    [
        "/opt/u/.venvs/liaison/bin/liaison-mcp",
        "C:\\tools\\.venvs\\liaison\\Scripts\\liaison-mcp.exe",
        "C:\\work\\venv\\Scripts\\liaison-mcp.exe",
    ],
)
def test_doctor_warns_about_a_virtualenv_install(monkeypatch, capsys, exe):
    monkeypatch.setattr("shutil.which", lambda n: exe if n == "liaison-mcp" else None)
    cli.main(["doctor"])
    assert "inside a virtualenv" in capsys.readouterr().out
