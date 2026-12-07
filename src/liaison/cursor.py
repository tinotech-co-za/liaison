"""Cursor: reading a conversation out of a database instead of a transcript.

Coding clients like Claude Code and Codex write each conversation to a file, so
capture can stream it. Cursor does not. Its conversations live in a SQLite
database that the editor is writing to while it runs, in an internal format the
vendor documents nowhere and can change in any release. That is why this is a
separate adapter with its own caution rather than another branch in capture.py.

Four things that are easy to get wrong, each found by looking at a real install:

  NEVER WRITE. The database is the user's chat history and the editor is using
  it. It is opened read-only, and the test suite checks the file is byte-for-byte
  unchanged afterwards.

  OPEN IT THE RIGHT WAY. The database is in WAL mode. A plain read-only open
  fails with "unable to open database file" when the editor is closed (there is
  no -shm file and a read-only connection cannot create one), so a naive adapter
  silently captures nothing. With the editor closed nothing is writing and the
  file is consistent, so it is opened immutable. With the editor open the -shm
  file exists and an ordinary read-only open sees the live write-ahead log.

  FILTER INSIDE SQLITE. Bubbles carry tool results and diffs, many megabytes in
  all. json_extract pulls out only the type, text and time, so none of that
  reaches Python. A corrupt value would abort the whole query, hence json_valid.

  FIND THE PROJECT. A conversation says nothing about which folder it was in. The
  editor records that in two places, and neither alone covers every conversation:
  the headers table, and a per-workspace list. Both are read. A conversation that
  maps to neither goes to a workspace called `cursor`, never to whichever project
  the scan happened to run from -- the mistake that once filed 150 turns under
  the wrong project.

Captured turns follow the rules in capture.py: kept locally, and idempotent.
"""

from __future__ import annotations

import glob
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse

from .capture import _write_group, store_for_capture
from .store import Store, workspace_id

UNASSIGNED = "cursor"
USER_BUBBLE = 1  # bubble type: 1 is the person, 2 is the assistant
ASSISTANT_BUBBLE = 2


def user_dir() -> Path | None:
    """Where Cursor keeps its per-user data, or None if it is not installed."""
    override = os.environ.get("CURSOR_USER_DIR")
    if override:
        base = Path(override)
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "Cursor" / "User"
    elif sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA", Path.home())) / "Cursor" / "User"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "Cursor" / "User"
    return base if base.is_dir() else None


def state_db() -> Path | None:
    base = user_dir()
    db = base / "globalStorage" / "state.vscdb" if base else None
    return db if db and db.is_file() else None


def modified(db: Path) -> float:
    """Newest write to the database or its write-ahead log.

    While the editor is open most writes land in the -wal file and the main file's
    timestamp barely moves, so watching only the main file would miss them.
    """
    times = [db.stat().st_mtime]
    for suffix in ("-wal",):
        try:
            times.append(Path(str(db) + suffix).stat().st_mtime)
        except OSError:
            pass
    return max(times)


def _connect(path: Path) -> sqlite3.Connection | None:
    live = os.path.exists(str(path) + "-shm")
    # Spaces and other characters in the path ("Application Support") must be
    # percent-encoded inside a URI, or SQLite reads the wrong filename.
    quoted = str(path).replace("%", "%25").replace("?", "%3f").replace("#", "%23")
    mode = "mode=ro" if live else "immutable=1"
    try:
        db = sqlite3.connect(f"file:{quoted}?{mode}", uri=True, timeout=2.0)
        db.execute("select 1 from cursorDiskKV limit 1")
        return db
    except sqlite3.Error:
        # Locked mid-write, or a layout we do not recognise. Not fatal and not
        # worth interrupting anyone: the next scan tries again.
        return None


def _json(value):
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def _folder(uri) -> str:
    if not isinstance(uri, str) or not uri:
        return ""
    parsed = urlparse(uri)
    if parsed.scheme != "file":
        return ""  # a remote workspace has no local folder to resolve
    path = unquote(parsed.path)
    # A Windows file URI is file:///c%3A/Users/me/proj; the slash before the
    # drive letter is URI syntax, not part of the path.
    if len(path) > 2 and path[0] == "/" and path[1].isalpha() and path[2] == ":":
        path = path[1:]
    return path


def _iso(ms) -> str:
    try:
        return datetime.fromtimestamp(float(ms) / 1000, tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _folders_by_conversation(db: sqlite3.Connection, base: Path) -> dict[str, str]:
    """conversation id -> project folder, from both places Cursor records it."""
    storage = base / "workspaceStorage"
    folder_of: dict[str, str] = {}
    for wf in glob.glob(str(storage / "*" / "workspace.json")):
        data = _json(Path(wf).read_text(encoding="utf-8", errors="replace")) or {}
        folder = _folder(data.get("folder") or data.get("workspace"))
        if folder:
            folder_of[os.path.basename(os.path.dirname(wf))] = folder

    mapping: dict[str, str] = {}
    try:
        for cid, wid in db.execute("select composerId, workspaceId from composerHeaders"):
            if wid in folder_of:
                mapping[cid] = folder_of[wid]
    except sqlite3.Error:
        pass

    for wid, folder in folder_of.items():
        wdb = storage / wid / "state.vscdb"
        if not wdb.is_file():
            continue
        conn = _connect_item_table(wdb)
        if conn is None:
            continue
        try:
            row = conn.execute("select value from ItemTable where key='composer.composerData'").fetchone()
        except sqlite3.Error:
            row = None
        finally:
            conn.close()
        for c in ((_json(row[0]) if row else None) or {}).get("allComposers") or []:
            if isinstance(c, dict) and c.get("composerId"):
                mapping.setdefault(c["composerId"], folder)
    return mapping


def _connect_item_table(path: Path) -> sqlite3.Connection | None:
    live = os.path.exists(str(path) + "-shm")
    quoted = str(path).replace("%", "%25").replace("?", "%3f").replace("#", "%23")
    try:
        return sqlite3.connect(f"file:{quoted}?{'mode=ro' if live else 'immutable=1'}", uri=True, timeout=1.0)
    except sqlite3.Error:
        return None


def read_turns(db_path: str | Path) -> list[dict]:
    """Both sides of every Cursor conversation, each with its project.

    An assistant bubble that carries no text (a tool call, a file edit) is
    dropped like any empty row; what is kept is the reply the person read.
    """
    path = Path(db_path)
    base = path.parent.parent  # .../User
    db = _connect(path)
    if db is None:
        return []
    try:
        rows = db.execute(
            """select substr(key, 10, 36), substr(key, 47),
                      case when json_valid(value) then json_extract(value,'$.text') end,
                      case when json_valid(value) then json_extract(value,'$.createdAt') end,
                      case when json_valid(value) then json_extract(value,'$.type') end
               from cursorDiskKV
               where key like 'bubbleId:%'
                 and (case when json_valid(value) then json_extract(value,'$.type') end) in (?, ?)""",
            (USER_BUBBLE, ASSISTANT_BUBBLE),
        ).fetchall()
        if not rows:
            return []

        meta: dict[str, dict] = {}
        for cid in {r[0] for r in rows}:
            got = db.execute(
                """select case when json_valid(value) then json_extract(value,'$.createdAt') end,
                          case when json_valid(value) then json_extract(value,'$.fullConversationHeadersOnly') end
                   from cursorDiskKV where key = ?""",
                (f"composerData:{cid}",),
            ).fetchone()
            order = {}
            for i, h in enumerate(_json(got[1]) or [] if got else []):
                if isinstance(h, dict) and h.get("bubbleId"):
                    order[h["bubbleId"]] = i
            meta[cid] = {"created": _iso(got[0]) if got else "", "order": order}

        skip = set()
        try:
            skip |= {r[0] for r in db.execute("select composerId from composerHeaders where isSubagent=1")}
        except sqlite3.Error:
            pass
        for (v,) in db.execute(
            """select case when json_valid(value) then json_extract(value,'$.subagentComposerIds') end
                   from cursorDiskKV where key like 'composerData:%'"""
        ):
            skip |= set(x for x in (_json(v) or []) if isinstance(x, str))

        folders = _folders_by_conversation(db, base)
    except sqlite3.Error:
        return []
    finally:
        db.close()

    turns = []
    for cid, bid, text, created, btype in rows:
        if cid in skip or not isinstance(text, str) or not text.strip():
            continue
        m = meta.get(cid, {})
        turns.append(
            {
                "uuid": f"{cid}:{bid}",
                "at": created if isinstance(created, str) and created else m.get("created", ""),
                "text": text.strip(),
                "session": cid,
                "cwd": folders.get(cid, ""),
                "client": "cursor",
                "role": "user" if btype == USER_BUBBLE else "assistant",
                "model": "",
                "_order": m.get("order", {}).get(bid, 10**9),
            }
        )
    turns.sort(key=lambda t: (t["session"], t["_order"]))
    for t in turns:
        del t["_order"]
    return turns


def capture(db_path: str | Path, store: Store | None = None) -> list:
    """Save every Cursor message not already saved. Safe to call constantly."""
    by_conversation: dict[str, list[dict]] = {}
    for turn in read_turns(db_path):
        by_conversation.setdefault(turn["session"], []).append(turn)

    written = []
    for group in by_conversation.values():
        cwd = group[0]["cwd"]
        target = store or store_for_capture(workspace_id(cwd) if cwd else UNASSIGNED)
        if target is None:
            continue
        written.extend(_write_group(target, group, "cursor", 0, where="Cursor's local database"))
    return written
