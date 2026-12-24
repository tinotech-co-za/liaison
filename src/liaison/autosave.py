"""Autosave: the session survives even when nothing closes it cleanly.

The premise of this tool is that a session can end abruptly -- that is the
entire reason it exists. So the one thing it must not do is depend on the model
remembering to call `liaison_handoff`. A model that hits its quota mid-turn
never gets the chance, and a force-quit client never gets to call anything at
all. Relying on the agent to save is relying on the failure mode.

Two mechanisms, deliberately different in cost:

  checkpoint   One JSON file per session, overwritten in place on an interval.
               It is scratch state, not context, so it does NOT go into the
               append-only log. Appending a log entry every couple of minutes
               would bury the actual context under bookkeeping -- the store
               would grow without the brief getting any better.

  close        Exactly one `boundary` entry appended to the log when the
               session ends, however it ends: a real handoff, a SIGTERM from
               the client, stdin closing, or the next session finding the
               checkpoint orphaned because the process was killed outright.

Recovery is what makes the checkpoint worth writing. `liaison_resume` adopts
any checkpoint whose process is gone, so a session that died silently still
becomes a line in the next brief instead of a hole in it.

Off with `LIAISON_AUTOSAVE=off`; interval in seconds with
`LIAISON_AUTOSAVE_INTERVAL` (default 30).
"""

from __future__ import annotations

import atexit
import json
import os
import signal
import sys
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from .schema import Entry, Provenance
from .store import Store

DEFAULT_INTERVAL = 30
MIN_INTERVAL = 5

# How much of the session's activity a checkpoint keeps. The tail is what
# matters -- what the session was doing when it died, not what it opened with.
MAX_SEARCHES = 12
MAX_TITLES = 12

# A checkpoint older than this is treated as abandoned even if its recorded pid
# looks alive, because pids are reused.
ORPHAN_AGE_SECONDS = 6 * 60 * 60

# Tools whose presence means a session was real work rather than a client
# probing the server. A session that only ran `liaison_status` leaves no trace.
_MEANINGFUL = {"liaison_resume", "liaison_note", "liaison_supersede", "liaison_handoff"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def autosave_enabled() -> bool:
    return os.environ.get("LIAISON_AUTOSAVE", "on").strip().lower() not in {
        "off",
        "0",
        "false",
        "no",
        "disabled",
    }


def autosave_interval() -> int:
    try:
        return max(MIN_INTERVAL, int(os.environ.get("LIAISON_AUTOSAVE_INTERVAL", "")))
    except ValueError:
        return DEFAULT_INTERVAL


def _pid_alive_windows(pid: int, kernel32=None, last_error=None) -> bool:
    """Is this pid a running process, asked the way Windows allows.

    `os.kill(pid, 0)` is the POSIX idiom for this and on Windows it is a trap:
    any signal other than the two console events is delivered as
    TerminateProcess, so "is it alive?" would kill another client's session.
    The two parameters exist so the call sequence can be tested off Windows.
    """
    import ctypes
    from ctypes import wintypes

    if kernel32 is None:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        last_error = ctypes.get_last_error
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return last_error() == 5  # ERROR_ACCESS_DENIED: exists, not ours
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _pid_alive(pid: int | None) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if sys.platform == "win32":
        return _pid_alive_windows(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by someone else
    except OSError:
        return False
    return True


def _is_live(data: dict) -> bool:
    """Is the session that wrote this checkpoint still running?

    The pid decides, unless the checkpoint is too old to trust.
    """
    seen = data.get("last_seen") or data.get("last_activity")
    if _age_seconds(seen) > ORPHAN_AGE_SECONDS:
        return False
    return _pid_alive(data.get("pid"))


def _age_seconds(iso: str | None) -> float:
    if not iso:
        return float("inf")
    try:
        then = datetime.fromisoformat(iso)
    except ValueError:
        return float("inf")
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - then).total_seconds()


def _human_duration(start: str | None, end: str | None) -> str:
    try:
        a = datetime.fromisoformat(start or "")
        b = datetime.fromisoformat(end or "")
    except ValueError:
        return "unknown duration"
    mins = max(0, int((b - a).total_seconds() // 60))
    if mins < 60:
        return f"{mins}m"
    return f"{mins // 60}h{mins % 60:02d}m"


def digest(snapshot: dict) -> str:
    """Render a checkpoint into the body of a boundary entry.

    This lands in the brief as the "last session ended" line, which is the most
    read line in the whole document. It has to say what the session was doing,
    not how many times it called things.
    """
    counts = snapshot.get("counts") or {}
    total = sum(counts.values())
    calls = ", ".join(f"{name.replace('liaison_', '')} {n}" for name, n in sorted(counts.items())) or "no tool calls"
    span = _human_duration(snapshot.get("started_at"), snapshot.get("last_activity"))

    lines = [
        "Autosaved: this session ended without a handoff note, so the "
        "description below was assembled from what it did, not from what it "
        "meant to do. Treat it as a pointer, not as a summary.",
        f"{total} tool call(s) over {span} ({calls}).",
    ]
    titles = snapshot.get("titles") or []
    if titles:
        lines.append("Recorded: " + "; ".join(f'"{t}"' for t in titles[-MAX_TITLES:]) + ".")
    searches = snapshot.get("searches") or []
    if searches:
        lines.append("Was looking for: " + "; ".join(f'"{q}"' for q in searches[-MAX_SEARCHES:]) + ".")
    if focus := snapshot.get("focus"):
        lines.append(f'Resumed with focus "{focus}".')
    return "\n".join(lines)


class SessionRecorder:
    """Tracks one server process's session and makes sure it lands on disk."""

    def __init__(
        self,
        store_factory: Callable[[], Store],
        agent: str | None = None,
        session_id: str | None = None,
    ):
        self._store_factory = store_factory
        self._store: Store | None = None
        self.agent = agent or os.environ.get("LIAISON_AGENT")
        self.session_id = session_id or os.environ.get("LIAISON_SESSION") or uuid.uuid4().hex[:12]
        self.started_at = _now()
        self.last_activity = self.started_at
        # last_activity is when the session last did something; last_seen is
        # when we last confirmed it is still running. Without the second, a
        # quiet session and a dead one look identical to another client.
        self.last_seen = self.started_at
        self.focus: str | None = None

        self._counts: Counter[str] = Counter()
        self._searches: list[str] = []
        self._titles: list[str] = []
        self._lock = threading.RLock()
        self._dirty = False
        self._closed = False
        self._handoff_mark: int | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # --- plumbing --------------------------------------------------------

    def store(self) -> Store:
        if self._store is None:
            self._store = self._store_factory()
        return self._store

    def _checkpoint_path(self) -> Path:
        d = self.store().root / "sessions"
        d.mkdir(parents=True, exist_ok=True)
        return d / f"{self.session_id}.json"

    def _snapshot(self) -> dict:
        return {
            "session": self.session_id,
            "agent": self.agent,
            "pid": os.getpid(),
            "started_at": self.started_at,
            "last_activity": self.last_activity,
            "last_seen": self.last_seen,
            "focus": self.focus,
            "counts": dict(self._counts),
            "searches": list(self._searches),
            "titles": list(self._titles),
        }

    def meaningful(self) -> bool:
        with self._lock:
            return any(self._counts.get(t) for t in _MEANINGFUL)

    # --- recording -------------------------------------------------------

    def record(
        self,
        tool: str,
        title: str | None = None,
        query: str | None = None,
        agent: str | None = None,
        focus: str | None = None,
    ) -> None:
        with self._lock:
            if self._closed:
                return
            self._counts[tool] += 1
            self.last_activity = _now()
            if agent:
                self.agent = agent
            if focus:
                self.focus = focus
            if title:
                self._titles.append(title)
                del self._titles[:-MAX_TITLES]
            if query:
                self._searches.append(query)
                del self._searches[:-MAX_SEARCHES]
            self._dirty = True
        # Flush on every call, not only on the interval. A checkpoint that is
        # up to one interval stale describes a session that has already moved
        # on, and the moment it matters -- the process being killed between
        # ticks -- is exactly when it is most out of date. Tool calls are
        # human-paced and the file is a few hundred bytes, so the interval
        # below is a backstop for a failed write, not the primary mechanism.
        self.flush()

    def mark_handoff(self) -> None:
        """Record that a real handoff wrote its own boundary.

        Autosave must not follow an explicit, human-meaningful handoff note
        with a weaker machine-generated one -- unless the session carried on
        working afterwards, in which case that later work does need closing.
        """
        with self._lock:
            self._handoff_mark = sum(self._counts.values())
        self._drop_checkpoint()

    # --- persistence -----------------------------------------------------

    def flush(self, force: bool = False, heartbeat: bool = False) -> Path | None:
        with self._lock:
            if self._closed or not self.meaningful():
                return None
            if not (self._dirty or force or heartbeat):
                return None
            self.last_seen = _now()
            snapshot = self._snapshot()
            self._dirty = False
        try:
            path = self._checkpoint_path()
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
            os.replace(tmp, path)  # atomic: half a checkpoint is worse than none
            return path
        except OSError:
            # Autosave is a safety net. A safety net that can take the server
            # down is a liability, so a failed checkpoint is silent.
            return None

    def close(
        self,
        reason: str = "process exit",
        note: str = "",
        agent: str | None = None,
    ) -> Entry | None:
        """Append the session's single end-boundary and drop the checkpoint.

        Idempotent by design: `liaison_handoff` calls it with a real note, and
        the exit hooks call it again on the way out. The first call wins, so an
        explicit handoff note is never overwritten by an autosaved digest.
        """
        with self._lock:
            if self._closed:
                return None
            self._closed = True
            if agent:
                self.agent = agent
            snapshot = self._snapshot()
            worth_recording = any(self._counts.get(t) for t in _MEANINGFUL)
            if self._handoff_mark is not None and sum(self._counts.values()) <= self._handoff_mark:
                worth_recording = False
        self._stop.set()

        entry = None
        try:
            if worth_recording:
                store = self.store()
                entry = store.append(
                    Entry(
                        workspace=store.workspace,
                        kind="boundary",
                        title=f"Session ended ({reason})",
                        body=note.strip() or digest(snapshot),
                        provenance=Provenance(
                            author=os.environ.get("LIAISON_AUTHOR", os.environ.get("USER", "unknown")),
                            agent=self.agent,
                            model=os.environ.get("LIAISON_MODEL"),
                            session=self.session_id,
                        ),
                    )
                )
        except Exception:
            pass
        finally:
            self._drop_checkpoint()
        return entry

    def _drop_checkpoint(self) -> None:
        try:
            self._checkpoint_path().unlink(missing_ok=True)
        except OSError:
            pass

    # --- the interval ----------------------------------------------------

    def start(self) -> None:
        if self._thread is not None or not autosave_enabled():
            return
        self._thread = threading.Thread(target=self._loop, name="liaison-autosave", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        interval = autosave_interval()
        while not self._stop.wait(interval):
            try:
                # heartbeat=True: refresh liveness even with nothing new to
                # say, so a concurrent client can tell the difference between
                # a session thinking quietly and a session that died.
                self.flush(heartbeat=True)
            except Exception:
                pass


def install_exit_hooks(recorder: SessionRecorder) -> None:
    """Close the session on every exit path the OS gives us.

    stdin closing ends `mcp.run()` normally and atexit covers that. Clients
    that stop a server by signalling it do not get there on their own, so the
    signal handlers exist to turn a kill into a clean close -- and then to let
    the original handler run, so we do not change how the process dies.
    """

    def _close(reason: str) -> None:
        try:
            recorder.close(reason=reason)
        except Exception:
            pass

    atexit.register(_close, "process exit")

    # "received": a Python handler has started. "closing": a close is running.
    # Plain flags, because a signal handler must not take a non-reentrant lock.
    state = {"received": False, "closing": False}
    hooked: set[int] = set()

    for signame in ("SIGTERM", "SIGHUP", "SIGINT"):
        sig = getattr(signal, signame, None)
        if sig is None:
            continue
        try:
            previous = signal.getsignal(sig)

            def handler(signum, frame, _prev=previous, _name=signame):
                state["received"] = True
                if state["closing"]:
                    return  # a repeat must not end the process halfway through the close
                state["closing"] = True
                try:
                    _close(f"client disconnected ({_name})")
                finally:
                    state["closing"] = False
                if callable(_prev):
                    _prev(signum, frame)
                elif _prev == signal.SIG_DFL:
                    signal.signal(signum, signal.SIG_DFL)
                    os.kill(os.getpid(), signum)

            signal.signal(sig, handler)
            hooked.add(sig)
        except (ValueError, OSError, AttributeError):
            # Not the main thread, or the platform has no such signal. atexit
            # still covers the ordinary path.
            continue

    _wake_main_thread_on(hooked, state)


def _wake_main_thread_on(signums: set[int], state: dict) -> None:
    """Make sure a signal handler runs even while the main thread is blocked.

    Python runs signal handlers on the main thread, between bytecodes. A signal
    that lands just before the event loop blocks, or on another thread, does not
    interrupt that wait, so the handler stays pending until the client sends
    something else. A killed server then neither records the session nor exits.
    The wakeup fd is written the moment the signal arrives, so a helper thread
    can signal the main thread again until the handler has started.
    """
    if not signums or not hasattr(signal, "pthread_kill"):
        return  # Windows: no pthread_kill, and terminate runs no handler anyway
    try:
        read_fd, write_fd = os.pipe()
        os.set_blocking(write_fd, False)
        previous = signal.set_wakeup_fd(write_fd, warn_on_full_buffer=False)
        if previous != -1:  # someone else is listening: leave theirs in place
            signal.set_wakeup_fd(previous)
            os.close(read_fd)
            os.close(write_fd)
            return
    except (ValueError, OSError):
        return
    main_thread = threading.get_ident()

    def watch() -> None:
        while (byte := os.read(read_fd, 1)) and byte[0] not in signums:
            pass
        while byte and not state["received"]:
            time.sleep(0.05)
            if not state["received"]:
                signal.pthread_kill(main_thread, byte[0])

    threading.Thread(target=watch, name="liaison-signal-wake", daemon=True).start()


def live_sessions(store: Store, exclude: str | None = None) -> list[dict]:
    """Checkpoints belonging to sessions that are still running.

    The complement of `recover_orphans`, and the reason the checkpoint is worth
    writing every few seconds rather than only at the end. Without this a
    concurrent client sees only the log -- which says nothing at all while
    another session is mid-thought -- and concludes the work went cold.
    """
    directory = store.root / "sessions"
    if not directory.is_dir():
        return []
    out: list[dict] = []
    for path in sorted(directory.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if exclude and data.get("session") == exclude:
            continue
        if _is_live(data):
            out.append(data)
    return out


def describe_live(data: dict) -> str:
    """One line a receiving model can act on, with its staleness stated."""
    agent = data.get("agent") or "unknown client"
    calls = sum((data.get("counts") or {}).values())
    idle = _age_seconds(data.get("last_activity"))
    seen = _age_seconds(data.get("last_seen") or data.get("last_activity"))

    def ago(seconds: float) -> str:
        if seconds < 90:
            return f"{int(seconds)}s ago"
        if seconds < 5400:
            return f"{int(seconds // 60)}m ago"
        return f"{seconds / 3600:.1f}h ago"

    bits = [f"`{agent}` is running now (confirmed {ago(seen)}, last did something {ago(idle)}, {calls} tool call(s))"]
    titles = data.get("titles") or []
    searches = data.get("searches") or []
    if titles:
        bits.append("recording: " + "; ".join(f'"{t}"' for t in titles[-3:]))
    if searches:
        bits.append("looking for: " + "; ".join(f'"{q}"' for q in searches[-3:]))
    if not titles:
        bits.append(
            "it has written nothing to the log yet, so the entries above do not reflect what it is currently doing"
        )
    return " - ".join(bits)


def recover_orphans(store: Store, current_session: str | None = None) -> list[Entry]:
    """Fold checkpoints left behind by dead sessions into the log.

    This is the payoff for writing checkpoints at all: a session killed by a
    quota error, an OOM, or a laptop lid never ran any close path, and without
    this its work would be visible only as an absence in the next brief.
    """
    directory = store.root / "sessions"
    if not directory.is_dir():
        return []

    adopted: list[Entry] = []
    for path in sorted(directory.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            continue

        if current_session and data.get("session") == current_session:
            continue
        if _is_live(data):
            continue  # a running session still owns this checkpoint

        adopted.append(
            store.append(
                Entry(
                    workspace=store.workspace,
                    kind="boundary",
                    title="Session ended (autosave: recovered after the client stopped)",
                    body=digest(data),
                    provenance=Provenance(
                        agent=data.get("agent"),
                        session=data.get("session"),
                    ),
                )
            )
        )
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    return adopted
