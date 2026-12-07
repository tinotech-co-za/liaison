"""OpenCode: reading a conversation out of its database.

OpenCode (v2) keeps every session in one SQLite file, `opencode.db`, under its
data directory. That file also holds the user's provider credentials and sign-in
tokens, so this reader is deliberately narrow:

  IT READS TWO TABLES ONLY. `session_v2` (id, folder, title) and
  `session_message` (the messages). No other table is selected from, ever; the
  tests assert it. Nothing else in that file is Liaison's business.

  NEVER WRITE. Opened read-only, or immutable when OpenCode is closed (a WAL
  database with no -shm file cannot be opened plain read-only), exactly as the
  Cursor adapter does it. The tests check the file is byte-for-byte unchanged.

  BOTH SIDES, VISIBLE TEXT ONLY. A message row is `user` (data.text) or
  `assistant` (data.content: reasoning, text and tool parts). The text parts are
  the reply the person read; reasoning and tool parts are never stored. System,
  synthetic (loaded instructions) and idle rows are the harness talking, not the
  conversation.

  SUBAGENTS ARE NOT THE PERSON. A session with a parent was started by another
  session's task tool.

Format verified against OpenCode 2.0.15 on 22 Oct 2026. It is not documented
anywhere by the vendor and can change in any release: an unrecognised layout
captures nothing and says nothing, and the next scan tries again.

Captured turns follow capture.py: kept locally, idempotent.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .capture import _NOT_THE_USER, _SCAFFOLD_TAG, _write_group, store_for_capture
from .store import Store, workspace_id

CLIENT = "opencode"


def data_dir() -> Path | None:
    override = os.environ.get("OPENCODE_DATA_DIR")
    if override:
        base = Path(override)
    else:
        xdg = os.environ.get("XDG_DATA_HOME")
        base = (Path(xdg) if xdg else Path.home() / ".local" / "share") / "opencode"
    return base if base.is_dir() else None


def state_db() -> Path | None:
    base = data_dir()
    db = base / "opencode.db" if base else None
    return db if db and db.is_file() else None


def modified(db: Path) -> float:
    """Newest write to the database or its write-ahead log (most writes land in the log)."""
    times = [db.stat().st_mtime]
    try:
        times.append(Path(str(db) + "-wal").stat().st_mtime)
    except OSError:
        pass
    return max(times)


def _connect(path: Path) -> sqlite3.Connection | None:
    live = os.path.exists(str(path) + "-shm")
    quoted = str(path).replace("%", "%25").replace("?", "%3f").replace("#", "%23")
    try:
        db = sqlite3.connect(f"file:{quoted}?{'mode=ro' if live else 'immutable=1'}", uri=True, timeout=2.0)
        db.execute("select 1 from session_message limit 1")
        return db
    except sqlite3.Error:
        return None  # locked mid-write, or a layout we do not recognise; try again next scan


def _json(value):
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def _iso(ms) -> str:
    try:
        return datetime.fromtimestamp(float(ms) / 1000, tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def read_sessions(db_path: str | Path) -> list[dict]:
    """[{id, title, cwd, turns: [...]}] for every top-level session, both speakers."""
    db = _connect(Path(db_path))
    if db is None:
        return []
    try:
        sessions = db.execute("select id, directory, title from session_v2 where parent_id is null").fetchall()
        rows = db.execute(
            "select session_id, id, type, seq, time_created, data from session_message "
            "where type in ('user', 'assistant') order by session_id, seq"
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        db.close()

    by_session: dict[str, list[dict]] = {}
    for sid, mid, mtype, _seq, created, raw in rows:
        data = _json(raw)
        if not isinstance(data, dict) or mtype not in ("user", "assistant"):
            continue
        if mtype == "user":
            text = data.get("text")
            model = ""
            if not isinstance(text, str):
                continue
            text = text.strip()
            if not text or text.startswith(_NOT_THE_USER) or _SCAFFOLD_TAG.match(text):
                continue
        else:
            parts = [
                p.get("text", "")
                for p in (data.get("content") or [])
                if isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str)
            ]
            text = "\n".join(p for p in parts if p).strip()
            m = data.get("model")
            model = m.get("id", "") if isinstance(m, dict) else ""
            if not text:
                continue  # a tool call or reasoning only: nothing the person read
        by_session.setdefault(sid, []).append(
            {
                "uuid": f"{sid}:{mid}",
                "at": _iso(created),
                "text": text,
                "session": sid,
                "client": CLIENT,
                "role": mtype,
                "model": model,
            }
        )

    out = []
    for sid, directory, title in sessions:
        turns = by_session.get(sid)
        if not turns:
            continue
        for t in turns:
            t["cwd"] = directory or ""
        out.append({"id": sid, "title": (title or "").strip(), "cwd": directory or "", "turns": turns})
    return out


def capture(db_path: str | Path, store: Store | None = None) -> list:
    """Save every OpenCode message not already saved. Safe to call constantly."""
    written = []
    for s in read_sessions(db_path):
        target = store or store_for_capture(workspace_id(s["cwd"]) if s["cwd"] else "opencode")
        if target is None:
            continue
        written.extend(
            _write_group(
                target, s["turns"], CLIENT, 0, where="OpenCode's local database", title=s["title"], cwd=s["cwd"]
            )
        )
    return written
