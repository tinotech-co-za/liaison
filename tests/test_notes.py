"""Writing notes: one note per retry, one live state per workstream."""

from __future__ import annotations

import pytest

from liaison import notes
from liaison.handoff import build_brief
from liaison.retrieval import search
from liaison.schema import Entry
from liaison.store import Store


@pytest.fixture
def ns(tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "p")
    return Store("p", tmp_path)


def test_the_same_note_twice_is_written_once(ns):
    first, dup = notes.record(ns, kind="decision", title="Use method 60", body="because")
    assert dup is None
    second, dup = notes.record(ns, kind="decision", title="Use method 60", body="because")
    assert dup is not None and second.id == first.id
    assert len([e for e in ns.all() if e.kind == "decision"]) == 1


def test_dedupe_can_be_switched_off(ns, monkeypatch):
    monkeypatch.setenv("LIAISON_DEDUPE_SECONDS", "0")
    notes.record(ns, kind="fact", title="same", body="same")
    _, dup = notes.record(ns, kind="fact", title="same", body="same")
    assert dup is None
    assert len([e for e in ns.all() if e.kind == "fact"]) == 2


def test_a_different_body_is_not_a_duplicate(ns):
    notes.record(ns, kind="fact", title="same", body="one")
    _, dup = notes.record(ns, kind="fact", title="same", body="two")
    assert dup is None


def test_a_new_state_retires_the_previous_ones(ns):
    notes.record(ns, kind="state", title="one")
    notes.record(ns, kind="state", title="two")
    live = [e for e in ns.live(kinds=["state"])]
    assert [e.title for e in live] == ["two"]


def test_states_on_different_subjects_do_not_retire_each_other(ns):
    notes.record(ns, kind="state", title="payments one", subject="payments")
    notes.record(ns, kind="state", title="report one", subject="report")
    notes.record(ns, kind="state", title="payments two", subject="payments")
    live = {e.title for e in ns.live(kinds=["state"])}
    assert live == {"payments two", "report one"}


def test_an_unscoped_state_does_not_retire_a_scoped_one(ns):
    notes.record(ns, kind="state", title="payments", subject="payments")
    notes.record(ns, kind="state", title="where the project stands")
    notes.record(ns, kind="state", title="where it stands now")
    live = {e.title for e in ns.live(kinds=["state"])}
    assert live == {"payments", "where it stands now"}


def test_a_forked_state_is_healed_by_the_next_write(ns):
    """Two sessions appending at once each retire the state they read, leaving
    two live branches. The next write must retire every branch, not one."""
    ns.append(Entry(workspace="p", kind="state", title="branch a", status="current"))
    ns.append(Entry(workspace="p", kind="state", title="branch b", status="current"))
    assert len(ns.live(kinds=["state"])) == 2
    notes.record(ns, kind="state", title="the truth")
    assert [e.title for e in ns.live(kinds=["state"])] == ["the truth"]


def test_a_heartbeat_is_recorded_but_never_briefed_or_searched(ns):
    notes.record(ns, kind="heartbeat", title="Watcher cycle: completed (no change)")
    notes.record(ns, kind="decision", title="Payments move to AcmePay")
    assert any(e.kind == "heartbeat" for e in ns.all())
    assert "Watcher cycle" not in build_brief(ns)
    hits = search(ns.all(), "watcher cycle no change")
    assert all(e.kind != "heartbeat" for e, _ in hits)
    explicit = search(ns.all(), "watcher cycle", kinds=["heartbeat"])
    assert explicit and explicit[0][0].kind == "heartbeat"


def test_the_cli_and_the_mcp_tool_agree_about_duplicates(tmp_path, monkeypatch, capsys):
    from liaison.cli import main

    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "p")
    assert main(["note", "state", "step one"]) == 0
    first = capsys.readouterr().out
    assert main(["note", "state", "step one"]) == 0
    second = capsys.readouterr().out
    assert "already recorded" in second
    assert first.split()[0] in second
