"""Your chats, from every client, as one list you can pick from.

What a person actually reaches for is not "the project's brief" but "that
conversation I was having yesterday in the other client". So this reads the
store and answers "what have I been talking about, with whom, where, and
when?" -- then hands the one you choose to whichever client you are in now.

There is no new storage. A conversation is derived: its transcript entries (which
capture writes, for every client it can read) grouped by session, plus the one
`conversation` entry capture writes per chat to record its title and the
folder it ran in. Everything stays on this machine, like the rest of the store.

Titles come from the client when it keeps one (Claude Code, Codex, chat-app
exports); otherwise the first thing the person said stands in.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .schema import Entry
from .store import Store, default_root

_CLIENT_NAMES = {
    "claude-code": "Claude Code",
    "codex": "Codex",
    "cursor": "Cursor",
    "chatgpt": "ChatGPT",
    "claude": "Claude",
    "claude.ai": "Claude",
    "gemini-cli": "Gemini",
    "grok": "Grok Build",
    "opencode": "OpenCode",
    "claude-ai": "Claude",
}


@dataclass
class Conversation:
    id: str
    session: str
    client: str
    title: str
    workspace: str
    first_at: str
    last_at: str
    turns: int

    @property
    def client_name(self) -> str:
        return _CLIENT_NAMES.get(self.client, self.client or "unknown client")


def _role(e) -> str:
    """Who said a transcript entry. Entries from before replies were captured have
    no role, and every one of those was the person."""
    return e.role or "user"


def conversation_id(client: str, session: str) -> str:
    """Short and stable, whatever the client's own ids look like."""
    return hashlib.sha1(f"{client}:{session}".encode()).hexdigest()[:8]


def _workspaces(base: Path) -> list[str]:
    if not base.is_dir():
        return []
    return sorted(d.name for d in base.iterdir() if d.is_dir() and (d / "entries.jsonl").exists())


def find_entry(
    entry_id: str,
    *,
    where: Callable[[Entry], bool] | None = None,
    root: Path | None = None,
):
    """An entry by id from any project on this machine, with the store it came from.

    A resumed conversation points at its entries by id, but the client resuming it
    is usually in a different project, so the id has to resolve there too.
    """
    base = Path(root or default_root())
    for ws in _workspaces(base):
        store = Store(ws, root=base)
        for e in store.all():
            if e.id == entry_id and (where is None or where(e)):
                return e, store
    return None, None


def gather(root: Path | None = None, *, workspace: str | None = None) -> list[Conversation]:
    """List conversations by last activity, optionally within one workspace."""
    base = Path(root or default_root())
    found: dict[str, Conversation] = {}
    for ws in [workspace] if workspace is not None else _workspaces(base):
        store = Store(ws, root=base)
        everything = store.all()
        dead = store.superseded_ids(everything)
        titles: dict[tuple[str, str], str] = {}
        for e in everything:
            if e.kind == "conversation" and e.id not in dead and e.provenance.session:
                titles[(e.provenance.agent or "", e.provenance.session)] = e.title
        groups: dict[tuple[str, str], list] = {}
        for e in everything:
            # A turn that was later completed is superseded by its full text; count it once.
            if e.kind == "transcript" and e.provenance.session and e.id not in dead:
                groups.setdefault((e.provenance.agent or "", e.provenance.session), []).append(e)
        for (client, session), turns in groups.items():
            turns.sort(key=lambda t: t.created_at)
            title = titles.get((client, session), "")
            said = next((t for t in turns if _role(t) == "user"), turns[0])
            cid = conversation_id(client, session)
            conv = Conversation(
                id=cid,
                session=session,
                client=client,
                workspace=ws,
                title=title or said.title or "(untitled)",
                first_at=turns[0].created_at,
                last_at=turns[-1].created_at,
                turns=len(turns),
            )
            old = found.get(cid)
            if old is None or conv.last_at > old.last_at:
                found[cid] = conv
    return sorted(found.values(), key=lambda c: c.last_at, reverse=True)


def find(convs: list[Conversation], ref: str) -> list[Conversation]:
    """What `ref` could mean: an id (any unambiguous prefix), else words from the title.
    The first tier that matches wins, so an exact id is never diluted by title hits."""
    ref = (ref or "").strip().lstrip("#").lower()
    if not ref:
        return []
    by_id = [c for c in convs if c.id.startswith(ref)] if len(ref) >= 3 else []
    if by_id:
        return by_id
    words = ref.split()
    return [c for c in convs if all(w in c.title.lower() for w in words)]


def _ago(iso: str) -> str:
    try:
        then = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        if then.tzinfo is None:
            then = then.replace(tzinfo=timezone.utc)
        secs = (datetime.now(timezone.utc) - then).total_seconds()
    except ValueError:
        return "some time ago"
    if secs < 90:
        return "just now"
    if secs < 5400:
        return f"{int(secs // 60)} min ago"
    if secs < 129600:
        return f"{int(secs // 3600)} h ago"
    return f"{int(secs // 86400)} d ago"


def describe(convs: list[Conversation], limit: int = 8) -> str:
    lines = []
    for c in convs[:limit]:
        lines.append(
            f"- **{c.title[:90]}**  `{c.id}`  _{c.client_name}, {_ago(c.last_at)}, "
            f"{c.turns} turn{'s' if c.turns != 1 else ''}, project `{c.workspace}`_"
        )
    if len(convs) > limit:
        lines.append(f"- _...and {len(convs) - limit} more; ask for one by words from its title._")
    return "\n".join(lines)


def section(convs: list[Conversation], limit: int = 8) -> str:
    """The block a fresh session sees, so it can offer the person a choice."""
    if not convs:
        return ""
    return (
        "\n\n## Your recent conversations (every client)\n\n"
        "Offer these if the user wants to pick up an earlier chat. To continue one, call "
        "`liaison_resume` with `conversation` set to its id or a few words of its title.\n\n" + describe(convs, limit)
    )


_SPEAKER = {"user": "You", "assistant": "Assistant"}


def _clip(body: str, entry_id: str, limit: int) -> str:
    """Keep the start and the end of a long turn, since a reply's conclusion and a
    request's closing question are both at the end, and say where the middle is."""
    body = " ".join(body.split())
    if len(body) <= limit:
        return body
    head, tail = int(limit * 0.65), int(limit * 0.3)
    return (
        f"{body[:head].rstrip()} ...[{len(body) - head - tail} chars omitted; "
        f"all of it: liaison_search `{entry_id}`]... {body[-tail:].lstrip()}"
    )


def excerpt(
    conv: Conversation, root: Path | None = None, max_turns: int = 24, max_chars: int = 9000, per_turn: int = 1400
) -> str:
    """The conversation so far, both sides, newest last, within a size budget.

    Everything is stored whole; this is where the budget is applied. The opening
    message is always kept (it says what the chat was for), then as many of the
    most recent turns as fit, so a long chat shows its start and its current
    place. Whatever is shortened or left out is named by id, and `liaison_search`
    with that id returns the full text.
    """
    store = Store(conv.workspace, root=Path(root or default_root()))
    everything = store.all()
    dead = store.superseded_ids(everything)
    turns = [
        e
        for e in everything
        if e.kind == "transcript"
        and e.id not in dead
        and e.provenance.session == conv.session
        and (e.provenance.agent or "") == conv.client
    ]
    turns.sort(key=lambda t: t.created_at)

    def line(t, tag: str = "") -> str:
        return f"- **{_SPEAKER[_role(t)]}**{tag} _{t.created_at[:16]}_: {_clip(t.body, t.id, per_turn)}"

    picked, used = [], 0
    for t in reversed(turns[-max_turns:]):
        text = line(t)
        if used + len(text) > max_chars and picked:
            break
        picked.append(t)
        used += len(text)
    picked.reverse()
    lines = [line(t) for t in picked]
    opening = next((t for t in turns if _role(t) == "user"), None)
    if opening is not None and opening not in picked:
        lines.insert(0, line(opening, " (opening message)"))
    omitted = len(turns) - len(picked) - (1 if opening is not None and opening not in picked else 0)
    head = f"_{len(turns)} messages in all, both sides"
    if omitted > 0:
        head += f"; {omitted} earlier ones are not shown, search this project for their words to read them"
    return head + "._" + "\n\n" + "\n".join(lines)
