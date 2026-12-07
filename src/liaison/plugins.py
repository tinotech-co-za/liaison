"""Plugins: the one extension point.

A plugin is a separate Python package that announces itself through the entry
point group ``liaison.plugins`` and exposes a ``register(api)`` function. It can
add command line subcommands, add (or replace) MCP tools, and react to a small
set of events. The contract is documented in docs/plugins.md.

Design rules this module keeps:

* Plugins are optional. With none installed nothing here does any work.
* A plugin can degrade itself, never Liaison. A plugin that fails to import,
  raises, is built for another API version, or overruns its time limit is
  skipped or ignored and the failure is recorded; the capture hook, the MCP
  server and every command that is not the plugin's own carry on.
* A plugin cannot stop a write. ``before_append`` may change an entry, never
  cancel it, because the premise of the product is that context survives.
* Nothing loads at import time. ``load_plugins`` is called once by the
  ``liaison`` command and by ``liaison-mcp``; a program that merely imports
  ``liaison`` runs no plugin code.
"""

from __future__ import annotations

import argparse
import atexit
import os
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from importlib.metadata import entry_points as _entry_points
from pathlib import Path
from typing import Any

GROUP = "liaison.plugins"
API_VERSION = 1

# Events, and how each one runs. `inline` handlers run on the calling thread (the
# write path must stay ordered); `bounded` handlers run on a daemon thread with a
# deadline and are abandoned for that call if they overrun it.
EVENTS = {
    "note_duplicate": "inline",
    "before_append": "inline",
    "after_append": "inline",
    "before_resume": "bounded",
    "status_lines": "bounded",
    "doctor_lines": "bounded",
    "after_capture": "bounded",
    "server_start": "bounded",
    "server_stop": "bounded",
}

MAX_FAILURES = 3  # consecutive failures before a handler is switched off
DEFAULT_TIMEOUT = 5.0  # seconds a bounded handler may take
LOG_CAP = 256 * 1024  # plugins.log is rotated once past this size

_FALSE = ("", "0", "false", "no")


def _truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() not in _FALSE


def disabled() -> bool:
    """True when plugins are switched off for this process."""
    return _truthy("LIAISON_NO_PLUGINS")


def _timeout() -> float:
    try:
        return max(0.05, float(os.environ.get("LIAISON_PLUGIN_TIMEOUT", DEFAULT_TIMEOUT)))
    except ValueError:
        return DEFAULT_TIMEOUT


def _home() -> Path:
    return Path(os.environ.get("LIAISON_HOME", Path.home() / ".liaison"))


def _log(plugin: str, text: str) -> None:
    """Append one failure line to plugins.log. Never raises."""
    try:
        path = _home() / "plugins.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > LOG_CAP:
            os.replace(path, path.with_name("plugins.log.1"))
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
        line = " ".join(f"{plugin}: {text}".split())[:500]
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp} {line}\n")
    except Exception:
        pass


# --- what a plugin sees ---------------------------------------------------------


@dataclass
class _Tool:
    fn: Callable
    name: str
    replace: bool
    plugin: str


@dataclass
class _Command:
    name: str
    help: str
    configure: Callable | None
    run: Callable
    plugin: str


@dataclass
class _Staged:
    hooks: list = field(default_factory=list)  # (event, handler)
    commands: list = field(default_factory=list)  # _Command
    tools: list = field(default_factory=list)  # _Tool


class PluginAPI:
    """What `register(api)` receives. See docs/plugins.md."""

    version = API_VERSION

    def __init__(self, name: str, core_version: str):
        self.name = name
        self.core_version = core_version
        self._staged = _Staged()

    def require(self, minimum: int) -> None:
        """Raise if this Liaison speaks an older plugin API than `minimum`."""
        if API_VERSION < minimum:
            raise RuntimeError(f"needs plugin API {minimum}, this liaison provides {API_VERSION}")

    def on(self, event: str, handler: Callable | None = None):
        """Subscribe to an event; usable as a decorator when `handler` is omitted."""
        if event not in EVENTS:
            raise ValueError(f"unknown event {event!r}; known events: {', '.join(EVENTS)}")

        def add(fn: Callable) -> Callable:
            self._staged.hooks.append((event, fn))
            return fn

        return add(handler) if handler is not None else add

    def add_command(
        self,
        name: str,
        *,
        help: str = "",
        configure: Callable[[argparse.ArgumentParser], None] | None = None,
        run: Callable[[argparse.Namespace], int | None],
    ) -> None:
        """Add a `liaison <name>` subcommand."""
        if not name or name.startswith("-") or not callable(run):
            raise ValueError("a command needs a plain name and a callable `run`")
        self._staged.commands.append(_Command(name, help, configure, run, self.name))

    def add_tool(self, fn: Callable, *, name: str | None = None, replace: bool = False) -> None:
        """Add an MCP tool. `replace=True` swaps a built-in tool of the same name."""
        if not callable(fn):
            raise ValueError("add_tool needs a callable")
        self._staged.tools.append(_Tool(fn, name or fn.__name__, replace, self.name))

    def data_dir(self) -> Path:
        """A directory this plugin may keep its own files in, created on first use."""
        path = _home() / "plugins" / self.name
        path.mkdir(parents=True, exist_ok=True)
        return path


class Ctx:
    """The single argument every handler receives.

    Attributes depend on the event (docs/plugins.md). Later versions may add
    some, so handlers must ignore attributes they do not know.
    """

    def __init__(self, event: str, values: dict):
        self.event = event
        self.__dict__.update(values)


# --- the registry -----------------------------------------------------------------


@dataclass
class Loaded:
    name: str
    dist: str = ""
    version: str = ""
    api: int | None = None
    status: str = "skipped"  # loaded | skipped | disabled
    error: str = ""
    hooks: dict = field(default_factory=dict)  # event -> [handler]
    commands: list = field(default_factory=list)
    tools: list = field(default_factory=list)
    failures: dict = field(default_factory=dict)  # (event, id(handler)) -> consecutive
    total_failures: int = 0

    @property
    def ok(self) -> bool:
        return self.status == "loaded"


class Registry:
    def __init__(self) -> None:
        self.records: list[Loaded] = []
        self.loaded = False
        self.surface = ""
        self.off = False
        self.originals: dict[str, Callable] = {}
        self._lock = threading.RLock()

    # loading

    def load(
        self,
        surface: str,
        core_version: str,
        eps: Iterable | None = None,
        disable: bool = False,
    ) -> None:
        with self._lock:
            if self.loaded:
                return
            self.loaded = True
            self.surface = surface
            if disable or disabled():
                self.off = True
                return
            skip = {s.strip() for s in os.environ.get("LIAISON_PLUGINS_DISABLE", "").split(",") if s.strip()}
            try:
                found = list(eps) if eps is not None else list(_entry_points(group=GROUP))
                found.sort(key=lambda e: (e.name, _dist_name(e)))
            except Exception as exc:  # unreadable metadata must not stop the core
                self.records.append(Loaded("<discovery>", error=_describe(exc)))
                _log("<discovery>", _describe(exc))
                return
            seen: set[str] = set()
            for ep in found:
                rec = Loaded(ep.name, dist=_dist_name(ep), version=_dist_version(ep))
                if ep.name in seen:
                    rec.error = "another plugin already uses this name"
                elif ep.name in skip:
                    rec.status = "disabled"
                    seen.add(ep.name)
                else:
                    seen.add(ep.name)
                    self._load_one(ep, rec, core_version)
                if rec.status == "skipped":
                    _log(rec.name, rec.error)
                self.records.append(rec)

    def _load_one(self, ep: Any, rec: Loaded, core_version: str) -> None:
        api = PluginAPI(ep.name, core_version)
        try:
            register = ep.load()
            if not callable(register) and hasattr(register, "register"):
                register = register.register
            wanted = getattr(register, "liaison_api", None)
            rec.api = wanted
            if wanted is not None and wanted != API_VERSION:
                raise RuntimeError(f"built for plugin API {wanted}, this liaison provides {API_VERSION}")
            register(api)  # nothing is committed until this returns
        except (Exception, SystemExit) as exc:
            rec.error = _describe(exc)
            return
        for event, fn in api._staged.hooks:
            rec.hooks.setdefault(event, []).append(fn)
        rec.commands = list(api._staged.commands)
        rec.tools = list(api._staged.tools)
        rec.status = "loaded"

    # dispatch

    @property
    def active(self) -> bool:
        return any(r.ok and r.hooks for r in self.records)

    def handlers(self, event: str) -> list[tuple[Loaded, Callable]]:
        out = []
        for rec in self.records:
            if not rec.ok:
                continue
            for fn in rec.hooks.get(event, ()):
                if rec.failures.get((event, id(fn)), 0) < MAX_FAILURES:
                    out.append((rec, fn))
        return out

    def failed(self, rec: Loaded, event: str, fn: Callable, why: str) -> None:
        with self._lock:
            key = (event, id(fn))
            rec.failures[key] = rec.failures.get(key, 0) + 1
            rec.total_failures += 1
            gave_up = rec.failures[key] >= MAX_FAILURES
        _log(rec.name, f"{event}: {why}" + (" (switched off for this process)" if gave_up else ""))

    def succeeded(self, rec: Loaded, event: str, fn: Callable) -> None:
        if rec.failures:
            with self._lock:
                rec.failures.pop((event, id(fn)), None)


REGISTRY = Registry()


def _describe(exc: BaseException) -> str:
    text = str(exc).strip()
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def _dist(ep: Any) -> Any:
    return getattr(ep, "dist", None)


def _dist_name(ep: Any) -> str:
    d = _dist(ep)
    try:
        return (d.metadata["Name"] if d is not None else "") or ""
    except Exception:
        return ""


def _dist_version(ep: Any) -> str:
    d = _dist(ep)
    try:
        return (d.version if d is not None else "") or ""
    except Exception:
        return ""


# --- public functions -------------------------------------------------------------


def load_plugins(
    surface: str,
    *,
    entry_points: Iterable | None = None,
    disable: bool = False,
) -> None:
    """Discover and load plugins, once per process. Never raises.

    `surface` is "cli" or "mcp". `disable` is the `--no-plugins` flag.
    `entry_points` replaces discovery (tests inject fake entry points).
    """
    from . import __version__

    REGISTRY.load(surface, __version__, eps=entry_points, disable=disable)


def reset() -> None:
    """Forget everything loaded. For tests."""
    global REGISTRY
    REGISTRY = Registry()


def strip_no_plugins_flag(argv: list[str]) -> tuple[list[str], bool]:
    """Remove a leading `--no-plugins` from `argv`.

    Plugins have to be switched off before the subcommands are known, so the flag
    is read from the raw arguments: anywhere before the first word that is not an
    option (or the value of `--workspace`).
    """
    out: list[str] = []
    found = False
    expect_value = False
    scanning = True
    for token in argv:
        if scanning:
            if expect_value:
                expect_value = False
            elif token == "--no-plugins":
                found = True
                continue
            elif token == "--workspace":
                expect_value = True
            elif not token.startswith("-"):
                scanning = False
        out.append(token)
    return out, found


def _emit_inline(event: str, values: dict) -> list:
    out = []
    for rec, fn in REGISTRY.handlers(event):
        try:
            out.append(fn(Ctx(event, values)))
            REGISTRY.succeeded(rec, event, fn)
        except Exception as exc:
            REGISTRY.failed(rec, event, fn, _describe(exc))
    return out


def _emit_bounded(event: str, values: dict) -> list:
    handlers = REGISTRY.handlers(event)
    if not handlers:
        return []
    deadline = time.monotonic() + _timeout()
    runs = []
    for rec, fn in handlers:
        box: list = []

        def run(fn=fn, box=box):
            try:
                box.append(("ok", fn(Ctx(event, values))))
            except BaseException as exc:  # a plugin may even raise SystemExit
                box.append(("err", exc))

        thread = threading.Thread(target=run, name=f"liaison-plugin-{rec.name}", daemon=True)
        thread.start()
        runs.append((rec, fn, thread, box))
    out = []
    for rec, fn, thread, box in runs:
        thread.join(max(0.0, deadline - time.monotonic()))
        if not box:
            REGISTRY.failed(rec, event, fn, "took too long and was abandoned")
        elif box[0][0] == "err":
            REGISTRY.failed(rec, event, fn, _describe(box[0][1]))
        else:
            REGISTRY.succeeded(rec, event, fn)
            out.append(box[0][1])
    return out


def emit(event: str, **values: Any) -> list:
    """Run every handler for `event` and return what they returned. Never raises."""
    if event not in EVENTS:
        raise ValueError(f"unknown event {event!r}")
    if not REGISTRY.active:
        return []
    if EVENTS[event] == "inline":
        return _emit_inline(event, values)
    return _emit_bounded(event, values)


def emit_lines(event: str, **values: Any) -> list[str]:
    """`emit` for events whose handlers return text: a string or a list of strings."""
    lines: list[str] = []
    for result in emit(event, **values):
        items = [result] if isinstance(result, str) else result
        if not isinstance(items, (list, tuple)):
            continue
        for item in items:
            if isinstance(item, str) and item.strip():
                lines.append(item.strip())
    return lines


def emit_before_append(entry: Any, *, store: Any, origin: str = "local") -> Any:
    """Let plugins adjust an entry before it is written. Always returns an entry."""
    from .schema import Entry

    if not REGISTRY.active:
        return entry
    for rec, fn in REGISTRY.handlers("before_append"):
        try:
            result = fn(Ctx("before_append", {"entry": entry, "store": store, "origin": origin}))
        except Exception as exc:
            REGISTRY.failed(rec, "before_append", fn, _describe(exc))
            continue
        if result is None:
            REGISTRY.succeeded(rec, "before_append", fn)
        elif isinstance(result, Entry):
            REGISTRY.succeeded(rec, "before_append", fn)
            entry = result
        else:
            REGISTRY.failed(rec, "before_append", fn, f"returned {type(result).__name__}, expected an Entry or None")
    return entry


def emit_server_start(*, surface: str, store_factory: Callable) -> None:
    """Fire `server_start` and arrange for `server_stop` at exit."""
    if not REGISTRY.active:
        return
    emit("server_start", surface=surface, store_factory=store_factory)
    atexit.register(emit, "server_stop", surface=surface)


def doctor_report(store: Any) -> tuple[list[str], list[str]]:
    """(lines, problems) the plugins contribute to `liaison doctor`."""
    problems: list[str] = []
    lines = emit_lines("doctor_lines", store=store, problem=problems.append)
    return lines, problems


# --- commands ---------------------------------------------------------------------


def register_commands(sub: Any, builtin: set | None = None) -> None:
    """Add every loaded plugin's subcommands to the argparse subparsers `sub`."""
    taken = set(builtin or ()) | set(sub.choices)
    for rec in REGISTRY.records:
        if not rec.ok:
            continue
        for cmd in rec.commands:
            if cmd.name in taken:
                _skip_command(rec, cmd, "the name is already taken")
                continue
            try:
                parser = sub.add_parser(cmd.name, help=cmd.help)
                if cmd.configure:
                    cmd.configure(parser)
                parser.set_defaults(_plugin_run=cmd.run, _plugin_name=rec.name)
            except Exception as exc:
                sub.choices.pop(cmd.name, None)
                _skip_command(rec, cmd, _describe(exc))
                continue
            taken.add(cmd.name)


def _skip_command(rec: Loaded, cmd: _Command, why: str) -> None:
    rec.commands = [c for c in rec.commands if c is not cmd]
    rec.error = (rec.error + "; " if rec.error else "") + f"command {cmd.name!r} skipped: {why}"
    _log(rec.name, f"command {cmd.name!r} skipped: {why}")


def dispatch(args: argparse.Namespace) -> int | None:
    """Run the plugin command `args` selected. None when it is not a plugin command."""
    run = getattr(args, "_plugin_run", None)
    if run is None:
        return None
    name = getattr(args, "_plugin_name", "?")
    try:
        return int(run(args) or 0)
    except KeyboardInterrupt:
        raise
    except Exception as exc:
        _log(name, f"command {getattr(args, 'cmd', '?')}: {_describe(exc)}")
        import sys

        print(f"liaison {getattr(args, 'cmd', '')}: plugin {name} failed: {_describe(exc)}", file=sys.stderr)
        return 1


# --- tools ------------------------------------------------------------------------


def collect_tools(builtin: Iterable[str]) -> list[_Tool]:
    """The tools to register, with name clashes resolved.

    A plugin tool may not take the name of a built-in tool unless it says
    `replace=True`, and two plugins may not claim the same name.
    """
    builtin = set(builtin)
    taken: set[str] = set()
    out: list[_Tool] = []
    for rec in REGISTRY.records:
        if not rec.ok:
            continue
        for tool in list(rec.tools):
            why = ""
            if tool.name in taken:
                why = "another plugin already provides this tool"
            elif tool.name in builtin and not tool.replace:
                why = "that is a built-in tool; pass replace=True to swap it"
            elif tool.replace and tool.name not in builtin:
                why = "replace=True but there is no built-in tool of that name"
            if why:
                rec.tools.remove(tool)
                rec.error = (rec.error + "; " if rec.error else "") + f"tool {tool.name!r} skipped: {why}"
                _log(rec.name, f"tool {tool.name!r} skipped: {why}")
                continue
            taken.add(tool.name)
            out.append(tool)
    return out


def remember_original(name: str, fn: Callable) -> None:
    """Keep a built-in tool's function so its replacement can delegate to it."""
    REGISTRY.originals.setdefault(name, fn)


def original_tool(name: str) -> Callable | None:
    """The built-in function behind a tool a plugin replaced, if it was replaced."""
    return REGISTRY.originals.get(name)


def record_failure(plugin: str, text: str) -> None:
    for rec in REGISTRY.records:
        if rec.name == plugin:
            rec.total_failures += 1
            rec.error = (rec.error + "; " if rec.error else "") + text
    _log(plugin, text)


# --- reporting --------------------------------------------------------------------


def summary() -> list[dict]:
    """One row per discovered plugin, for `liaison plugins` and `liaison doctor`."""
    rows = []
    for rec in REGISTRY.records:
        if rec.status == "loaded":
            status = "loaded"
            if rec.error:
                status += f" ({rec.error})"
        elif rec.status == "disabled":
            status = "disabled (LIAISON_PLUGINS_DISABLE)"
        else:
            status = f"skipped: {rec.error}" if rec.error else "skipped"
        extras = []
        if rec.commands:
            extras.append("commands: " + ", ".join(c.name for c in rec.commands))
        if rec.tools:
            extras.append(
                "tools: " + ", ".join(f"{t.name} (replaces built-in)" if t.replace else t.name for t in rec.tools)
            )
        if rec.total_failures:
            extras.append(f"handler failures: {rec.total_failures}")
        rows.append(
            {
                "name": rec.name,
                "distribution": " ".join(x for x in (rec.dist, rec.version) if x),
                "api": rec.api if rec.api is not None else API_VERSION,
                "status": status,
                "extras": "   ".join(extras),
                "loaded": rec.ok,
                "problem": rec.status == "skipped" or bool(rec.error),
            }
        )
    return rows


def render_summary() -> str:
    """The text of `liaison plugins`."""
    if REGISTRY.off:
        return "Plugins are turned off (LIAISON_NO_PLUGINS or --no-plugins)."
    rows = summary()
    if not rows:
        return "No plugins installed."
    width = max(len(r["name"]) for r in rows)
    dist = max(len(r["distribution"]) for r in rows)
    lines = [
        f"{r['name']:<{width}}   {r['distribution']:<{dist}}   api {r['api']}   {r['status']}"
        + (f"   {r['extras']}" if r["extras"] else "")
        for r in rows
    ]
    if any(r["problem"] for r in rows):
        lines.append(f"\nFailures are logged in {_home() / 'plugins.log'}")
    return "\n".join(lines)
