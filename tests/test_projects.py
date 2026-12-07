"""Project identity: worktrees, markers, aliases, migration and the report.

These are the failures that cost the most and look like nothing: a fresh
session resuming an empty store, and a note recorded into a directory that no
other session will ever open.
"""

from __future__ import annotations

import pytest

from liaison import migrate, registry
from liaison.report import render, store_report
from liaison.schema import Entry
from liaison.store import Store, resolve_workspace

# --- resolution ---------------------------------------------------------------


def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "liaison"))
    monkeypatch.delenv("LIAISON_WORKSPACE", raising=False)


def test_a_t3_worktree_resolves_to_its_project(tmp_path, monkeypatch):
    _isolated(tmp_path, monkeypatch)
    thread = tmp_path / "home" / ".t3" / "worktrees" / "my-project" / "t3-abc123"
    thread.mkdir(parents=True)
    (thread / "AGENTS.md").write_text("rules")
    monkeypatch.chdir(thread)
    resolved = resolve_workspace()
    assert resolved.name == "my-project"
    assert resolved.source == "worktree"


def test_a_linked_git_worktree_resolves_to_the_main_repository(tmp_path, monkeypatch):
    _isolated(tmp_path, monkeypatch)
    repo = tmp_path / "src" / "product"
    (repo / ".git" / "worktrees" / "feat").mkdir(parents=True)
    worktree = tmp_path / "elsewhere" / "feat"
    worktree.mkdir(parents=True)
    (worktree / ".git").write_text(f"gitdir: {repo / '.git' / 'worktrees' / 'feat'}\n")
    (worktree / "AGENTS.md").write_text("rules")
    monkeypatch.chdir(worktree)
    resolved = resolve_workspace()
    assert resolved.name == "product"
    assert resolved.source == "worktree"


def test_a_workspace_marker_names_the_project(tmp_path, monkeypatch):
    _isolated(tmp_path, monkeypatch)
    folder = tmp_path / "work" / "2026-11-10-notes-folder"
    (folder / ".liaison").mkdir(parents=True)
    (folder / ".liaison" / "workspace").write_text("My-Project\n")
    (folder / "BRIEF.md").write_text("...")
    monkeypatch.chdir(folder)
    resolved = resolve_workspace()
    assert resolved.name == "My-Project"
    assert resolved.source == "marker"


def test_the_flat_marker_file_works_too(tmp_path, monkeypatch):
    _isolated(tmp_path, monkeypatch)
    folder = tmp_path / "item"
    folder.mkdir()
    (folder / ".liaison-workspace").write_text("# pinned by an operator\nmy-project\n")
    monkeypatch.chdir(folder)
    assert resolve_workspace().name == "my-project"


def test_the_environment_still_beats_a_marker(tmp_path, monkeypatch):
    _isolated(tmp_path, monkeypatch)
    folder = tmp_path / "item"
    (folder / ".liaison").mkdir(parents=True)
    (folder / ".liaison" / "workspace").write_text("from-marker")
    monkeypatch.chdir(folder)
    monkeypatch.setenv("LIAISON_WORKSPACE", "from-env")
    assert resolve_workspace().name == "from-env"


def test_a_registered_path_overrides_the_directory_name(tmp_path, monkeypatch):
    _isolated(tmp_path, monkeypatch)
    folder = tmp_path / "odd-checkout"
    folder.mkdir()
    (folder / "AGENTS.md").write_text("rules")
    registry.link_path(folder, "the-real-project")
    monkeypatch.chdir(folder)
    resolved = resolve_workspace()
    assert resolved.name == "the-real-project"
    assert resolved.source == "registry"


def test_an_alias_resolves_to_the_canonical_store(tmp_path, monkeypatch):
    _isolated(tmp_path, monkeypatch)
    from liaison.locate import resolve

    Store("my-project", tmp_path / "liaison").append(Entry(workspace="my-project", kind="fact", title="one"))
    registry.register_alias("Quarterly Planning", "my-project")
    found = resolve("quarterly planning", tmp_path / "liaison")
    assert [w["name"] for w in found] == ["my-project"]


# --- migration ----------------------------------------------------------------


def test_migration_uses_a_registered_alias(tmp_path, monkeypatch):
    _isolated(tmp_path, monkeypatch)
    base = tmp_path / "liaison"
    Store("old-name", base).append(Entry(workspace="old-name", kind="fact", title="kept"))
    registry.register_alias("old-name", "new-name", base)
    rows = migrate.plan(base)
    assert [(r["source"], r["target"]) for r in rows] == [("old-name", "new-name")]
    migrate.apply(rows, base)
    assert [e.title for e in Store("new-name", base).all()] == ["kept"]


# --- report ------------------------------------------------------------------


def test_the_report_makes_stranded_notes_visible(tmp_path, monkeypatch):
    _isolated(tmp_path, monkeypatch)
    base = tmp_path / "liaison"
    Store("my-project", base).append(Entry(workspace="my-project", kind="decision", title="A real decision"))
    Store("t3-deadbeef", base).append(Entry(workspace="t3-deadbeef", kind="decision", title="A stranded decision"))
    Store("t3-deadbeef", base).append(Entry(workspace="t3-deadbeef", kind="transcript", title="raw", role="user"))

    report = store_report(base)
    assert report["curated"] == 2
    assert report["reachable_by_name"] == 1
    assert report["curated_by_class"]["worktree/thread"] == 1
    assert report["raw_share"] == pytest.approx(1 / 3, abs=0.01)
    assert "reachable by project name: 1" in render(report)


def test_duplicate_and_stale_state_counts(tmp_path, monkeypatch):
    _isolated(tmp_path, monkeypatch)
    base = tmp_path / "liaison"
    s = Store("p", base)
    s.append(Entry(workspace="p", kind="state", title="same", status="current"))
    s.append(Entry(workspace="p", kind="state", title="same", status="current"))
    report = store_report(base)
    assert report["duplicate_kind_title"] == 1
    assert report["current_states"] == 2
