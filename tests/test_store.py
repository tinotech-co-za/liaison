"""The store keeps what it does not understand.

A store can be written by a newer version, a plugin, or a hand edit. Nothing the
current version does not know about may be dropped when an entry is read and
written again, and an entry that lacks an optional field must never crash a
code path that reads it.
"""

import json

from liaison import migrate, registry
from liaison.handoff import build_brief
from liaison.locate import list_workspaces
from liaison.retrieval import search
from liaison.schema import Entry
from liaison.store import Store


def _write_lines(store, *objects):
    store.root.mkdir(parents=True, exist_ok=True)
    with store.log_path.open("a", encoding="utf-8") as fh:
        for obj in objects:
            fh.write((obj if isinstance(obj, str) else json.dumps(obj)) + "\n")


def _line(**extra):
    base = {
        "id": "aaaaaaaaaaaa",
        "workspace": "proj",
        "kind": "fact",
        "title": "A fact",
        "body": "with a body",
        "created_at": "2026-10-01T10:00:00+00:00",
    }
    base.update(extra)
    return base


# --- repeated ids ---------------------------------------------------------------


def test_entries_made_in_the_same_clock_tick_get_different_ids(monkeypatch):
    """Windows ticks about every 16 ms; two entries written back to back must not collide."""
    import liaison.schema as schema

    monkeypatch.setattr(schema.time, "time_ns", lambda: 1)
    stamp = "2026-01-01T00:00:00+00:00"
    a = Entry(workspace="p", kind="fact", title="same", body="same", created_at=stamp)
    b = Entry(workspace="p", kind="fact", title="same", body="same", created_at=stamp)
    assert a.id != b.id


def test_a_duplicated_line_in_the_log_is_one_entry(tmp_path):
    s = Store("dup", root=tmp_path)
    e = s.append(Entry(workspace="dup", kind="fact", title="once"))
    with s.log_path.open("a", encoding="utf-8") as fh:
        fh.write(e.model_dump_json() + "\n")
    assert len(s.all()) == 1


# --- unknown fields round trip --------------------------------------------------


def test_unknown_fields_survive_a_read_and_a_rewrite(tmp_path):
    s = Store("proj", root=tmp_path)
    _write_lines(
        s,
        _line(
            x_custom="kept",
            x_number=7,
            x_flag=True,
            x_nested={"a": [1, 2, {"b": None}], "c": "d"},
            x_list=["one", "two"],
        ),
    )
    (entry,) = s.all()
    assert entry.x_custom == "kept"
    assert entry.model_extra["x_nested"] == {"a": [1, 2, {"b": None}], "c": "d"}

    again = json.loads(entry.model_dump_json())
    for key, value in json.loads(
        json.dumps(
            _line(
                x_custom="kept",
                x_number=7,
                x_flag=True,
                x_nested={"a": [1, 2, {"b": None}], "c": "d"},
                x_list=["one", "two"],
            )
        )
    ).items():
        assert again[key] == value, key


def test_unknown_provenance_keys_survive_too(tmp_path):
    s = Store("proj", root=tmp_path)
    _write_lines(s, _line(provenance={"author": "me", "agent": "codex", "x_host": "laptop"}))
    (entry,) = s.all()
    assert entry.provenance.agent == "codex"
    assert json.loads(entry.model_dump_json())["provenance"]["x_host"] == "laptop"


def test_model_copy_keeps_unknown_fields(tmp_path):
    s = Store("proj", root=tmp_path)
    _write_lines(s, _line(x_custom="kept"))
    (entry,) = s.all()
    moved = entry.model_copy(update={"workspace": "elsewhere"})
    assert moved.workspace == "elsewhere" and moved.x_custom == "kept"
    assert json.loads(moved.model_dump_json())["x_custom"] == "kept"


def test_migrate_apply_keeps_unknown_fields(tmp_path):
    base = tmp_path / "stores"
    source = Store("old-name", base)
    _write_lines(source, _line(workspace="old-name", x_custom="kept", provenance={"author": "me", "x_host": "laptop"}))
    registry.register_alias("old-name", "new-name", base)
    rows = migrate.plan(base)
    assert [(r["source"], r["target"]) for r in rows] == [("old-name", "new-name")]
    assert migrate.apply(rows, base)["copied"] == 1

    (moved,) = Store("new-name", base).all()
    assert moved.workspace == "new-name"
    assert moved.x_custom == "kept"
    assert moved.provenance.x_host == "laptop"
    assert len(Store("old-name", base).all()) == 1  # the source is never touched
    assert migrate.apply(migrate.plan(base), base)["copied"] == 0  # and a rerun adds nothing


def test_an_entry_written_with_a_new_field_reads_back_with_it(tmp_path):
    s = Store("proj", root=tmp_path)
    s.append(Entry(workspace="proj", kind="decision", title="Chose X", x_custom="stamped"))
    (entry,) = Store("proj", root=tmp_path).all()
    assert entry.x_custom == "stamped"


# --- bad lines ------------------------------------------------------------------


def test_a_line_with_an_unknown_kind_is_skipped_but_stays_in_the_file(tmp_path):
    s = Store("proj", root=tmp_path)
    odd = _line(id="bbbbbbbbbbbb", kind="from-the-future")
    _write_lines(s, _line(), odd, "this is not json")
    assert [e.id for e in s.all()] == ["aaaaaaaaaaaa"]
    raw = s.log_path.read_text(encoding="utf-8").splitlines()
    assert json.loads(raw[1]) == odd and raw[2] == "this is not json"


# --- optional fields ------------------------------------------------------------


def test_the_smallest_possible_line_loads_with_defaults(tmp_path):
    s = Store("proj", root=tmp_path)
    _write_lines(s, {"workspace": "proj", "kind": "decision", "title": "Bare"})
    (entry,) = s.all()
    assert entry.id and entry.created_at
    assert entry.body == "" and entry.tags == [] and entry.also_supersedes == []
    assert entry.status is None and entry.review_days is None and entry.role is None
    assert entry.provenance.author == "unknown"


def test_every_reader_copes_with_entries_that_have_no_extra_fields(tmp_path):
    s = Store("proj", root=tmp_path)
    _write_lines(
        s,
        {"workspace": "proj", "kind": "decision", "title": "Bare decision", "body": "reason"},
        {"workspace": "proj", "kind": "state", "title": "Bare state", "status": "current"},
        {"workspace": "proj", "kind": "fact", "title": "Old bare fact", "created_at": "2025-01-01T00:00:00+00:00"},
    )
    assert s.stats()["entries"] == 3
    assert "Bare decision" in build_brief(s)
    assert [e.title for e in s.needs_review()] == ["Old bare fact"]
    assert search(s.all(), "bare decision")[0][0].title == "Bare decision"
    assert all(e.to_markdown().startswith("---") for e in s.all())
    assert s.live(where=lambda e: e.kind == "fact")[0].title == "Old bare fact"


def test_the_workspace_listing_ignores_stray_files_in_the_store_root(tmp_path):
    s = Store("proj", root=tmp_path)
    s.append(Entry(workspace="proj", kind="fact", title="real"))
    (tmp_path / "notes.txt").write_text("not a store")
    (tmp_path / "empty-dir").mkdir()
    assert [w["name"] for w in list_workspaces(tmp_path)] == ["proj"]


# --- the markdown mirror --------------------------------------------------------


def test_the_markdown_mirror_emits_unknown_scalars_sorted_after_tags(tmp_path):
    entry = Entry(
        workspace="proj",
        kind="fact",
        title="Mirror",
        tags=["a"],
        status="current",
        x_zeta="last",
        x_alpha="first",
        x_count=3,
        x_ratio=0.5,
        x_flag=False,
    )
    lines = entry.to_markdown().splitlines()
    head = lines[: lines.index("---", 1)]
    assert head.index("tags: [a]") + 1 == head.index("x_alpha: first")
    keys = [ln.split(":")[0] for ln in head if ln.startswith("x_")]
    assert keys == ["x_alpha", "x_count", "x_flag", "x_ratio", "x_zeta"]
    assert "x_flag: false" in head and "x_count: 3" in head and "x_ratio: 0.5" in head
    assert head.index("x_zeta: last") < head.index("status: current")


def test_the_markdown_mirror_leaves_out_nested_values_and_keeps_the_frontmatter_intact(tmp_path):
    entry = Entry(
        workspace="proj",
        kind="fact",
        title="Mirror",
        x_nested={"a": 1},
        x_list=[1, 2],
        x_none=None,
        x_text="two\nlines\n---\ninjected: yes",
    )
    lines = entry.to_markdown().splitlines()
    assert lines[0] == "---"
    close = lines.index("---", 1)
    head = lines[:close]
    assert not any(ln.startswith(("x_nested", "x_list", "x_none")) for ln in head)
    assert "x_text: two lines --- injected: yes" in head
    assert "injected: yes" not in head


def test_the_markdown_mirror_skips_a_key_that_is_not_a_plain_name(tmp_path):
    entry = Entry(workspace="proj", kind="fact", title="Mirror", **{"bad key: x": "v", "x_ok": "v"})
    head = entry.to_markdown().split("---")[1]
    assert "x_ok: v" in head and "bad key" not in head


def test_a_stored_entry_gets_its_unknown_scalar_in_the_written_mirror(tmp_path):
    s = Store("proj", root=tmp_path)
    s.append(Entry(workspace="proj", kind="fact", title="Mirror me", x_custom="stamped"))
    (mirror,) = s.md_dir.glob("*.md")
    assert "x_custom: stamped" in mirror.read_text(encoding="utf-8")


def test_a_plain_entry_mirror_has_no_extra_lines(tmp_path):
    entry = Entry(workspace="proj", kind="fact", title="Plain", tags=["t"])
    head = entry.to_markdown().split("---")[1].strip().splitlines()
    assert [ln.split(":")[0] for ln in head] == ["id", "kind", "title", "tags", "provenance", "created_at"]
