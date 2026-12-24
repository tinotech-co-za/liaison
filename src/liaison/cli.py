"""Command line access to the same store the MCP server uses.

This exists for the client that has no MCP support, or the one you are locked
out of. `liaison brief | pbcopy` and paste into any chat window is the floor of
the product -- it works with a web UI, a phone, anything. MCP is the version
that does it without you.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from pathlib import Path

from . import plugins
from .autosave import autosave_enabled, autosave_interval
from .handoff import build_brief
from .retrieval import search as bm25_search
from .schema import Provenance
from .store import Store, os_error_lines


class _Checks:
    """What `doctor` found. Text is printed as it goes; --json collects the same facts."""

    def __init__(self, quiet: bool):
        self.quiet = quiet
        self.rows: list[dict] = []
        self.problems: list[str] = []

    def say(self, line: str = "") -> None:
        if not self.quiet:
            print(line)

    def add(self, name: str, status: str, detail: str) -> None:
        self.rows.append({"name": name, "status": status, "detail": detail})
        if status == "problem":
            self.problems.append(detail)


def _plugin_section(store, checks: _Checks) -> None:
    """Report what plugins are installed and what they say.

    A plugin that is broken is reported, not made fatal: only a failure of the
    discovery itself counts as a problem with this install.
    """
    say = checks.say
    if plugins.REGISTRY.off:
        say("plugins     off (LIAISON_NO_PLUGINS or --no-plugins)")
        checks.add("plugins", "info", "off (LIAISON_NO_PLUGINS or --no-plugins)")
        return
    rows = plugins.summary()
    if not rows:
        say("plugins     none installed")
        checks.add("plugins", "info", "none installed")
    for r in rows:
        label = " ".join(x for x in (r["name"], r["distribution"]) if x)
        say(f"plugin      {label}  {r['status']}")
        if r["name"] == "<discovery>":
            checks.add("plugins", "problem", f"plugin discovery failed: {r['status']}")
        else:
            checks.add(f"plugin:{r['name']}", "warning" if r["problem"] else "ok", f"{label}  {r['status']}")
    lines, plugin_problems = plugins.doctor_report(store)
    for line in lines:
        say(f"            {line}")
    if lines:
        checks.add("plugin_report", "info", "\n".join(lines))
    for problem in plugin_problems:
        checks.add("plugin_problem", "problem", str(problem))


_CLIENT_STATES = {
    "registered": "registered",
    "not_registered": "not registered",
    "not_found": "client not found",
    "unreadable": "unreadable config",
}


def _client_section(checks: _Checks) -> list[dict]:
    """Which clients have the server registered. Informs and warns; never a problem."""
    from .setup import client_registrations
    from .store import find_project_root

    say = checks.say
    clients = client_registrations(find_project_root() or Path.cwd())
    say("mcp clients")
    for c in clients:
        regs = c["registrations"]
        warnings = [w for r in regs for w in r["warnings"]] + [f"could not read {p}" for p in c["unreadable"]]
        detail = _CLIENT_STATES[c["state"]]
        if regs:
            detail += " in " + ", ".join(f"{r['path']} ({r['scope']})" for r in regs)
        c["status"] = "warning" if warnings else "ok" if regs else "info"
        c["detail"] = "; ".join([detail, *warnings])
        say(f"  {c['name']:12} {detail}")
        for w in warnings:
            say(f"               WARNING: {w}")
    return clients


def _doctor(store, as_json: bool = False) -> int:
    """Report everything a client needs to be true, and say which is not.

    Written after two real failures: an SDK major-version bump that renamed the
    server class, and a console script living inside a venv that a GUI-launched
    client cannot see on its PATH. Both presented as "the MCP server doesn't
    work" and neither was obvious from the client's error.
    """
    checks = _Checks(quiet=as_json)
    # With --json the only thing on stdout is the object, whatever a plugin prints.
    with contextlib.redirect_stdout(sys.stderr) if as_json else contextlib.nullcontext():
        clients = _run_checks(store, checks)
    if as_json:
        print(json.dumps({"ok": not checks.problems, "checks": checks.rows, "clients": clients}, indent=2))
        return 1 if checks.problems else 0

    print()
    if checks.problems:
        print("PROBLEMS:")
        for p in checks.problems:
            print(f"  - {p}")
        return 1
    print("OK -- server should start. If a client still cannot reach it, the")
    print("problem is that client's config, not this install.")
    return 0


def _run_checks(store, checks: _Checks) -> list[dict]:
    """Run every check in the order the text shows them. Returns the client list."""
    import shutil

    from .store import find_project_root

    say, add = checks.say, checks.add
    project_root = find_project_root()
    say(f"python      {sys.version.split()[0]}  ({sys.executable})")
    add("python", "ok", f"{sys.version.split()[0]}  ({sys.executable})")

    try:
        from importlib.metadata import version as _pkg_version

        ver = _pkg_version("mcp")
    except Exception:
        say("mcp sdk     NOT INSTALLED")
        add("mcp_sdk", "problem", "pip install 'mcp'")
        ver = None
    if ver:
        problem = None
        try:
            from mcp.server.mcpserver import MCPServer  # noqa: F401

            api = "MCPServer (2.x)"
        except ModuleNotFoundError:
            try:
                from mcp.server.fastmcp import FastMCP  # noqa: F401

                api = "FastMCP (1.x)"
            except ModuleNotFoundError:
                api = "NEITHER -- unsupported SDK"
                problem = "the installed mcp SDK exposes neither MCPServer nor FastMCP"
        say(f"mcp sdk     {ver}  -> {api}")
        add("mcp_sdk", "problem" if problem else "ok", problem or f"{ver}  -> {api}")

    exe = shutil.which("liaison-mcp")
    if not exe:
        say("liaison-mcp NOT ON PATH")
        add(
            "liaison_mcp",
            "problem",
            "liaison-mcp is not on PATH -- reinstall, or use an absolute path in client configs",
        )
    else:
        say(f"liaison-mcp {exe}")
        folders = exe.replace("\\", "/")  # Windows paths use backslashes
        in_venv = any(part in folders for part in ("/venv/", "/.venv/", "/.venvs/", "/virtualenvs/"))
        if in_venv:
            say()
            say("  WARNING: liaison-mcp is inside a virtualenv.")
            say("  A client launched from a GUI or a different shell will not have")
            say("  that venv on its PATH and will fail to start the server with a")
            say("  bare command name. Use the absolute path in every client config:")
            say()
            say(f"      {exe}")
            say()
            add("liaison_mcp", "warning", f"{exe} is inside a virtualenv; use this absolute path in client configs")
        else:
            add("liaison_mcp", "ok", exe)

    st = store.stats()
    say(f"workspace   {st['workspace']}  ({st['path']})")

    # Which project the store belongs to is the other thing that fails
    # silently: a client launched from a subdirectory or from $HOME opens a
    # different store, and the only symptom is a handoff that comes up empty.
    origin = {
        "project": f"project root {project_root}",
        "registry": "the project registry (`liaison projects path`)",
        "marker": "a `.liaison/workspace` marker",
        "worktree": "the repository this worktree belongs to",
        "cwd": "this directory (no project marker found above it)",
        "env": "LIAISON_WORKSPACE",
        "explicit": "--workspace",
    }.get(st["source"], st["source"])
    say(f"  from      {origin}")
    if st["source"] == "unknown":
        say("  WARNING: this directory is not inside a project, so context is")
        say("  going to a shared catch-all store. Set LIAISON_WORKSPACE, or")
        say("  launch the client from the project directory.")
        add("workspace", "problem", "workspace could not be resolved from the current directory")
    else:
        add("workspace", "ok", f"{st['workspace']}  ({st['path']}), from {origin}")

    say(f"store       {st['entries']} entries, {st['live']} current")
    add("store", "ok", f"{st['entries']} entries, {st['live']} current")
    seen = ", ".join(st["agents_seen"]) or "none have written yet"
    say(f"clients     {seen}")
    add("agents_seen", "info", seen)
    _plugin_section(store, checks)

    if autosave_enabled():
        say(f"autosave    on, every {autosave_interval()}s and on exit")
        add("autosave", "ok", f"on, every {autosave_interval()}s and on exit")
    else:
        say("autosave    OFF (LIAISON_AUTOSAVE) -- a session that dies before")
        say("            calling liaison_handoff will leave nothing behind")
        add("autosave", "warning", "off (LIAISON_AUTOSAVE)")
    from .autosave import describe_live, live_sessions

    running = live_sessions(store)
    all_ck = list((store.root / "sessions").glob("*.json")) if (store.root / "sessions").is_dir() else []
    orphans = len(all_ck) - len(running)
    for data in running:
        say(f"            {describe_live(data)}")
    if running:
        add("live_sessions", "info", "\n".join(describe_live(data) for data in running))
    if orphans > 0:
        note = (
            f"{orphans} checkpoint(s) from sessions that ended without a handoff; the next liaison_resume folds them in"
        )
        say(f"            {note}")
        add("orphaned_checkpoints", "info", note)

    return _client_section(checks)


def _projects_cmd(a) -> int:
    from . import migrate, registry
    from .report import _classify, store_report

    if a.action == "link":
        if not a.name or not a.target:
            print("usage: liaison projects link ALIAS WORKSPACE", file=sys.stderr)
            return 2
        registry.register_alias(a.name, a.target)
        print(f"`{a.name}` and `{a.target}` are the same project now.")
        return 0
    if a.action == "unlink":
        if not a.name:
            print("usage: liaison projects unlink ALIAS", file=sys.stderr)
            return 2
        registry.unregister_alias(a.name)
        print(f"Removed alias `{a.name}`.")
        return 0
    if a.action == "path":
        if not a.name or not a.target:
            print("usage: liaison projects path FOLDER WORKSPACE", file=sys.stderr)
            return 2
        registry.link_path(a.name, a.target)
        print(f"`{registry.resolve_path(a.name)}` now resolves to `{a.target}`.")
        return 0
    if a.action == "unlink-path":
        if not a.name:
            print("usage: liaison projects unlink-path FOLDER", file=sys.stderr)
            return 2
        registry.unlink_path(a.name)
        print(f"Removed the path override for `{registry.resolve_path(a.name)}`.")
        return 0
    if a.action == "aliases":
        data = registry.load()
        if a.json:
            print(json.dumps(data, indent=2))
            return 0
        aliases, paths = data["aliases"], data["paths"]
        print("aliases: " + (", ".join(f"{k} -> {v}" for k, v in sorted(aliases.items())) or "none"))
        print("paths:   " + (", ".join(f"{k} -> {v}" for k, v in sorted(paths.items())) or "none"))
        return 0
    if a.action == "migrate":
        rows = migrate.plan()
        if a.json:
            print(json.dumps(rows, indent=2))
        else:
            if not rows:
                print("Nothing to migrate: every mapped store is already a project store.")
            else:
                print(f"{'source':34} {'target':28} {'entries':>7} {'new':>6}  reason")
                for row in rows:
                    print(
                        f"{row['source'][:34]:34} {row['target'][:28]:28} "
                        f"{row['entries']:7} {row['new']:6}  {row['reason']}"
                    )
                print(
                    f"\n{sum(r['new'] for r in rows)} entries would move into "
                    f"{len({r['target'] for r in rows})} project store(s). Sources are kept."
                )
        if a.apply and rows:
            result = migrate.apply(rows)
            print(
                f"Copied {result['copied']} entries into project stores "
                f"({result['skipped']} already present). Report: {result.get('report', '')}"
            )
        elif rows and not a.json:
            print("Run again with --apply to copy them.")
        return 0

    report = store_report()
    names = migrate.store_names()
    if a.json:
        print(json.dumps(report, indent=2))
        return 0
    counts: dict[str, int] = {}
    for name in names:
        counts[_classify(name)] = counts.get(_classify(name), 0) + 1
    print(f"stores: {report['stores']}  {counts}")
    for name in names:
        print(f"  {_classify(name):18} {name}")
    print("\nUse `liaison report` for the numbers and `liaison projects migrate` to plan a merge.")
    return 0


def _report_cmd(a) -> int:
    from .report import render, store_report

    report = store_report()
    if a.json:
        print(json.dumps(report, indent=2))
        return 0
    print(render(report))
    if report["duplicate_examples"]:
        print("\nrepeated entries (sample):")
        for row in report["duplicate_examples"]:
            print(f"  {row['store']}: {row['kind']} {row['title']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run one command. A store that cannot be written is reported on one line, not as a traceback."""
    try:
        return _main(argv)
    except BrokenPipeError:
        raise
    except OSError as exc:
        print("\n".join(os_error_lines(exc)), file=sys.stderr)
        return 1


def _main(argv: list[str] | None = None) -> int:
    # Plugins are switched off before anything is loaded, so the flag is read
    # from the raw arguments rather than by argparse (which does not yet know
    # the subcommands a plugin would add).
    raw, no_plugins = plugins.strip_no_plugins_flag(list(sys.argv[1:] if argv is None else argv))
    plugins.load_plugins("cli", disable=no_plugins)

    ap = argparse.ArgumentParser(prog="liaison", description=__doc__)
    ap.add_argument("--workspace", default=None)
    ap.add_argument("--no-plugins", action="store_true", help="run without plugins (put it before the command)")
    from . import __version__

    ap.add_argument("--version", action="version", version=f"liaison {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    status = sub.add_parser("status", help="what is in the store")
    status.add_argument("--json", action="store_true")
    doc = sub.add_parser("doctor", help="check the install before blaming a client")
    doc.add_argument("--json", action="store_true")

    b = sub.add_parser("brief", help="print a handoff brief for pasting anywhere")
    b.add_argument("--focus", default=None)

    sub.add_parser("review", help="entries past their review date")

    p = sub.add_parser("projects", help="name the projects behind the stores, and merge stranded ones")
    p.add_argument(
        "action",
        nargs="?",
        default="list",
        choices=["list", "aliases", "link", "unlink", "path", "unlink-path", "migrate"],
        help="list: stores and their class | link ALIAS WORKSPACE: same project | "
        "path FOLDER WORKSPACE: pin a directory | migrate: plan, or --apply to copy",
    )
    p.add_argument("name", nargs="?")
    p.add_argument("target", nargs="?")
    p.add_argument("--apply", action="store_true", help="migrate: copy the entries (sources are kept)")
    p.add_argument("--json", action="store_true")

    rp = sub.add_parser("report", help="usage and hygiene numbers, including silent failures")
    rp.add_argument("--json", action="store_true")

    c = sub.add_parser("capture", help="save conversation turns not yet saved (for hooks)")
    c.add_argument(
        "--transcript", default=None, help="path to the client's transcript; omitted means read hook JSON on stdin"
    )
    c.add_argument("--agent", default=None)
    c.add_argument("--quiet", action="store_true", help="exit silently; for use in hooks")
    c.add_argument("--all", action="store_true", help="scan every AI client on this machine, not just the calling one")
    c.add_argument(
        "--since-hours",
        type=float,
        default=24.0,
        help="with --all, only transcripts touched this recently (default 24)",
    )
    c.add_argument(
        "--exclude",
        metavar="PROJECT",
        default=None,
        help="never capture this project, by the hook or the scan (its store is not even opened)",
    )
    c.add_argument("--include", metavar="PROJECT", default=None, help="undo --exclude")
    c.add_argument("--excluded", action="store_true", help="list the projects capture leaves alone")
    c.add_argument(
        "--skip-agent",
        metavar="AGENT",
        default=None,
        help="never capture sessions from this client (e.g. an automation runner)",
    )
    c.add_argument("--allow-agent", metavar="AGENT", default=None, help="undo --skip-agent")
    c.add_argument("--skipped-agents", action="store_true", help="list the clients capture leaves alone")

    i = sub.add_parser("import", help="bring in a ChatGPT or claude.ai data export")
    i.add_argument("path", help="the export: .zip, a folder, or conversations.json")
    i.add_argument(
        "--into",
        default=None,
        help="workspace to file the turns under (default: chat-imports); "
        "chats have no folder, so this is always your choice",
    )
    i.add_argument("--match", default="", help="only conversations whose title contains this text")
    i.add_argument("--dry-run", action="store_true", help="list what would be imported without writing anything")

    st = sub.add_parser("setup", help="connect your AI clients and switch on automatic capture")
    st.add_argument("--apply", action="store_true", help="make the changes; without this, only show the plan")
    st.add_argument(
        "--remove", action="store_true", help="take the plumbing back out (your data in ~/.liaison is never touched)"
    )

    n = sub.add_parser("note", help="record one entry")
    n.add_argument("kind", choices=["decision", "fact", "state", "question", "artifact", "heartbeat"])
    n.add_argument("title")
    n.add_argument("--body", default="")
    n.add_argument("--tags", default="")
    n.add_argument("--agent", default="cli")
    n.add_argument("--subject", default="", help="workstream name; a new state only retires states on the same subject")

    s = sub.add_parser("search", help="query the librarian")
    s.add_argument("query")
    s.add_argument("--limit", type=int, default=8)

    e = sub.add_parser("export", help="dump the whole store as markdown")
    e.add_argument("--out", default="-")

    sub.add_parser("plugins", help="list installed plugins and what happened to them")
    plugins.register_commands(sub, builtin=set(sub.choices))

    a = ap.parse_args(raw)
    # Entries hold whatever people typed. On a Windows console or a pipe whose
    # code page cannot encode it, printing would raise and lose the whole
    # brief; a replacement character is a better failure than a traceback.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    from .registry import canonical

    store = Store(canonical(a.workspace) if a.workspace else None)

    handled = plugins.dispatch(a)
    if handled is not None:
        return handled

    if a.cmd == "plugins":
        print(plugins.render_summary())
        return 0

    if a.cmd == "doctor":
        return _doctor(store, a.json)

    if a.cmd == "projects":
        return _projects_cmd(a)

    if a.cmd == "report":
        return _report_cmd(a)

    if a.cmd == "status":
        if a.json:
            with contextlib.redirect_stdout(sys.stderr):
                st = store.stats()
                st["by_kind"] = dict(sorted(st["by_kind"].items()))
                st["plugin_lines"] = plugins.emit_lines("status_lines", store=store)
            print(json.dumps(st, indent=2))
            return 0
        st = store.stats()
        print(f"workspace: {st['workspace']}  (from {st['source']})\npath: {st['path']}")
        print(f"entries: {st['entries']} ({st['live']} current)")
        for k, v in sorted(st["by_kind"].items()):
            print(f"  {k}: {v}")
        print("clients: " + (", ".join(st["agents_seen"]) or "none"))
        for line in plugins.emit_lines("status_lines", store=store):
            print(line)

    elif a.cmd == "brief":
        print(build_brief(store, focus=a.focus, from_agent="the CLI", last_conversation=True))

    elif a.cmd == "capture":
        # Hooks are fired by the client, not chosen by a model, so this path
        # must never fail loudly enough to interrupt the user's session: a
        # broken backup is not worth a broken conversation.
        from .capture import capture as run_capture
        from .capture import capture_all, find_transcript

        if a.exclude or a.include or a.excluded or a.skip_agent or a.allow_agent or a.skipped_agents:
            from .capture import excluded_workspaces, set_agent_capture_skipped, set_capture_excluded, skipped_agents

            if a.exclude:
                set_capture_excluded(a.exclude, True)
                print(f"Capture will leave project `{a.exclude}` alone. What is already in it is untouched.")
            if a.include:
                set_capture_excluded(a.include, False)
                print(f"Capture will include project `{a.include}` again.")
            if a.skip_agent:
                set_agent_capture_skipped(a.skip_agent, True)
                print(f"Capture will leave sessions from `{a.skip_agent}` alone.")
            if a.allow_agent:
                set_agent_capture_skipped(a.allow_agent, False)
                print(f"Capture will include sessions from `{a.allow_agent}` again.")
            names = sorted(excluded_workspaces())
            agents = sorted(skipped_agents())
            print("Left alone by capture: " + (", ".join(names) if names else "nothing"))
            print("Agents left alone: " + (", ".join(agents) if agents else "nothing"))
            return 0
        if a.all:
            # The universal floor: works for any client that writes its
            # conversation down, including ones with no hook mechanism at all.
            try:
                results = capture_all(since_hours=a.since_hours)
            except Exception as exc:
                if not a.quiet:
                    print(f"scan failed: {exc}", file=sys.stderr)
                return 0 if a.quiet else 1
            # Plugins get to follow the scan; a plugin can never fail it.
            plugins.emit("after_capture", mode="scan", written=[], quiet=a.quiet)
            total = sum(r["captured"] for r in results.values())
            # Silence on a no-op keeps a timer's log readable: it then contains
            # only the moments something was actually saved.
            if not a.quiet and total:
                for path, r in results.items():
                    print(f"  +{r['captured']:3} {r['client']:12} {Path(path).name[:46]}")
                from datetime import datetime

                print(f"{datetime.now():%Y-%m-%d %H:%M} captured {total} turn(s) from {len(results)} transcript(s)")
            return 0

        transcript, agent = a.transcript, a.agent
        if not transcript:
            event = {}
            if not sys.stdin.isatty():
                try:
                    event = json.load(sys.stdin) or {}
                except Exception:
                    event = {}
            transcript = event.get("transcript_path") or event.get("transcriptPath")
            agent = agent or "claude-code"
            if not transcript:
                found = find_transcript(event.get("session_id", ""), event.get("cwd", ""))
                transcript = str(found) if found else None
        if not transcript:
            if not a.quiet:
                print("no transcript path given or found on stdin", file=sys.stderr)
            return 0 if a.quiet else 1
        try:
            saved = run_capture(transcript, agent=agent or "")
        except Exception as exc:
            if not a.quiet:
                print(f"capture failed: {exc}", file=sys.stderr)
            return 0 if a.quiet else 1
        if saved:
            plugins.emit("after_capture", mode="hook", written=saved, quiet=a.quiet)
        if not a.quiet:
            print(f"captured {len(saved)} new turn(s) into `{store.workspace}`")
        return 0

    elif a.cmd == "setup":
        from .setup import build_plan, build_removal_plan, execute

        steps = build_removal_plan() if a.remove else build_plan()
        mark = {"todo": "[ ]", "done": "[x]", "blocked": "[!]", "manual": "[~]"}
        if not a.apply:
            print("Plan (nothing has been changed):\n")
            for s_ in steps:
                print(f"  {mark[s_.state]} {s_.name}\n      {s_.detail}")
            todo = sum(1 for s_ in steps if s_.state == "todo")
            flag = "--remove --apply" if a.remove else "--apply"
            print(
                f"\n{todo} change(s) pending. Run `liaison setup {flag}` to make them. "
                "Liaison backs up existing client configuration files before changing them."
            )
            if a.remove:
                print("Your context in ~/.liaison is not touched.")
            return 0
        failed = False
        for s_, msg, ok in execute(steps):
            if not ok or s_.state == "blocked":
                tag = mark["blocked"]
            elif s_.state == "manual":
                tag = mark["manual"]
            else:
                tag = mark["done"]
            print(f"  {tag} {s_.name}\n      {msg}")
            failed = failed or not ok
        print("\nRestart any AI client that was already running: MCP servers are launched once, when a session starts.")
        return 1 if failed else 0

    elif a.cmd == "import":
        from .chatimport import DEFAULT_WORKSPACE, import_export

        try:
            rep = import_export(a.path, workspace=a.into or DEFAULT_WORKSPACE, match=a.match, dry_run=a.dry_run)
        except OSError as exc:
            print(f"cannot read {a.path}: {exc}", file=sys.stderr)
            return 1
        if not rep["conversations"]:
            print(
                "nothing to import: no ChatGPT or claude.ai conversations found"
                + (f" matching '{a.match}'" if a.match else "")
                + "."
            )
            if rep["skipped_by_match"]:
                print(f"({rep['skipped_by_match']} conversation(s) did not match.)")
            return 1
        verb = "would import" if rep["dry_run"] else "imported"
        for c in rep["conversations"]:
            n = c["turns"] if rep["dry_run"] else c["new"]
            print(f"  {n:4} {c['client']:9} {c['title'][:60]}")
        total = sum(c["turns"] for c in rep["conversations"]) if rep["dry_run"] else rep["turns_written"]
        print(
            f"\n{verb} {total} turn(s) from {len(rep['conversations'])} "
            f"conversation(s) into `{rep['workspace']}` -- kept locally."
        )
        if rep["skipped_by_match"]:
            print(f"{rep['skipped_by_match']} conversation(s) skipped by --match.")
        if rep["dry_run"]:
            print("dry run: nothing was written.")

    elif a.cmd == "review":
        due = store.needs_review(limit=100)
        if not due:
            print("Nothing due for review.")
        else:
            print(f"{len(due)} entry(s) past their review date in `{store.workspace}`:\n")
            for e in due:
                print(f"  {e.id}  {int(e.age_days()):>5}d  (review {e.review_after()}d)  {e.title}")
            print("\nRe-affirm with `liaison_supersede` -- keeping the same wording")
            print("is fine, it records that you checked and resets the clock.")

    elif a.cmd == "note":
        from . import notes

        entry, duplicate = notes.record(
            store,
            kind=a.kind,
            title=a.title,
            body=a.body,
            tags=[t for t in a.tags.split(",") if t.strip()],
            provenance=Provenance(agent=a.agent),
            subject=a.subject,
        )
        if duplicate is not None:
            print(f"already recorded  {duplicate.id}  {duplicate.kind}  {duplicate.title}")
        else:
            print(f"{entry.id}  {entry.kind}  {entry.title}")

    elif a.cmd == "search":
        hits = bm25_search(
            store.all(),
            a.query,
            limit=a.limit,
            include_superseded_ids=store.superseded_ids(),
        )
        if not hits:
            print("no results")
            return 1
        for entry, score in hits:
            print(f"{score:6.2f}  {entry.id}  {entry.kind:9}  {entry.title}")

    elif a.cmd == "export":
        text = "\n\n".join(e.to_markdown() for e in store.all())
        if a.out == "-":
            print(text)
        else:
            with open(a.out, "w", encoding="utf-8") as fh:
                fh.write(text)
            print(f"wrote {a.out}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
