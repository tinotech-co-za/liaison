"""Import from chat apps that write nothing to disk.

ChatGPT and claude.ai keep the conversation on the vendor's servers, so there is
no transcript for `capture` to read and no hook to fire. Both let you export
your data, though, and that export is the only machine-readable copy a user
holds. This reads it.

It is a floor, not the finished answer: an export is a point-in-time snapshot
the user has to request, so it recovers history rather than keeping up with it.
That limit is the reason this lives in its own module instead of being dressed
up as automatic capture.

The rules from capture.py apply unchanged. Turns are kept locally, and an
import is idempotent: re-running it on a newer export adds only what is new.

One thing differs. A coding client records the directory a turn was said in, so
capture can file it under the right project. A chat has no directory. Guessing
a project from the caller's working directory would file a conversation about
one thing under another, so the destination is always chosen explicitly.
"""

from __future__ import annotations

import json
import re
import zipfile
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

from .capture import _write_group
from .store import Store

DEFAULT_WORKSPACE = "chat-imports"

# ChatGPT shards large exports into conversations-000.json, conversations-001.json...
_CONVERSATION_FILE = re.compile(r"(^|/)conversations(-\d+)?\.json$")


def _iso(epoch) -> str:
    try:
        return datetime.fromtimestamp(float(epoch), tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _load(path: Path) -> list:
    """Every conversation in an export: a zip, a folder, or a single JSON file."""
    path = Path(path)
    blobs: list[bytes] = []
    if path.is_dir():
        blobs = [f.read_bytes() for f in sorted(path.rglob("*.json")) if _CONVERSATION_FILE.search(f.as_posix())]
    elif zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            blobs = [z.read(n) for n in sorted(z.namelist()) if _CONVERSATION_FILE.search(n)]
    else:
        blobs = [path.read_bytes()]

    conversations: list = []
    for blob in blobs:
        try:
            data = json.loads(blob)
        except ValueError:
            continue
        if isinstance(data, list):
            conversations.extend(data)
    return conversations


def _chatgpt_turns(conv: dict) -> list[dict]:
    """Both sides of the branch the conversation actually ended on.

    ChatGPT stores a tree: edit a message or regenerate a reply and the old
    version stays as a sibling. Walking every node would import the abandoned
    drafts as though they were said. Following parent links back from
    `current_node` yields only the path the user lived through.
    """
    mapping = conv.get("mapping") or {}
    node, chain, guard = conv.get("current_node"), [], 0
    while node and node in mapping and guard < 100_000:
        chain.append(mapping[node])
        node = mapping[node].get("parent")
        guard += 1
    chain.reverse()

    cid = conv.get("conversation_id") or conv.get("id") or ""
    turns = []
    for item in chain:
        msg = item.get("message") or {}
        role = (msg.get("author") or {}).get("role")
        if role not in ("user", "assistant"):
            continue  # system and tool messages are not either speaker
        meta = msg.get("metadata") or {}
        if meta.get("is_visually_hidden_from_conversation"):
            continue
        content = msg.get("content") or {}
        # Custom instructions and memory also arrive as role=user, and an assistant
        # message can carry code-interpreter or browsing payloads under another
        # content type. Neither is something said in this conversation.
        if content.get("content_type") not in ("text", "multimodal_text"):
            continue
        parts = content.get("parts") or []
        text = "\n".join(p for p in parts if isinstance(p, str)).strip()
        if not text:
            continue
        turns.append(
            {
                "uuid": msg.get("id") or item.get("id") or "",
                "at": _iso(msg.get("create_time")),
                "text": text,
                "session": cid,
                "cwd": "",
                "client": "chatgpt",
                "role": role,
                "model": (meta.get("model_slug") or "") if role == "assistant" else "",
            }
        )
    return turns


def _claude_turns(conv: dict) -> list[dict]:
    cid = conv.get("uuid") or ""
    turns = []
    for msg in conv.get("chat_messages") or []:
        sender = msg.get("sender")
        if sender not in ("human", "assistant"):
            continue
        text = msg.get("text") or ""
        if not text.strip():
            blocks = msg.get("content") or []
            text = "\n".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
        text = text.strip()
        if not text:
            continue
        turns.append(
            {
                "uuid": msg.get("uuid") or "",
                "at": msg.get("created_at") or "",
                "text": text,
                "session": cid,
                "cwd": "",
                "client": "claude-ai",
                "role": "user" if sender == "human" else "assistant",
                "model": "",
            }
        )
    return turns


def _kind(conv: dict) -> str | None:
    if "mapping" in conv:
        return "chatgpt"
    if "chat_messages" in conv:
        return "claude-ai"
    return None


def conversations(path: str | Path) -> Iterator[dict]:
    """Normalised view of an export: one dict per conversation, no writes."""
    for conv in _load(Path(path)):
        if not isinstance(conv, dict):
            continue
        kind = _kind(conv)
        if kind == "chatgpt":
            turns, title = _chatgpt_turns(conv), conv.get("title") or ""
        elif kind == "claude-ai":
            turns, title = _claude_turns(conv), conv.get("name") or ""
        else:
            continue
        yield {"client": kind, "title": title.strip() or "(untitled)", "turns": turns}


def import_export(
    path: str | Path,
    workspace: str = DEFAULT_WORKSPACE,
    match: str = "",
    dry_run: bool = False,
    store: Store | None = None,
) -> dict:
    """Read an export and file both sides of each conversation into one chosen workspace.

    `match` keeps only conversations whose title contains the text. Importing a
    whole export's history into a project is rarely what anyone wants, and it
    is the one place this tool could quietly sweep in far more than intended.
    """
    needle = match.lower().strip()
    target = store or (None if dry_run else Store(workspace))
    report = {
        "workspace": workspace if store is None else store.workspace,
        "conversations": [],
        "turns_written": 0,
        "skipped_by_match": 0,
        "dry_run": dry_run,
    }

    for conv in conversations(path):
        if needle and needle not in conv["title"].lower():
            report["skipped_by_match"] += 1
            continue
        if not conv["turns"]:
            continue
        written = 0
        if not dry_run:
            written = len(
                _write_group(
                    target,
                    conv["turns"],
                    conv["client"],
                    0,
                    where="the chat export",
                    honour_exclusions=False,
                    title="" if conv["title"] == "(untitled)" else conv["title"],
                )
            )
        report["conversations"].append(
            {
                "client": conv["client"],
                "title": conv["title"],
                "turns": len(conv["turns"]),
                "new": written,
            }
        )
        report["turns_written"] += written
    return report
