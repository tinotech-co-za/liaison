"""Project identity: worktrees, markers, aliases, migration and the report.

These are the failures that cost the most and look like nothing: a fresh
session resuming an empty store, and a note recorded into a directory that no
other session will ever open.
"""

from __future__ import annotations

import pytest

from liaison import migrate, registry
from liaison.capture import set_capture_excluded, store_for_capture
from liaison.cli import main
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


# --- pinned folders ----------------------------------------------------------


def _two_folders(tmp_path):
    first, second = tmp_path / "alpha", tmp_path / "beta"
    first.mkdir()
    second.mkdir()
    return first, second


def test_pinning_dot_pins_only_that_folder(tmp_path, monkeypatch, capsys):
    _isolated(tmp_path, monkeypatch)
    alpha, beta = _two_folders(tmp_path)
    monkeypatch.chdir(alpha)
    assert main(["projects", "path", ".", "alpha-proj"]) == 0
    assert f"`{alpha.resolve()}` now resolves to `alpha-proj`." in capsys.readouterr().out
    assert registry.load()["paths"] == {str(alpha.resolve()): "alpha-proj"}
    assert resolve_workspace().name == "alpha-proj"
    monkeypatch.chdir(beta)
    assert resolve_workspace().name == "beta"


def test_a_relative_entry_already_in_the_registry_matches_nowhere(tmp_path, monkeypatch):
    _isolated(tmp_path, monkeypatch)
    alpha, _ = _two_folders(tmp_path)
    registry.save({"paths": {".": "alpha-proj", "alpha": "alpha-proj"}})
    for folder in (alpha, tmp_path):
        monkeypatch.chdir(folder)
        assert resolve_workspace().source != "registry"


def test_unlink_path_removes_a_pin_however_it_was_written(tmp_path, monkeypatch, capsys):
    _isolated(tmp_path, monkeypatch)
    alpha, _ = _two_folders(tmp_path)
    monkeypatch.chdir(alpha)
    registry.link_path(alpha, "alpha-proj")
    assert main(["projects", "unlink-path", "."]) == 0
    assert f"`{alpha.resolve()}`" in capsys.readouterr().out
    assert registry.load()["paths"] == {}
    # An old relative entry can still be cleared by typing it again.
    registry.save({"paths": {".": "alpha-proj"}})
    registry.unlink_path(".")
    assert registry.load()["paths"] == {}


# --- linked names ------------------------------------------------------------


def _project(tmp_path, name):
    folder = tmp_path / name
    (folder / ".git").mkdir(parents=True)
    return folder


def test_a_linked_name_applies_to_the_folder(tmp_path, monkeypatch):
    _isolated(tmp_path, monkeypatch)
    folder = _project(tmp_path, "my-app-v2")
    registry.register_alias("my-app-v2", "my-app")
    resolved = resolve_workspace(folder)
    assert (resolved.name, resolved.source) == ("my-app", "project")
    monkeypatch.chdir(folder)
    assert Store().workspace == "my-app"


@pytest.mark.parametrize("how", ["cwd", "worktree", "marker", "registry", "env", "flag"])
def test_a_linked_name_applies_however_the_name_was_found(how, tmp_path, monkeypatch, capsys):
    _isolated(tmp_path, monkeypatch)
    registry.register_alias("old-name", "new-name")
    folder = tmp_path / "plain"
    args = ["status"]
    if how == "cwd":
        folder = tmp_path / "old-name"
    elif how == "worktree":
        folder = tmp_path / "home" / ".t3" / "worktrees" / "old-name" / "thread"
    folder.mkdir(parents=True)
    if how == "marker":
        (folder / ".liaison-workspace").write_text("old-name\n")
    elif how == "registry":
        registry.link_path(folder, "old-name")
    elif how == "env":
        monkeypatch.setenv("LIAISON_WORKSPACE", "old-name")
    elif how == "flag":
        args = ["--workspace", "old-name", "status"]
    monkeypatch.chdir(folder)
    assert main(args) == 0
    assert "workspace: new-name " in capsys.readouterr().out


def test_linked_names_follow_a_chain(tmp_path, monkeypatch):
    _isolated(tmp_path, monkeypatch)
    registry.register_alias("first", "second")
    registry.register_alias("second", "third")
    assert registry.canonical("first") == "third"
    Store("first").append(Entry(workspace="first", kind="fact", title="kept"))
    assert [(r["source"], r["target"]) for r in migrate.plan()] == [("first", "third")]


def test_linking_the_other_way_round_replaces_the_old_link(tmp_path, monkeypatch):
    _isolated(tmp_path, monkeypatch)
    registry.register_alias("one", "two")
    registry.register_alias("two", "three")
    registry.register_alias("three", "one")
    assert [registry.canonical(n) for n in ("one", "two", "three")] == ["one", "one", "one"]


def test_a_hand_written_alias_loop_changes_nothing(tmp_path, monkeypatch):
    _isolated(tmp_path, monkeypatch)
    registry.save({"aliases": {"one": "two", "two": "one"}})
    assert registry.canonical("one") == "one"
    assert registry.canonical("two") == "two"


def test_a_target_spelled_like_its_alias_is_not_a_loop(tmp_path, monkeypatch):
    _isolated(tmp_path, monkeypatch)
    registry.register_alias("My App", "my-app")
    assert registry.canonical("my_app") == "my-app"
    assert registry.canonical("my-app") == "my-app"


def test_names_without_letters_or_digits_do_not_match_each_other(tmp_path, monkeypatch):
    _isolated(tmp_path, monkeypatch)
    registry.register_alias("\u4e2d\u6587", "somewhere")
    assert registry.canonical("\u65e5\u672c") == "\u65e5\u672c"


# --- linked names and capture exclusions -------------------------------------


def test_linking_an_excluded_project_does_not_switch_capture_back_on(tmp_path, monkeypatch):
    _isolated(tmp_path, monkeypatch)
    set_capture_excluded("my-app-v2", True)
    registry.register_alias("my-app-v2", "my-app")
    folder = _project(tmp_path, "my-app-v2")
    assert store_for_capture(resolve_workspace(folder).name) is None
    set_capture_excluded("my-app", False)
    assert store_for_capture("my-app") is not None
