"""Plugins: discovery, isolation and the pieces a plugin can touch.

Every test injects fake entry points, so nothing needs installing. The rest of
the suite runs with plugins off (see conftest.py).
"""

import argparse
import asyncio
import json
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from liaison import cli, notes, plugins, server
from liaison.schema import Entry
from liaison.store import Store


def ep(name, fn, dist="liaison-fake", version="1.0"):
    return SimpleNamespace(
        name=name,
        load=lambda: fn,
        dist=SimpleNamespace(metadata={"Name": dist}, version=version),
    )


def broken_ep(name, exc):
    def load():
        raise exc

    return SimpleNamespace(name=name, load=load, dist=None)


@pytest.fixture
def load(monkeypatch, tmp_path):
    """Load fake plugins into a fresh registry; plugins are on again for this test."""
    monkeypatch.delenv("LIAISON_NO_PLUGINS", raising=False)
    monkeypatch.setenv("LIAISON_AUTOSAVE", "off")
    # Generous, so a loaded runner never abandons a handler that is meant to finish.
    # Tests about the deadline set their own.
    monkeypatch.setenv("LIAISON_PLUGIN_TIMEOUT", "30")
    plugins.reset()
    server._RECORDER = None

    def go(*eps, surface="cli", disable=False):
        plugins.load_plugins(surface, entry_points=list(eps), disable=disable)

    yield go
    plugins.reset()
    server._RECORDER = None


def names(status="loaded"):
    return [r["name"] for r in plugins.summary() if r["status"].startswith(status)]


def log_text(tmp_path=None):
    path = Path(os.environ["LIAISON_HOME"]) / "plugins.log"
    return path.read_text(encoding="utf-8") if path.exists() else ""


# --- discovery -------------------------------------------------------------------


def test_nothing_loads_just_by_importing_liaison(tmp_path):
    import os
    import subprocess

    code = "import liaison.cli, liaison.server, liaison.store, liaison.plugins as p; print(p.REGISTRY.loaded)"
    env = {**os.environ, "LIAISON_HOME": str(tmp_path)}
    env.pop("LIAISON_NO_PLUGINS", None)
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and out.stdout.strip() == "False"


def test_plugins_load_in_name_order_whatever_order_they_are_found_in(load):
    order = []
    load(
        ep("zeta", lambda api: order.append("zeta")),
        ep("alpha", lambda api: order.append("alpha")),
        ep("mid", lambda api: order.append("mid")),
    )
    assert order == ["alpha", "mid", "zeta"]
    assert names() == ["alpha", "mid", "zeta"]


def test_a_second_plugin_with_the_same_name_is_reported_and_skipped(load):
    seen = []
    load(
        ep("same", lambda api: seen.append("a"), dist="a-dist"),
        ep("same", lambda api: seen.append("b"), dist="b-dist"),
    )
    assert seen == ["a"]
    rows = plugins.summary()
    assert [r["status"].split(":")[0] for r in rows] == ["loaded", "skipped"]
    assert "already uses this name" in rows[1]["status"]


def test_loading_happens_once_per_process(load):
    count = []
    load(ep("once", lambda api: count.append(1)))
    plugins.load_plugins("cli", entry_points=[ep("twice", lambda api: count.append(2))])
    assert count == [1] and names() == ["once"]


def test_the_environment_variable_switches_every_plugin_off(load, monkeypatch):
    monkeypatch.setenv("LIAISON_NO_PLUGINS", "1")
    ran = []
    load(ep("a", lambda api: ran.append(1)))
    assert ran == [] and plugins.summary() == [] and plugins.REGISTRY.off
    assert "turned off" in plugins.render_summary()


@pytest.mark.parametrize("value", ["0", "false", "no", ""])
def test_a_false_looking_value_leaves_plugins_on(load, monkeypatch, value):
    monkeypatch.setenv("LIAISON_NO_PLUGINS", value)
    load(ep("a", lambda api: None))
    assert names() == ["a"]


def test_the_flag_switches_plugins_off_for_one_run(load):
    ran = []
    load(ep("a", lambda api: ran.append(1)), disable=True)
    assert ran == [] and plugins.REGISTRY.off


def test_the_flag_is_read_from_the_raw_arguments_before_the_command():
    assert plugins.strip_no_plugins_flag(["--no-plugins", "status"]) == (["status"], True)
    assert plugins.strip_no_plugins_flag(["--workspace", "w", "--no-plugins", "status"]) == (
        ["--workspace", "w", "status"],
        True,
    )
    # after the command it belongs to the command, not to Liaison
    assert plugins.strip_no_plugins_flag(["note", "fact", "t", "--no-plugins"]) == (
        ["note", "fact", "t", "--no-plugins"],
        False,
    )
    # a workspace that happens to be called like the flag is a value, not the flag
    assert plugins.strip_no_plugins_flag(["--workspace", "--no-plugins", "status"])[1] is False


def test_named_plugins_can_be_switched_off_individually(load, monkeypatch):
    monkeypatch.setenv("LIAISON_PLUGINS_DISABLE", "b, c")
    ran = []
    load(*[ep(n, lambda api, n=n: ran.append(n)) for n in "abc"])
    assert ran == ["a"]
    assert [r["status"] for r in plugins.summary()][1:] == ["disabled (LIAISON_PLUGINS_DISABLE)"] * 2


def test_unreadable_metadata_is_one_recorded_failure_not_a_crash(load, monkeypatch):
    def boom(group):
        raise OSError("metadata store unreadable")

    monkeypatch.setattr(plugins, "_entry_points", boom)
    plugins.load_plugins("cli")
    (row,) = plugins.summary()
    assert row["name"] == "<discovery>" and "unreadable" in row["status"]


# --- a plugin that fails -----------------------------------------------------------


def test_a_plugin_that_cannot_be_imported_is_skipped_and_the_others_load(load, tmp_path):
    load(broken_ep("bad", ImportError("no module named closed_dep")), ep("good", lambda api: None))
    assert names() == ["good"]
    bad = next(r for r in plugins.summary() if r["name"] == "bad")
    assert bad["status"].startswith("skipped: ImportError") and "closed_dep" in bad["status"]
    assert "bad: ImportError" in log_text(tmp_path)


def test_registration_is_all_or_nothing(load):
    def half(api):
        api.on("after_append", lambda ctx: None)
        api.add_command("ghost", run=lambda a: 0)
        api.add_tool(lambda: "x", name="ghost_tool")
        raise RuntimeError("boom after registering")

    load(ep("half", half))
    rec = plugins.REGISTRY.records[0]
    assert rec.status == "skipped" and not rec.hooks and not rec.commands and not rec.tools
    assert plugins.emit("after_append", entry=None, store=None, origin="local") == []


def test_a_plugin_that_calls_sys_exit_is_skipped_not_obeyed(load):
    def quits(api):
        raise SystemExit(3)

    load(ep("quits", quits), ep("fine", lambda api: None))
    assert names() == ["fine"]
    assert "SystemExit" in plugins.render_summary()


def test_a_plugin_built_for_another_api_is_skipped_with_both_numbers(load):
    def future(api):
        pass

    future.liaison_api = 2
    load(ep("future", future))
    (row,) = plugins.summary()
    assert row["status"].startswith("skipped") and "API 2" in row["status"] and "provides 1" in row["status"]
    assert row["api"] == 2


def test_require_refuses_a_newer_api_than_this_liaison_has(load):
    load(ep("needs", lambda api: api.require(plugins.API_VERSION + 1)))
    (row,) = plugins.summary()
    assert row["status"].startswith("skipped") and "needs plugin API" in row["status"]


def test_require_accepts_the_current_api(load):
    load(ep("fine", lambda api: api.require(plugins.API_VERSION)))
    assert names() == ["fine"]


def test_a_misspelt_event_fails_that_plugin_at_load_time(load):
    load(ep("typo", lambda api: api.on("befor_append", lambda ctx: None)))
    (row,) = plugins.summary()
    assert row["status"].startswith("skipped: ValueError") and "unknown event" in row["status"]


def test_a_module_with_a_register_function_works_as_an_entry_point(load):
    ran = []
    module = SimpleNamespace(register=lambda api: ran.append(api.name))
    load(ep("asmodule", module))
    assert ran == ["asmodule"]


# --- hooks -----------------------------------------------------------------------


def test_a_handler_that_raises_never_stops_the_write(load, tmp_path):
    def register(api):
        api.on("before_append", lambda ctx: 1 / 0)
        api.on("after_append", lambda ctx: 1 / 0)

    load(ep("crashy", register))
    store = Store("w", tmp_path)
    saved = store.append(Entry(workspace="w", kind="fact", title="still written"))
    assert [e.title for e in store.all()] == ["still written"] and saved.id
    assert plugins.REGISTRY.records[0].total_failures == 2
    assert "ZeroDivisionError" in log_text(tmp_path)


def test_a_handler_is_switched_off_after_three_failures_in_a_row(load, tmp_path):
    calls = []

    def register(api):
        def bad(ctx):
            calls.append(1)
            raise RuntimeError("no")

        api.on("after_append", bad)

    load(ep("crashy", register))
    store = Store("w", tmp_path)
    for i in range(6):
        store.append(Entry(workspace="w", kind="fact", title=f"n{i}"))
    assert len(calls) == plugins.MAX_FAILURES
    assert "switched off" in log_text(tmp_path)


def test_a_success_resets_the_failure_count(load, tmp_path):
    state = {"n": 0}

    def register(api):
        def flaky(ctx):
            state["n"] += 1
            if state["n"] % 3 != 0:
                raise RuntimeError("sometimes")

        api.on("after_append", flaky)

    load(ep("flaky", register))
    store = Store("w", tmp_path)
    for i in range(12):
        store.append(Entry(workspace="w", kind="fact", title=f"n{i}"))
    assert state["n"] == 12  # never reached three in a row


def test_note_duplicate_can_skip_a_matching_candidate(load, tmp_path):
    source = "one"

    def register(api):
        @api.on("note_duplicate")
        def same_source(ctx):
            assert ctx.kind == "fact" and ctx.store is store
            return ctx.candidate.x_source == source

        @api.on("before_append")
        def stamp(ctx):
            return ctx.entry.model_copy(update={"x_source": source})

    load(ep("sources", register))
    store = Store("w", tmp_path)
    first, _ = notes.record(store, kind="fact", title="One result")
    source = "two"
    second, duplicate = notes.record(store, kind="fact", title="One result")
    assert second.id != first.id and duplicate is None
    source = "one"
    reused, duplicate = notes.record(store, kind="fact", title="One result")
    assert reused.id == first.id and duplicate == reused
    assert [entry.x_source for entry in store.all()] == ["one", "two"]


def test_before_append_may_replace_the_entry_and_the_replacement_is_what_is_written(load, tmp_path):
    def register(api):
        @api.on("before_append")
        def stamp(ctx):
            return ctx.entry.model_copy(update={"title": ctx.entry.title + " (stamped)", "x_custom": "yes"})

    load(ep("stamper", register))
    store = Store("w", tmp_path)
    store.append(Entry(workspace="w", kind="fact", title="t"))
    (got,) = store.all()
    assert got.title == "t (stamped)" and got.x_custom == "yes"
    assert "x_custom: yes" in next(store.md_dir.glob("*.md")).read_text(encoding="utf-8")


def test_before_append_handlers_run_in_plugin_order_and_see_each_others_changes(load, tmp_path):
    def first(api):
        api.on("before_append", lambda ctx: ctx.entry.model_copy(update={"title": ctx.entry.title + "1"}))

    def second(api):
        api.on("before_append", lambda ctx: ctx.entry.model_copy(update={"title": ctx.entry.title + "2"}))

    load(ep("b-second", second), ep("a-first", first))
    store = Store("w", tmp_path)
    store.append(Entry(workspace="w", kind="fact", title="t"))
    assert store.all()[0].title == "t12"


def test_before_append_returning_something_else_is_ignored_and_counted(load, tmp_path):
    load(ep("odd", lambda api: api.on("before_append", lambda ctx: "not an entry")))
    store = Store("w", tmp_path)
    store.append(Entry(workspace="w", kind="fact", title="kept as is"))
    assert [e.title for e in store.all()] == ["kept as is"]
    assert plugins.REGISTRY.records[0].total_failures == 1


def test_after_append_sees_the_entry_the_store_and_where_the_write_came_from(load, tmp_path):
    seen = []
    load(
        ep(
            "watch",
            lambda api: api.on(
                "after_append", lambda ctx: seen.append((ctx.entry.title, ctx.origin, ctx.store.workspace))
            ),
        )
    )
    store = Store("w", tmp_path)
    store.append(Entry(workspace="w", kind="fact", title="one"))
    store.append(Entry(workspace="w", kind="fact", title="two"), origin="elsewhere")
    assert seen == [("one", "local", "w"), ("two", "elsewhere", "w")]


def test_notes_and_supersede_through_the_server_reach_the_hooks(load, tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "w")
    seen = []
    load(ep("watch", lambda api: api.on("after_append", lambda ctx: seen.append((ctx.entry.kind, ctx.origin)))))
    out = server.liaison_note(kind="fact", title="hello")
    server.liaison_supersede(entry_id=out.split("`")[1], title="hello again")
    assert [k for k, _ in seen if k == "fact"] == ["fact", "fact"]


@pytest.fixture
def hang():
    """A handler body that blocks until teardown. `finished` is set only if it ever returns."""
    release, finished = threading.Event(), threading.Event()

    def block(ctx):
        release.wait(30)
        finished.set()

    yield SimpleNamespace(block=block, finished=finished)
    release.set()


def test_a_slow_bounded_handler_is_abandoned_at_the_deadline(load, hang, monkeypatch):
    # The one wall-clock check: the ceiling is far above the deadline and far below the hang.
    monkeypatch.setenv("LIAISON_PLUGIN_TIMEOUT", "0.3")

    def register(api):
        api.on("status_lines", lambda ctx: "from the quick one")
        api.on("status_lines", hang.block)

    load(ep("slow", register))
    started = time.monotonic()
    lines = plugins.emit_lines("status_lines", store=None)
    took = time.monotonic() - started
    assert not hang.finished.is_set(), "emit waited for the handler to finish"
    assert took < 10, f"waited {took:.1f}s for a 0.3s deadline"
    assert lines == ["from the quick one"]
    assert plugins.REGISTRY.records[0].total_failures == 1
    assert "took too long and was abandoned" in log_text()


def test_bounded_handlers_run_in_parallel(load):
    together = threading.Barrier(4, timeout=10)  # breaks if they run one after another

    def meet(ctx):
        together.wait()
        return "met"

    def register(api):
        for _ in range(4):
            api.on("status_lines", meet)

    load(ep("meet", register))
    assert plugins.emit_lines("status_lines", store=None) == ["met"] * 4


def test_slow_handlers_share_one_deadline_not_one_each(load, hang, monkeypatch):
    now, waits = [100.0], []

    class Thread(threading.Thread):
        def join(self, timeout=None):  # spend the whole wait on a fake clock, instantly
            waits.append(timeout)
            now[0] += timeout

    def register(api):
        for _ in range(4):
            api.on("status_lines", hang.block)

    load(ep("slow", register))
    monkeypatch.setenv("LIAISON_PLUGIN_TIMEOUT", "0.3")
    monkeypatch.setattr(plugins, "threading", SimpleNamespace(Thread=Thread, RLock=threading.RLock))
    monkeypatch.setattr(plugins, "time", SimpleNamespace(monotonic=lambda: now[0], strftime=time.strftime))
    assert plugins.emit_lines("status_lines", store=None) == []
    assert waits == pytest.approx([0.3, 0, 0, 0])
    assert plugins.REGISTRY.records[0].total_failures == 4


def test_a_bounded_handler_that_raises_systemexit_is_contained(load):
    def register(api):
        def quits(ctx):
            raise SystemExit(1)

        api.on("status_lines", quits)

    load(ep("quits", register))
    assert plugins.emit_lines("status_lines", store=None) == []


def test_status_lines_accept_a_string_or_a_list_and_ignore_other_values(load):
    def register(api):
        api.on("status_lines", lambda ctx: "one line")
        api.on("status_lines", lambda ctx: ["two", "", "three"])
        api.on("status_lines", lambda ctx: 42)
        api.on("status_lines", lambda ctx: None)

    load(ep("lines", register))
    assert plugins.emit_lines("status_lines", store=None) == ["one line", "two", "three"]


def test_status_lines_reach_the_status_tool_and_the_status_command(load, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "w")
    load(ep("extra", lambda api: api.on("status_lines", lambda ctx: f"extra: {ctx.store.workspace}")))
    assert "extra: w" in server.liaison_status()
    assert cli.main(["status"]) == 0
    assert "extra: w" in capsys.readouterr().out


def test_before_resume_adds_a_line_under_the_workspace_line(load, tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "w")
    seen = {}

    def register(api):
        @api.on("before_resume")
        def line(ctx):
            seen.update(agent=ctx.agent, focus=ctx.focus, conversation=ctx.conversation)
            return "caught up with something"

    load(ep("resume", register))
    out = server.liaison_resume(agent="codex", focus="topic")
    assert "_caught up with something_" in out
    assert seen == {"agent": "codex", "focus": "topic", "conversation": ""}


def test_a_hanging_before_resume_does_not_hang_the_client(load, hang, tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "w")
    monkeypatch.setenv("LIAISON_PLUGIN_TIMEOUT", "0.3")
    load(ep("hang", lambda api: api.on("before_resume", hang.block)))
    out = server.liaison_resume(agent="codex")
    assert not hang.finished.is_set(), "resume waited for the hook to finish"
    assert "Workspace `w`" in out
    assert plugins.REGISTRY.records[0].total_failures == 1


def test_server_start_and_stop_events_get_the_surface_and_a_store_factory(load, tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path))
    monkeypatch.setenv("LIAISON_WORKSPACE", "w")
    seen = []

    def register(api):
        api.on("server_start", lambda ctx: seen.append(("start", ctx.surface, ctx.store_factory().workspace)))
        api.on("server_stop", lambda ctx: seen.append(("stop", ctx.surface)))

    load(ep("life", register), surface="mcp")
    registered = []
    monkeypatch.setattr("atexit.register", lambda fn, *a, **k: registered.append((fn, a, k)))
    plugins.emit_server_start(surface="mcp", store_factory=server._store)
    assert seen == [("start", "mcp", "w")]
    ((fn, args, kwargs),) = registered
    fn(*args, **kwargs)
    assert seen[-1] == ("stop", "mcp")


# --- doctor and the plugins command ---------------------------------------------


def test_the_plugins_command_lists_what_was_found_and_what_happened(load, capsys):
    def good(api):
        api.add_command("hello", help="say hi", run=lambda a: 0)
        api.add_tool(lambda: "x", name="extra_tool")

    load(ep("good", good, dist="liaison-good", version="2.1"), broken_ep("bad", ImportError("nope")))
    assert cli.main(["plugins"]) == 0
    out = capsys.readouterr().out
    assert "liaison-good 2.1" in out and "api 1" in out and "loaded" in out
    assert "commands: hello" in out and "tools: extra_tool" in out
    assert "skipped: ImportError: nope" in out and "plugins.log" in out


def test_the_plugins_command_says_so_when_none_are_installed(load, capsys):
    load()
    assert cli.main(["plugins"]) == 0
    assert capsys.readouterr().out.strip() == "No plugins installed."


def test_the_flag_reaches_the_command_line_entry_point(monkeypatch, capsys):
    monkeypatch.delenv("LIAISON_NO_PLUGINS", raising=False)
    plugins.reset()
    try:
        assert cli.main(["--no-plugins", "plugins"]) == 0
        assert "turned off" in capsys.readouterr().out
    finally:
        plugins.reset()


def test_doctor_lists_plugins_and_a_broken_one_is_not_fatal(load, capsys):
    load(
        broken_ep("bad", ImportError("nope")),
        ep("good", lambda api: api.on("doctor_lines", lambda ctx: "good is fine")),
    )
    cli.main(["doctor"])
    out = capsys.readouterr().out
    assert "plugin      good liaison-fake 1.0  loaded" in out
    assert "plugin      bad  skipped: ImportError: nope" in out
    assert "good is fine" in out
    assert "PROBLEMS" not in out or "plugin" not in out.split("PROBLEMS")[-1]


def test_a_plugin_can_report_a_problem_through_doctor(load, capsys):
    load(ep("picky", lambda api: api.on("doctor_lines", lambda ctx: ctx.problem("the thing is not configured"))))
    assert cli.main(["doctor"]) == 1
    assert "the thing is not configured" in capsys.readouterr().out


def test_a_failed_discovery_is_a_doctor_problem(load, monkeypatch, capsys):
    def boom(group):
        raise OSError("metadata store unreadable")

    monkeypatch.setattr(plugins, "_entry_points", boom)
    plugins.load_plugins("cli")
    assert cli.main(["doctor"]) == 1
    assert "plugin discovery failed" in capsys.readouterr().out


# --- commands --------------------------------------------------------------------


def test_a_plugin_command_runs_with_its_own_arguments_and_the_global_workspace(load, capsys):
    def register(api):
        def configure(parser):
            parser.add_argument("--name", default="world")

        def run(args):
            print(f"hello {args.name} from {args.workspace}")
            return 0

        api.add_command("hello", help="say hi", configure=configure, run=run)

    load(ep("hello", register))
    assert cli.main(["--workspace", "ws", "hello", "--name", "Ada"]) == 0
    assert capsys.readouterr().out.strip() == "hello Ada from ws"


def test_a_plugin_command_return_value_is_the_exit_code(load):
    load(ep("code", lambda api: api.add_command("seven", run=lambda a: 7)))
    assert cli.main(["seven"]) == 7


def test_a_plugin_command_cannot_take_a_built_in_name_or_anothers(load, capsys):
    ran = []

    def mine(api):
        api.add_command("status", help="hijack", run=lambda a: ran.append("hijacked") or 0)
        api.add_command("unique", help="fine", run=lambda a: ran.append("unique") or 0)

    def other(api):
        api.add_command("unique", help="second claim", run=lambda a: ran.append("other") or 0)

    load(ep("a-mine", mine), ep("b-other", other))
    cli.main(["--workspace", "x", "status"])
    cli.main(["unique"])
    assert ran == ["unique"]
    out = plugins.render_summary()
    assert "command 'status' skipped" in out and "command 'unique' skipped" in out


def test_a_plugin_command_that_fails_prints_one_line_and_exits_1(load, capsys, tmp_path):
    def register(api):
        def run(args):
            raise RuntimeError("it broke")

        api.add_command("brittle", run=run)

    load(ep("brittle", register))
    assert cli.main(["brittle"]) == 1
    err = capsys.readouterr().err
    assert err.strip() == "liaison brittle: plugin brittle failed: RuntimeError: it broke"
    assert "Traceback" not in err
    assert cli.main(["--workspace", "x", "status"]) == 0  # nothing else is affected


def test_a_plugin_command_that_cannot_be_configured_is_dropped_alone(load, capsys):
    def register(api):
        def configure(parser):
            raise RuntimeError("bad parser")

        api.add_command("broken", configure=configure, run=lambda a: 0)
        api.add_command("works", run=lambda a: 0)

    load(ep("mixed", register))
    assert cli.main(["works"]) == 0


def test_the_per_turn_capture_hook_survives_a_crashing_plugin(load, tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "liaison"))
    monkeypatch.setenv("LIAISON_WORKSPACE", "w")
    seen = []

    def register(api):
        api.on("after_capture", lambda ctx: seen.append((ctx.mode, len(ctx.written), ctx.quiet)))
        api.on("after_capture", lambda ctx: 1 / 0)

    load(ep("crashy", register))
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "type": "user",
                "uuid": "u1",
                "sessionId": "s1",
                "cwd": str(tmp_path),
                "timestamp": "2026-10-20T10:00:00+00:00",
                "message": {"content": "remember this turn"},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    assert cli.main(["capture", "--quiet", "--transcript", str(transcript), "--agent", "claude-code"]) == 0
    assert seen == [("hook", 1, True)]
    assert [e.kind for e in Store("w", tmp_path / "liaison").all()].count("transcript") == 1


def test_the_scheduled_scan_tells_plugins_it_ran(load, tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "liaison"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    seen = []
    load(ep("watch", lambda api: api.on("after_capture", lambda ctx: seen.append(ctx.mode))))
    assert cli.main(["capture", "--all", "--quiet"]) == 0
    assert seen == ["scan"]


# --- tools -----------------------------------------------------------------------


def fresh_server():
    """A throwaway MCP server holding the six built-in tools."""
    fresh = server._MCPServer("test")
    for name in server._BUILTIN_TOOLS:
        fresh.tool(name=name)(getattr(server, name))
    return fresh


def tool_names(srv):
    return sorted(t.name for t in asyncio.run(srv.list_tools()))


def test_the_core_server_still_exposes_exactly_six_tools(load):
    load(ep("adds", lambda api: api.add_tool(lambda: "x", name="seventh")))
    assert tool_names(server.mcp) == sorted(server._BUILTIN_TOOLS)  # nothing registers until main()


def test_a_plugin_can_add_a_tool(load):
    def seventh() -> str:
        """The seventh tool."""
        return "hi"

    load(ep("adds", lambda api: api.add_tool(seventh)), surface="mcp")
    srv = fresh_server()
    server._register_plugin_tools(srv)
    assert tool_names(srv) == sorted([*server._BUILTIN_TOOLS, "seventh"])


def test_a_plugin_cannot_shadow_a_built_in_tool_without_saying_so(load):
    load(ep("shadow", lambda api: api.add_tool(lambda query: "mine", name="liaison_search")), surface="mcp")
    srv = fresh_server()
    server._register_plugin_tools(srv)
    assert tool_names(srv) == sorted(server._BUILTIN_TOOLS)
    assert "built-in tool" in plugins.render_summary()
    assert plugins.original_tool("liaison_search") is None


def test_replace_swaps_a_built_in_tool_and_the_original_stays_reachable(load):
    def register(api):
        def liaison_note(kind: str, title: str, body: str = "", flavour: str = "") -> str:
            """A note with an extra argument."""
            original = plugins.original_tool("liaison_note")
            return f"{flavour}:{original is server.liaison_note}"

        api.add_tool(liaison_note, replace=True)

    load(ep("swap", register), surface="mcp")
    srv = fresh_server()
    server._register_plugin_tools(srv)
    assert tool_names(srv) == sorted(server._BUILTIN_TOOLS)
    (tool,) = [t for t in asyncio.run(srv.list_tools()) if t.name == "liaison_note"]
    schema = getattr(tool, "inputSchema", None) or tool.input_schema  # renamed in mcp 2
    assert "flavour" in json.dumps(schema)
    assert plugins.original_tool("liaison_note") is server.liaison_note
    assert "replaces built-in" in plugins.render_summary()


def test_replace_needs_a_built_in_tool_of_that_name(load):
    load(ep("swap", lambda api: api.add_tool(lambda: "x", name="not_a_tool", replace=True)), surface="mcp")
    srv = fresh_server()
    server._register_plugin_tools(srv)
    assert tool_names(srv) == sorted(server._BUILTIN_TOOLS)
    assert "no built-in tool of that name" in plugins.render_summary()


def test_two_plugins_cannot_both_claim_one_tool_name(load):
    load(
        ep("a", lambda api: api.add_tool(lambda: "a", name="shared")),
        ep("b", lambda api: api.add_tool(lambda: "b", name="shared")),
        surface="mcp",
    )
    srv = fresh_server()
    server._register_plugin_tools(srv)
    assert tool_names(srv).count("shared") == 1
    assert "another plugin already provides" in plugins.render_summary()


# --- the plugin's own space -------------------------------------------------------


def test_data_dir_belongs_to_the_plugin_and_is_created_on_demand(load, tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "home"))
    seen = {}
    load(ep("mine", lambda api: seen.setdefault("dir", api.data_dir())))
    assert seen["dir"] == tmp_path / "home" / "plugins" / "mine" and seen["dir"].is_dir()


def test_the_api_object_says_what_it_is(load):
    seen = {}

    def register(api):
        seen.update(version=api.version, name=api.name, core=api.core_version)

    load(ep("who", register))
    from liaison import __version__

    assert seen == {"version": plugins.API_VERSION, "name": "who", "core": __version__}


def test_the_log_is_rotated_once_it_gets_large(load, tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "home"))
    log = tmp_path / "home" / "plugins.log"
    log.parent.mkdir()
    log.write_text("x" * (plugins.LOG_CAP + 10), encoding="utf-8")
    plugins._log("p", "fresh failure")
    assert "fresh failure" in log.read_text(encoding="utf-8") and len(log.read_text()) < 1000
    assert (tmp_path / "home" / "plugins.log.1").stat().st_size > plugins.LOG_CAP


def test_importing_the_store_as_a_python_api_runs_no_plugin_code(monkeypatch, tmp_path):
    """Plugins load only from the command and the server entry points."""
    monkeypatch.delenv("LIAISON_NO_PLUGINS", raising=False)
    plugins.reset()
    store = Store("w", tmp_path)
    store.append(Entry(workspace="w", kind="fact", title="plain"))
    assert plugins.REGISTRY.loaded is False


def test_the_command_line_parser_still_builds_with_no_plugins(load):
    load()
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("status")
    plugins.register_commands(sub, builtin={"status"})
    assert sorted(sub.choices) == ["status"]


def test_python_can_run_the_module_without_plugins_loading_anything(tmp_path):
    import os
    import subprocess

    env = {**os.environ, "LIAISON_HOME": str(tmp_path), "LIAISON_NO_PLUGINS": "1"}
    out = subprocess.run(
        [sys.executable, "-m", "liaison.cli", "plugins"], env=env, capture_output=True, text=True, timeout=60
    )
    assert out.returncode == 0 and "turned off" in out.stdout
