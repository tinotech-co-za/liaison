"""Automatic capture: reading the conversation instead of waiting to be told.

Everything else in this codebase depends on a model choosing to call a tool,
and a model that treats recording as optional produces an empty store at
exactly the moment someone needs it. That is not a flaw in the instructions,
it is a flaw in the mechanism: the user should never have to say "save this",
any more than they tell a camera roll to back up.

Coding clients write the conversation to disk as it happens. So liaison can
read it directly and capture unattended -- no tool call, no model judgement,
nothing to remember. The client harness triggers this on its own events, which
is the difference between capture that usually happens and capture that always
does.

Two rules that are not negotiable:

  Capture stays on this machine. A conversation contains whatever the user
  happened to say, so nothing here leaves the store it was written to.

  Capture is INCREMENTAL and idempotent. A watermark per session means running
  it a hundred times costs nothing and duplicates nothing, so it can be wired
  to fire as often as the client allows.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import time
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

from . import registry
from .schema import Entry, Provenance
from .store import Store, default_root, workspace_id

# What is stored is the whole turn. Cutting at capture time is irreversible: the
# log is append-only, so a cut body can never be completed and the stub would be
# the only record of that turn. Size is handled where it hurts, when a brief or
# an excerpt is built (handoff.py, conversations.py), which can always fetch
# more by id.
#
# This ceiling exists only so one pasted log file cannot make a single gigantic
# entry. It is far above anything typed or any reply measured on real
# transcripts (longest reply seen: ~6 KB), and a turn that does hit it says so
# and says where the rest is.
MAX_TURN_CHARS = 100_000

# Injected scaffolding that is not the user talking. Capturing it would fill
# the store with the harness talking to itself.
_NOT_THE_USER = (
    "<system-reminder",
    "<command-name",
    "<local-command",
    "Base directory for this skill:",
    "Caveat: The messages below",
    # Codex injects the operator files as the first user turn. It is not the
    # person talking, and using it as the conversation title made hundreds of
    # chats indistinguishable ("# AGENTS.md instructions ...").
    "# AGENTS.md instructions",
    "<INSTRUCTIONS>",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# T3 Code replays a switched-from thread into the new provider's session as labelled
# messages, "[Historical user; user_message; thread=...". They are in the transcript as
# user and assistant rows but nobody said them in this chat; the originals are captured
# from their own sessions, so keeping these would record everything twice.
_REPLAYED_HISTORY = re.compile(r"^\[Historical (user|assistant); ")

# Injected scaffolding arrives as an XML-ish tag: <heartbeat>, <system-reminder>,
# <environment_context>. Ordinary prose does not open with a lowercase tag, so
# this catches the harness talking to itself without swallowing what a person
# actually typed.
_SCAFFOLD_TAG = re.compile(r"^<[a-z][a-z0-9_-]*[ >\n]")


def _content_text(content) -> str:
    """Pull the human-readable text out of whatever shape a client uses."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and part.get("type") in ("text", "input_text", "output_text", None):
                parts.append(part.get("text", ""))
        return "\n".join(p for p in parts if p)
    return ""


def _as_turn(row: dict, session_cwd: str = "") -> dict | None:
    """Normalise one transcript row into a turn, or None if it is not one.

    Two client families, two shapes, one reader. Adding a client here is a
    dozen lines rather than a parallel pipeline, which matters because a
    capture path that only works for the client it was written against is the
    failure this module exists to prevent.
    """
    kind = row.get("type")

    # Claude Code: {"type":"user"|"assistant","uuid":...,"message":{"content":...}}
    # An assistant message is written as one row per content block (thinking,
    # text, tool_use), each with its own uuid. _content_text keeps only the text
    # blocks, so a row that was a tool call or hidden reasoning comes out empty
    # and is dropped by the caller; what remains is exactly what the person saw.
    if kind in ("user", "assistant") and not row.get("isSidechain"):
        message = row.get("message") or {}
        model = message.get("model") or ""
        if model == "<synthetic>":
            return None  # client-generated filler ("No response requested."), not the model
        return {
            "uuid": row.get("uuid", ""),
            "at": row.get("timestamp", ""),
            "text": _content_text(message.get("content")),
            "session": row.get("sessionId", ""),
            "cwd": row.get("cwd", ""),
            "client": "claude-code",
            "role": kind,
            "model": model,
        }

    # Codex: {"type":"response_item","payload":{"role":"user"|"assistant","content":[...]}}
    # (role "developer" is the client's own instructions and is never captured.)
    if kind == "response_item":
        payload = row.get("payload") or {}
        if payload.get("type", "message") == "message" and payload.get("role") in ("user", "assistant"):
            return {
                "uuid": payload.get("id") or f"ord-{row.get('ordinal', '')}",
                "at": row.get("timestamp", ""),
                "text": _content_text(payload.get("content")),
                "session": "",
                "cwd": session_cwd,
                "client": "codex",
                "role": payload["role"],
                "model": "",
            }
    return None


def read_turns(transcript: str | Path) -> list[dict]:
    """The conversation's turns, in order, with the scaffolding stripped out.
    Each has a `role`: "user" for the person, "assistant" for the visible reply."""
    return read_transcript(transcript)[0]


def _codex_title(session: str) -> str:
    """Codex keeps thread names in a small index beside its sessions."""
    if not session:
        return ""
    index = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "session_index.jsonl"
    title = ""
    try:
        with open(index, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and row.get("id") == session:
                    title = row.get("thread_name") or title  # later lines win
    except OSError:
        pass
    return title.strip()


def read_transcript(transcript: str | Path) -> tuple[list[dict], dict]:
    """(turns, meta). `meta["title"]` is the title the client itself gave the
    conversation, if it records one: Claude Code writes `ai-title` rows, Codex
    keeps a name in its session index."""
    turns: list[dict] = []
    meta: dict = {"title": ""}
    session_cwd = ""
    codex_session = ""
    # Streamed, never slurped. A long Codex session is a transcript of well over
    # 100 MB, almost all of it tool output we discard; reading it whole cost
    # over a gigabyte of memory on every scan, from a background job that is
    # supposed to be invisible. One line at a time keeps memory at the size of
    # the longest line, whatever the file.
    try:
        fh = open(transcript, encoding="utf-8", errors="replace")
    except OSError:
        return turns, meta

    with fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            if row.get("type") == "session_meta":
                payload = row.get("payload") or {}
                session_cwd = payload.get("cwd") or session_cwd
                codex_session = payload.get("id") or codex_session
                continue
            if row.get("type") == "ai-title":
                meta["title"] = (row.get("aiTitle") or meta["title"]).strip()  # the latest wins
                continue
            turn = _as_turn(row, session_cwd)
            if not turn:
                continue
            text = (turn["text"] or "").strip()
            if not text:
                continue
            # Scaffolding is injected as if the person had said it; a reply is
            # never scaffolding, and one that opens with a tag is just a reply.
            if turn["role"] == "user" and (text.startswith(_NOT_THE_USER) or _SCAFFOLD_TAG.match(text)):
                continue
            if _REPLAYED_HISTORY.match(text):
                continue
            turn["text"] = text
            if turn["client"] == "codex" and not turn["session"]:
                turn["session"] = codex_session
            turns.append(turn)
    if codex_session and not meta["title"]:
        meta["title"] = _codex_title(codex_session)
    return turns, meta


def _modified(path: Path) -> float | None:
    """The modification time, or None for a file that has vanished or cannot be stat'ed (a broken link)."""
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def find_transcript(session_id: str = "", cwd: str = "") -> Path | None:
    """Locate the client's transcript without being told where it is.

    Hook payloads differ between clients and versions, and a capture that only
    works when the harness happens to pass a path is a capture that silently
    stops working. The layout is derivable: Claude Code stores transcripts
    under ~/.claude/projects/<cwd with separators replaced>/<session>.jsonl.
    """
    base = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")) / "projects"
    if not base.is_dir():
        return None

    target = Path(cwd or os.getcwd()).resolve()
    slug = str(target).replace("/", "-").replace("\\", "-")
    candidates = [base / slug]
    # Fall back to scanning: a client may sanitise the name slightly differently.
    if not candidates[0].is_dir():
        candidates = [d for d in base.iterdir() if d.is_dir() and d.name.endswith(target.name)]

    for directory in candidates:
        if not directory.is_dir():
            continue
        if session_id:
            exact = directory / f"{session_id}.jsonl"
            if exact.is_file():
                return exact
        logs = [(m, f) for f in directory.glob("*.jsonl") if (m := _modified(f)) is not None]
        if logs:
            return max(logs, key=lambda pair: pair[0])[1]
    return None


def discover(cwd: str = "") -> list[dict]:
    """Every client transcript on this machine, newest first.

    A hook gives instant capture on clients that fire lifecycle events. This
    gives universal capture on every client that writes its conversation down
    -- which, so far, is all of them. One periodic scan therefore covers the
    clients that expose no hook at all, and the two mechanisms together are
    why capture does not depend on any single vendor's cooperation.
    """
    found: list[dict] = []

    claude = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")) / "projects"
    if claude.is_dir():
        for log in claude.glob("*/*.jsonl"):
            modified = _modified(log)
            if modified is not None:
                found.append({"path": log, "client": "claude-code", "modified": modified})

    codex = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "sessions"
    if codex.is_dir():
        for log in codex.glob("**/rollout-*.jsonl"):
            modified = _modified(log)
            if modified is not None:
                found.append({"path": log, "client": "codex", "modified": modified})

    # Cursor keeps conversations in a database, not a transcript file, so it has its
    # own reader (cursor.py). It still joins the same scan, which is the point:
    # one timer covers every client regardless of how each one stores its chats.
    try:
        from . import cursor

        db = cursor.state_db()
        if db:
            found.append({"path": db, "client": "cursor", "modified": cursor.modified(db)})
    except Exception:
        pass

    # OpenCode is the same story: one SQLite file, its own reader.
    try:
        from . import opencode

        db = opencode.state_db()
        if db:
            found.append({"path": db, "client": "opencode", "modified": opencode.modified(db)})
    except Exception:
        pass

    return sorted(found, key=lambda f: f["modified"], reverse=True)


# --- locks -------------------------------------------------------------------
# The Stop hook, the 2-minute scan and a hand-run backfill are separate processes
# and will sometimes overlap. Each decides what is new from a watermark and then
# appends; two of them doing that for one session at once would both see the same
# turns as new and write them twice.


@contextlib.contextmanager
def _file_lock(path: Path, wait: float):
    """An exclusive lock on `path`. Waits up to `wait` seconds (0 = try once);
    yields True if held, False if someone else has it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+b")
    held = False
    deadline = time.time() + wait
    try:
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                held = True
                break
            except OSError:
                if time.time() >= deadline:
                    break
                time.sleep(0.1)
        yield held
    finally:
        if held:
            with contextlib.suppress(OSError):
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        fh.close()


# --- projects capture must leave alone -----------------------------------------
# Capture files each chat under the project it ran in, which means it writes into
# every project's store, including ones that must not be touched. A project listed
# here is skipped by the hook, the scan and every client reader, and its store is not
# even created or opened. One name per line in <store root>/capture-exclude.txt.


def _exclude_file() -> Path:
    return Path(default_root()) / "capture-exclude.txt"


def excluded_workspaces() -> set[str]:
    try:
        lines = _exclude_file().read_text(encoding="utf-8").splitlines()
    except OSError:
        return set()
    return {ln.strip() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")}


def set_capture_excluded(workspace: str, on: bool) -> set[str]:
    names = excluded_workspaces()
    if on:
        names.add(workspace)
    else:
        names -= {name for name in names if registry.canonical(name) == registry.canonical(workspace)}
    path = _exclude_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(sorted(names)) + ("\n" if names else ""), encoding="utf-8")
    os.replace(tmp, path)
    return names


def is_excluded(workspace: str) -> bool:
    """Linked names are one project, so excluding any of them excludes it."""
    wanted = registry.canonical(workspace)
    return any(registry.canonical(name) == wanted for name in excluded_workspaces())


def store_for_capture(workspace: str) -> Store | None:
    """The store to capture into, or None if that project is excluded. The check comes
    first so an excluded project's directory is never created or opened."""
    if is_excluded(workspace):
        return None
    return Store(workspace)


# --- agents capture must leave alone -----------------------------------------
# Some clients are driven by automation rather than a person, such as scheduled
# jobs and bots. Their sessions are real but their "turns"
# are machine prompts, and filing them as project memory buries the notes a
# person wrote. An agent listed here is skipped by every capture path. One name
# per line in <store root>/capture-skip-agents.txt.


def _skip_agents_file() -> Path:
    return Path(default_root()) / "capture-skip-agents.txt"


def skipped_agents() -> set[str]:
    try:
        lines = _skip_agents_file().read_text(encoding="utf-8").splitlines()
    except OSError:
        return set()
    return {ln.strip().lower() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")}


def set_agent_capture_skipped(agent: str, on: bool) -> set[str]:
    names = skipped_agents()
    names.add(agent.strip().lower()) if on else names.discard(agent.strip().lower())
    path = _skip_agents_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(sorted(names)) + ("\n" if names else ""), encoding="utf-8")
    os.replace(tmp, path)
    return names


def _scan_state_path() -> Path:
    return Path(default_root()) / "scan-state.json"


def _load_scan_state() -> dict:
    try:
        return json.loads(_scan_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_scan_state(state: dict) -> None:
    path = _scan_state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def capture_all(store: Store | None = None, since_hours: float = 24.0, force: bool = False) -> dict:
    """Capture from every client touched recently. The universal floor.

    Skips any transcript whose modification time has not moved since the last
    scan, so a run that has nothing to do costs a handful of stat() calls
    rather than re-reading megabytes. That distinction decides whether this is
    something a user leaves running on a two-minute timer or something they
    turn off after a week -- and a backup people switch off is not a backup.
    """
    # One scan at a time. If another is already running (a long backfill, say) this
    # one has nothing to add and returns at once rather than queueing behind it.
    with _file_lock(Path(default_root()) / ".scan.lock", wait=0) as held:
        if not held:
            return {}
        return _capture_all_locked(store, since_hours, force)


def _capture_all_locked(store: Store | None, since_hours: float, force: bool) -> dict:
    cutoff = time.time() - since_hours * 3600
    state = {} if force else _load_scan_state()
    results: dict = {}
    # What the next scan may skip. A transcript goes in only once it has actually been
    # read: one skipped for being older than this scan's window, or one that failed to
    # read, must still be picked up by a wider window or the next attempt.
    done: dict = {}

    for found in discover():
        key = str(found["path"])
        mtime = found["modified"]
        if mtime < cutoff:
            if key in state:
                done[key] = state[key]
            continue
        if not force and state.get(key) == mtime:
            done[key] = mtime
            continue  # untouched since the last scan; nothing to read
        try:
            if found["client"] == "cursor":
                from . import cursor

                saved = cursor.capture(found["path"], store=store)
            elif found["client"] == "opencode":
                from . import opencode

                saved = opencode.capture(found["path"], store=store)
            else:
                saved = capture(found["path"], store=store, agent=found["client"])
        except Exception:
            continue
        done[key] = mtime
        if saved:
            results[key] = {"client": found["client"], "captured": len(saved)}

    _save_scan_state(done)
    return results


# --- watermark --------------------------------------------------------------


def _mark_path(store: Store, session: str) -> Path:
    d = store.root / "capture"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{session or 'unknown'}.json"


def _read_mark(store: Store, session: str) -> dict:
    try:
        return json.loads(_mark_path(store, session).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _load_mark(store: Store, session: str) -> set[str]:
    return set(_read_mark(store, session).get("seen", []))


def _save_mark(store: Store, session: str, seen: Iterable[str], conv: dict | None = None, full: bool = False) -> None:
    path = _mark_path(store, session)
    data = {"seen": sorted(seen), "updated_at": _now()}
    if full:
        data["full"] = True  # written by a version that keeps whole turns and both speakers
    if conv:
        data["conv"] = conv
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


# --- the one function a hook calls -----------------------------------------


def capture(transcript: str | Path, store: Store | None = None, agent: str = "", limit: int = 0) -> list[Entry]:
    """Save every turn not already saved. Safe to call constantly.

    Returns only what was newly written, so a caller can tell the difference
    between "nothing to do" and "nothing worked".
    """
    turns, meta = read_transcript(transcript)
    if not turns:
        return []

    # A turn belongs to the project it was said in, not to whichever directory
    # the scan happened to run from. Filing everything under the caller's
    # workspace is how a user ends up finding another project's conversation
    # in this project's brief -- which is exactly the confusion this tool sold
    # itself on preventing.
    if store is None:
        by_project: dict[str, list[dict]] = {}
        for turn in turns:
            by_project.setdefault(turn.get("cwd") or os.getcwd(), []).append(turn)
        written: list[Entry] = []
        for cwd, group in by_project.items():
            target = store_for_capture(workspace_id(cwd))
            if target is None:
                continue
            written.extend(_write_group(target, group, agent, limit, title=meta["title"], cwd=cwd))
        return written

    return _write_group(store, turns, agent, limit, title=meta["title"])


def _note_conversation(
    store: Store, session: str, agent: str, title: str, first_turn: str, cwd: str, mark: dict
) -> dict | None:
    """Record that this conversation exists, and what it is called.

    One entry per conversation, written when it is first seen and again only if
    the client gives it a better title (Claude Code names a chat a few turns in).
    Superseding rather than editing keeps the log append-only.
    """
    if not session:
        return mark.get("conv")
    prev = mark.get("conv") or {}
    wanted = title or prev.get("title") or _headline(first_turn)
    if prev.get("title") == wanted:
        return prev
    # A real client title replaces a placeholder taken from the first message;
    # a placeholder never replaces a real title.
    if prev.get("real") and not title:
        return prev
    entry = store.append(
        Entry(
            workspace=store.workspace,
            kind="conversation",
            title=wanted,
            body=json.dumps({"cwd": cwd}),
            supersedes=prev.get("id") or None,
            provenance=Provenance(agent=agent or os.environ.get("LIAISON_AGENT") or "unknown client", session=session),
        )
    )
    return {"id": entry.id, "title": wanted, "real": bool(title) or bool(prev.get("real"))}


_CUT = re.compile(r"… \[(\d+) chars; full text in [^\]]*\]\Z")


def _repair_cut_turns(store: Store, session: str, agent: str, turns: list[dict]) -> int:
    """Complete turns that an earlier version stored cut off at 1,600 characters.

    The log is append-only, so a cut entry cannot be edited; it is superseded by
    a new entry holding the whole turn, written at the original time so the
    conversation keeps its order. Only possible while the client's own transcript
    is still on this machine -- which is why this runs the first time a session is
    read after the upgrade, not on a schedule. A cut entry whose transcript is gone
    stays as it is; nothing can recover text that exists nowhere.
    """
    fixed = 0
    by_at = {t["at"]: t for t in turns if t.get("at") and t.get("role") == "user"}
    if not by_at:
        return 0
    gone = store.superseded_ids()
    for e in store.all():
        if (
            e.kind != "transcript"
            or e.id in gone
            or e.provenance.session != (session or None)
            or (e.provenance.agent or "") != (agent or e.provenance.agent or "")
        ):
            continue
        m = _CUT.search(e.body)
        full = by_at.get(e.created_at)
        if not m or not full:
            continue
        prefix = e.body[: m.start()].rstrip()
        if not full["text"].startswith(prefix):
            continue
        store.append(
            Entry(
                workspace=store.workspace,
                kind="transcript",
                title=e.title,
                role="user",
                body=_bounded(full["text"], "the client transcript"),
                created_at=e.created_at,
                supersedes=e.id,
                provenance=e.provenance,
            )
        )
        fixed += 1
    return fixed


def _bounded(text: str, where: str) -> str:
    if len(text) <= MAX_TURN_CHARS:
        return text
    return text[:MAX_TURN_CHARS].rstrip() + f"… [{len(text)} chars; the rest is in {where}]"


def _write_group(
    store: Store,
    turns: list[dict],
    agent: str,
    limit: int,
    where: str = "the client transcript",
    title: str = "",
    cwd: str = "",
    honour_exclusions: bool = True,
) -> list[Entry]:
    # A chat import names its destination on purpose; everything automatic honours the list.
    if honour_exclusions and is_excluded(store.workspace):
        return []
    # Automated clients write machine prompts, not the person's context.
    if (agent or "").strip().lower() in skipped_agents():
        return []
    # Deciding what is new and appending it is one step: nobody else may do the same
    # for this store in between, or the same turns are written twice.
    with _file_lock(store.root / ".capture.lock", wait=120):
        return _write_group_locked(store, turns, agent, limit, where, title, cwd)


def _write_group_locked(
    store: Store, turns: list[dict], agent: str, limit: int, where: str, title: str, cwd: str
) -> list[Entry]:
    session = next((t["session"] for t in reversed(turns) if t.get("session")), "")
    mark = _read_mark(store, session)
    # Older versions filed every Codex session under one shared mark, because
    # Codex turns carried no session id. Honour it, or the first scan after an
    # upgrade would save every Codex turn a second time.
    seen = set(mark.get("seen", [])) | (_load_mark(store, "") if session else set())
    # Older versions kept only the person's messages, and cut long ones. A session
    # captured then is revisited once: its replies are added (they were never in
    # `seen`) and any cut message is completed.
    repaired = 0
    if seen and not mark.get("full"):
        repaired = _repair_cut_turns(store, session, agent, turns)
    fresh = [t for t in turns if t["uuid"] and t["uuid"] not in seen]
    if limit:
        fresh = fresh[-limit:]
    first_said = next((t["text"] for t in turns if t.get("role", "user") == "user"), turns[0]["text"])
    conv = _note_conversation(store, session, agent, title, first_said, cwd or turns[-1].get("cwd", ""), mark)
    if not fresh:
        if (conv and conv != mark.get("conv")) or not mark.get("full") or repaired:
            _save_mark(store, session, seen, conv, full=True)
        return []

    written: list[Entry] = []
    for turn in fresh:
        role = turn.get("role", "user")
        written.append(
            store.append(
                Entry(
                    workspace=store.workspace,
                    kind="transcript",
                    title=_headline(turn["text"]),
                    body=_bounded(turn["text"], where),
                    role=role,
                    created_at=turn["at"] or _now(),
                    provenance=Provenance(
                        agent=agent or os.environ.get("LIAISON_AGENT") or "unknown client",
                        model=turn.get("model") or None,
                        session=turn.get("session") or session or None,
                    ),
                )
            )
        )
        seen.add(turn["uuid"])

    _save_mark(store, session, seen, conv, full=True)
    return written


def _headline(text: str) -> str:
    """A one-line title from a turn, so search results stay readable.

    Injected instructions are never a headline. If a turn slips past the
    scaffold filter, fall back to the first ordinary line rather than making
    another chat called "AGENTS.md".
    """
    first = " ".join(text.split())
    if first.startswith(_NOT_THE_USER):
        for line in text.splitlines():
            line = " ".join(line.split())
            if line and not line.startswith(_NOT_THE_USER) and not line.startswith("#"):
                first = line
                break
    return (first[:88].rstrip() + "…") if len(first) > 88 else first
