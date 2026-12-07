"""Writing one note, wherever the write comes from.

The MCP tool and the command line must agree about idempotency and about which
previous state a new state retires. Keeping that in one place is not tidiness:
two write paths that drift are how a duplicate survives in one client and a
stale state survives in the other.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterable
from datetime import datetime, timezone

from . import plugins
from .schema import Entry, Provenance
from .store import Store

VALID_KINDS = {"decision", "fact", "state", "question", "artifact", "heartbeat"}
MODEL_KINDS = VALID_KINDS - {"heartbeat"}


def fingerprint(kind: str, title: str, body: str, tags: Iterable[str]) -> str:
    raw = "\x1f".join([kind, title.strip(), body.strip(), ",".join(sorted(tags))])
    # errors="replace": text that came from undecodable bytes holds lone surrogates, which the entry
    # itself replaces with U+FFFD on the way in. Hashing must not be the step that crashes on them.
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()


def age_seconds(created_at: str) -> float:
    try:
        then = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        if then.tzinfo is None:
            then = then.replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - then).total_seconds())
    except ValueError:
        return float("inf")


def dedupe_seconds() -> int:
    try:
        return max(0, int(os.environ.get("LIAISON_DEDUPE_SECONDS", "600")))
    except ValueError:
        return 600


def subject_tag(subject: str) -> str:
    return "subject:" + re.sub(r"[^a-z0-9]+", "-", subject.strip().lower()).strip("-")


def record(
    store: Store,
    *,
    kind: str,
    title: str,
    body: str = "",
    tags: Iterable[str] = (),
    status: str = "",
    review_days: int = 0,
    provenance: Provenance | None = None,
    subject: str = "",
) -> tuple[Entry, Entry | None]:
    """Write one note. Returns (entry, duplicate_of).

    `duplicate_of` is the entry already holding the same content when a retry
    arrives inside the dedupe window; in that case nothing new is written and
    `entry` is that same existing entry.
    """
    note_tags = [t.strip() for t in tags if t and t.strip()]
    if kind == "state" and not status:
        status = "current"
    if kind == "question" and not status:
        status = "open"
    if kind == "state" and subject.strip():
        tag = subject_tag(subject)
        if tag not in note_tags:
            note_tags.append(tag)
        subject = tag

    window = dedupe_seconds()
    if window:
        wanted = fingerprint(kind, title, body, note_tags)
        for prev in reversed(store.all()):
            if age_seconds(prev.created_at) > window:
                break
            if prev.kind == kind and fingerprint(prev.kind, prev.title, prev.body, prev.tags) == wanted:
                votes = plugins.emit("note_duplicate", candidate=prev, kind=kind, store=store)
                if not any(vote is False for vote in votes):
                    return prev, prev

    entry = Entry(
        workspace=store.workspace,
        kind=kind,
        title=title.strip(),
        body=body.strip(),
        tags=note_tags,
        status=status or None,
        review_days=review_days if review_days > 0 else None,
        provenance=provenance or Provenance(),
    )

    # A new "current" state retires the states it replaces. All of them: two
    # sessions appending at once can each replace the one they read, leaving
    # two live branches. With a subject, only that stream's states are retired.
    if kind == "state" and status == "current":
        doomed = []
        for prev in store.live(kinds=["state"]):
            if prev.status != "current":
                continue
            has_subject = any(t.startswith("subject:") for t in prev.tags)
            if subject:
                if subject in prev.tags:
                    doomed.append(prev)
            elif not has_subject:
                doomed.append(prev)
        if doomed:
            entry.supersedes = doomed[0].id
            entry.also_supersedes = [e.id for e in doomed[1:]]

    store.append(entry)
    return entry, None
