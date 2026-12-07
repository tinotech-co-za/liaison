"""Context entry schema.

One design rule governs this file: an entry is written by a model, for a model.
It is not a chat transcript and not a diary. It is the smallest unit of context
that a *different* model, with no memory of this session, can act on.

The `supersedes` field is what makes the store honest. Nothing is ever deleted
or rewritten -- a later entry points at what it replaces, and retrieval demotes
the replaced one. Superseded context is never treated as current.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# What kind of thing is being recorded. Kept deliberately small -- every extra
# kind is a decision the writing model has to make correctly, and a wrong kind
# is worse than a coarse one.
# `transcript` is the one kind a model never has to choose: it is written by the
# client harness, not by a model deciding to record. So it costs the model no
# judgement, which is why adding it does not violate the rule that keeps the
# other kinds few.
Kind = Literal[
    "decision",  # a choice that was made, and why. The most valuable kind.
    "fact",  # something discovered about the system/domain that cost effort to learn
    "state",  # where the work stands right now (see `status`)
    "question",  # open, unresolved, needs a human or another session
    "artifact",  # a file, URL, or output that was produced
    "boundary",  # a session started or ended (and why) -- written by handoff/resume
    "transcript",  # a turn captured automatically from the conversation itself (see `role`)
    "conversation",  # one chat in a client: its title and where it ran (see conversations.py)
    "heartbeat",  # a scheduled check that found nothing new. Counted, never briefed
]

Status = Literal["current", "open", "resolved", "superseded"]

# Who said a captured turn. Only `transcript` entries carry it; a note, decision
# or fact is written by a model *about* the work and has no speaker. An entry
# with no role is a legacy one: before assistant replies were captured, every
# transcript entry was the person.
Role = Literal["user", "assistant"]


_MIRROR_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")


def stale_after_days() -> int:
    """How old an entry may get before it is flagged as unconfirmed.

    A stale fact merely misleads. A stale procedure gets run. Nothing else
    warns the author that a recorded position has aged, so an entry that has
    not been confirmed for this long is flagged wherever it is shown.
    """
    import os

    try:
        return max(1, int(os.environ.get("LIAISON_STALE_DAYS", "")))
    except ValueError:
        return 90


class Provenance(BaseModel):
    """Who and what produced this entry.

    `agent` and `model` are the point of the whole exercise: when you read a
    brief written by a session that ran out of credits, you want to know whether
    the claim came from the model that actually ran the tests or the one that
    guessed.

    Keys this version does not know about are kept, so a store written by a
    newer version or a plugin round trips without loss.
    """

    model_config = ConfigDict(extra="allow")

    author: str = "unknown"  # the human
    agent: str | None = None  # client: claude-code, codex, cursor, gemini-cli
    model: str | None = None  # model identifier if the client knows it
    session: str | None = None  # opaque session id, groups entries


class Entry(BaseModel):
    # Fields this version does not declare are kept and written back unchanged
    # (see `Store.all` and `migrate.apply`), never silently dropped.
    model_config = ConfigDict(extra="allow")

    id: str = ""
    workspace: str
    kind: Kind
    title: str
    body: str = ""
    tags: list[str] = Field(default_factory=list)
    status: Status | None = None
    supersedes: str | None = None
    # A second (third, ...) entry retired by the same write. State forks happen
    # when two sessions append at once: each read the same "current" state and
    # each replaced only that one, leaving two live branches. A single field
    # cannot retire both, so this one carries the rest.
    also_supersedes: list[str] = Field(default_factory=list)
    # Per-entry review interval in days. A deploy procedure may want 30; a
    # decision about why you chose a database may never need revisiting.
    review_days: int | None = None
    role: Role | None = None
    provenance: Provenance = Field(default_factory=Provenance)
    created_at: str = ""

    @field_validator("title", "body", mode="before")
    @classmethod
    def _no_lone_surrogates(cls, value):
        """A lone surrogate (half of an emoji, cut by a careless truncation) cannot be written as
        UTF-8 or JSON, so it would stop the entry being stored. Replace it with U+FFFD."""
        if isinstance(value, str) and any("\ud800" <= ch <= "\udfff" for ch in value):
            return "".join("\ufffd" if "\ud800" <= ch <= "\udfff" else ch for ch in value)
        return value

    def model_post_init(self, __context) -> None:
        if not self.created_at:
            self.created_at = datetime.now(timezone.utc).isoformat()
        if not self.id:
            # The clock alone is not enough: Windows ticks about every 16 ms, so two entries
            # written back to back would share a timestamp and so an id.
            seed = f"{self.workspace}|{self.kind}|{self.title}|{self.created_at}|{time.time_ns()}|{uuid.uuid4().hex}"
            self.id = hashlib.sha256(seed.encode()).hexdigest()[:12]

    # --- rendering -------------------------------------------------------

    def age_days(self) -> float:
        """Days since this entry was written. Superseding writes a new entry,
        so for anything current this is also its last-changed date."""
        try:
            then = datetime.fromisoformat(self.created_at)
        except ValueError:
            return 0.0
        if then.tzinfo is None:
            then = then.replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - then).total_seconds() / 86400)

    def review_after(self) -> int:
        """Days before this entry wants confirming. Its own setting if it has
        one, otherwise the project default."""
        if self.review_days and self.review_days > 0:
            return self.review_days
        return stale_after_days()

    def is_stale(self) -> bool:
        return self.age_days() > self.review_after()

    def age_note(self) -> str:
        days = int(self.age_days())
        if not self.is_stale():
            return ""
        months = days / 30.44
        span = f"{days}d" if days < 60 else f"{months:.0f} months"
        return f"  **[unchanged for {span} - confirm before relying on it]**"

    def shown_body(self) -> str:
        """The body as it appears in briefs, search results and the Markdown copies.

        A `conversation` entry stores a small JSON record (the folder the chat ran in). It is shown
        as a plain sentence naming that folder; older entries may carry other fields, which are
        never shown.
        """
        if self.kind != "conversation":
            return self.body
        try:
            data = json.loads(self.body or "{}")
        except ValueError:
            return self.body
        if not isinstance(data, dict):
            return self.body
        cwd = data.get("cwd")
        name = re.split(r"[\\/]", cwd.rstrip("\\/"))[-1] if isinstance(cwd, str) else ""
        return f"Conversation in the folder {name}." if name else ""

    def searchable_text(self) -> str:
        return " ".join([self.title, self.body, " ".join(self.tags), self.kind])

    def to_markdown(self) -> str:
        """Frontmatter + body. This is the human-readable face of the store."""
        lines = [
            "---",
            f"id: {self.id}",
            f"kind: {self.kind}",
            f"title: {self.title}",
            f"tags: [{', '.join(self.tags)}]",
        ]
        lines.extend(self._unknown_scalar_lines())
        if self.status:
            lines.append(f"status: {self.status}")
        if self.supersedes:
            lines.append(f"supersedes: {self.supersedes}")
        if self.also_supersedes:
            lines.append(f"also_supersedes: [{', '.join(self.also_supersedes)}]")
        if self.review_days:
            lines.append(f"review_days: {self.review_days}")
        if self.role:
            lines.append(f"role: {self.role}")
        p = self.provenance
        lines.append(f"provenance: {{author: {p.author}, agent: {p.agent}, model: {p.model}, session: {p.session}}}")
        lines.append(f"created_at: {self.created_at}")
        lines.append("---")
        lines.append("")
        lines.append(self.shown_body())
        return "\n".join(lines)

    def _unknown_scalar_lines(self) -> list[str]:
        """`key: value` lines for fields this version does not declare.

        Only plain scalars with a tame key are shown, sorted by key, so the
        mirror stays greppable without ever breaking the frontmatter. Nested
        values stay in the log and are left out of the mirror.
        """
        out = []
        for key, value in sorted((self.model_extra or {}).items()):
            if not _MIRROR_KEY.match(key):
                continue
            if isinstance(value, bool):
                text = "true" if value else "false"
            elif isinstance(value, (str, int, float)):
                text = " ".join(str(value).split())
            else:
                continue
            out.append(f"{key}: {text}")
        return out

    def to_brief_line(self, max_chars: int | None = None) -> str:
        """Compact one-or-two-line form used inside a handoff brief.

        With `max_chars` the body is cut at a word boundary so the whole line
        fits, and the cut says where the rest lives: `liaison_search` with this
        entry's id returns it in full. The title and provenance are never cut.
        """
        who = self.provenance.agent or "?"
        head = f"- **{self.title}**  _({who}, {self.created_at[:16]})_{self.age_note()}"
        shown = self.shown_body()
        if not shown.strip():
            return head
        body = " ".join(shown.split())
        if max_chars is not None and len(head) + 3 + len(body) > max_chars:
            pointer = f" ...[cut; full entry: liaison_search `{self.id}`]"
            room = max(0, max_chars - len(head) - 3 - len(pointer))
            cut = body[:room].rsplit(" ", 1)[0] if room else ""
            body = cut.rstrip(" ,;:-") + pointer
        return f"{head}\n  {body}"
