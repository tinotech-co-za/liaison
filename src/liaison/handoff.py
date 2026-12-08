"""Handoff brief assembly.

This is the actual product. Everything else is plumbing that exists so this
function can produce a document the *next* model can act on cold.

Three rules shaped it:

1. It is addressed to a model, not a human. It opens with instructions, states
   what is current, and says explicitly what not to re-litigate. A human-facing
   summary would waste the receiving model's attention on prose.

2. It is ordered by what a resuming session needs first: where the work stands,
   what is unresolved, then why things are the way they are. Decisions come
   after open questions because a model that reads the questions first knows
   which decisions matter.

3. It is bounded. An unbounded brief defeats the purpose -- you switched
   providers because you ran out of budget on the first one; pasting 60k tokens
   of history into the fresh one burns the budget you just bought. The bound is
   in characters, per section, because entry bodies run to several KB: bounding
   the *number* of entries still produced a 59,789-byte brief from 153 entries.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from . import conversations
from .retrieval import search
from .schema import Entry
from .store import Store

# Character budgets. Measured on this project's own store (21 Oct 2026): a
# brief line runs ~1.7-1.9 KB at the median and ~2.9 KB at the max, and the
# sections came to 4.4 / 13.1 / 22.1 / 15.7 / 3.4 KB. These cap a section at the
# size of a few full entries and each entry at a few paragraphs; what does not
# fit is listed by title and id and stays one `liaison_search` away. Together
# they hold the whole brief to roughly 5k tokens (BRIEF_MAX_CHARS, asserted in
# the tests). `state` gets the most room because "where the work stands" is the
# line a resuming session needs first.
_STATE = (2000, 4000)  # (per-entry cap, section budget)
_QUESTIONS = (500, 3000)
_DECISIONS = (600, 6000)
_FACTS = (500, 4000)
_ARTIFACTS = (300, 600)
_EXTRA = (400, 2000)
_TITLES_SHOWN = 5  # entries that miss the budget, named by title
BRIEF_MAX_CHARS = 24_000
# The whole "Last captured conversation" section, heading and notes included. The
# excerpt is tried at these (turn text budget, per turn cap) sizes, largest first,
# until the section fits; the end of the conversation is always kept.
CONVERSATION_MAX_CHARS = 3000
_CONVERSATION_SIZES = ((2000, 700), (1400, 500), (900, 350), (500, 250), (250, 150))

_HEADER = """# Liaison handoff brief - workspace `{workspace}`

You are picking up work in progress. A previous session in a different client
({from_agent}) built this context. Treat it as established: the decisions below
were already made and argued, and re-opening them costs the user the time they
were trying to save by handing off.

If something here is wrong or stale, say so explicitly and record a correction
(`liaison_supersede`) rather than silently working around it.
"""

_FOOTER = """
---

Anything not in this brief is still retrievable: call `liaison_search` with a
query rather than asking the user to re-explain. Record new decisions, facts
and state changes with `liaison_note` as you go, so the next handoff -- in
either direction -- costs nothing.
"""


def _fit(ranked: list[Entry], budget: tuple[int, int]) -> list[str]:
    """Render `ranked` (best first) into the section budget.

    Entries are taken best-first until the budget is spent, then shown in the
    order they were written. Whatever did not fit is named by title and id, so
    the reader knows it exists and what to ask for, rather than never learning
    there was more.
    """
    per_entry, section = budget
    shown: set[str] = set()
    used = 0
    for e in ranked:
        cost = len(e.to_brief_line(per_entry)) + 1
        if used + cost > section:
            continue
        shown.add(e.id)
        used += cost
    lines = [e.to_brief_line(per_entry) for e in sorted(ranked, key=lambda e: e.created_at) if e.id in shown]
    hidden = [e for e in ranked if e.id not in shown]
    if hidden:
        lines.append(f"_{len(hidden)} more not shown; `liaison_search` with the id returns one in full:_")
        lines.extend(f"- `{e.id}` {e.title[:90]}" for e in hidden[:_TITLES_SHOWN])
        if len(hidden) > _TITLES_SHOWN:
            lines.append(f"- ...and {len(hidden) - _TITLES_SHOWN} more")
    return lines


def _last_conversation(store: Store, curated_empty: bool) -> str:
    """The most recent captured conversation of this workspace, bounded, or "".

    Capture records what was said without anyone calling `liaison_note`. A brief
    that carried only curated entries would be empty for a person who relied on
    capture alone, and the CLI brief is the fallback for a chat window that cannot
    call tools. So the end of that conversation goes in, verbatim and clearly
    labelled as such, reusing the same listing and excerpt `liaison_resume` uses.
    """
    mine = conversations.gather(store.root.parent, workspace=store.workspace)
    if not mine:
        return ""
    chosen = mine[0]
    heading = "\n## Last captured conversation\n"
    lead = (
        "_Nothing was recorded with `liaison_note`; the conversation below is the record._\n\n" if curated_empty else ""
    )
    meta = f"**{chosen.title[:90]}**  _{chosen.client_name}, {conversations._ago(chosen.last_at)}_\n"
    note = (
        "\n\n_These turns are verbatim captured text, not curated decisions. Curated decisions and "
        "open questions come from `liaison_note`._"
    )
    text = ""
    for max_chars, per_turn in _CONVERSATION_SIZES:
        body = conversations.excerpt(chosen, root=store.root.parent, max_chars=max_chars, per_turn=per_turn)
        text = "\n".join([heading, lead + meta, body]) + note
        if len(text) <= CONVERSATION_MAX_CHARS:
            return text
    return text[: CONVERSATION_MAX_CHARS - len(note) - 4].rstrip() + " ..." + note


def build_brief(
    store: Store,
    focus: str | None = None,
    max_decisions: int = 12,
    max_facts: int = 8,
    from_agent: str = "unknown client",
    where: Callable[[Entry], bool] | None = None,
    last_conversation: bool | Literal["fallback"] = False,
) -> str:
    live = store.live(where=where)
    dead = store.superseded_ids()

    def pick(kind: str, limit: int) -> list[Entry]:
        """Best first: ranked against the focus when there is one, else newest."""
        pool = [e for e in live if e.kind == kind]
        if focus and len(pool) > limit:
            ranked = search(pool, focus, limit=limit, include_superseded_ids=dead)
            return [e for e, _ in ranked]
        return pool[::-1][:limit]

    state = [e for e in live if e.kind == "state" and e.status != "resolved"][::-1]
    questions = [e for e in live if e.kind == "question" and e.status != "resolved"][::-1]
    decisions = pick("decision", max_decisions)
    facts = pick("fact", max_facts)
    artifacts = [e for e in live if e.kind == "artifact"][::-1][:6]
    # Only *end* boundaries. A resume marker is bookkeeping, not context,
    # and letting one through here overwrites the most useful line in the
    # brief: what the previous session was in the middle of.
    boundaries = [e for e in live if e.kind == "boundary" and e.title.startswith("Session ended")][-1:]
    has_curated_context = any((state, questions, decisions, facts, artifacts))
    capture_section = ""
    if last_conversation is True or (last_conversation == "fallback" and not has_curated_context and where is None):
        capture_section = _last_conversation(store, curated_empty=not has_curated_context)

    parts: list[str] = [_HEADER.format(workspace=store.workspace, from_agent=from_agent)]

    # Freshness line. A session that believes it recorded context, but whose
    # client never had the tools attached, produces a silent no-op: the user
    # only discovers the handoff was empty at the moment they needed it. Stating
    # when the store was last written, and by which client, makes that visible
    # on the receiving side instead.
    everything = store.all() if where is None else [e for e in store.all() if where(e)]
    writes = [e for e in everything if e.kind != "boundary"]
    if writes:
        last = writes[-1]
        parts.append(
            f"_{len(writes)} entries (session markers not counted). Last written {last.created_at[:16]} "
            f"by `{last.provenance.agent or 'unknown client'}`._\n"
        )

    parts.append("## Where the work stands\n")
    if state:
        parts.extend(_fit(state[:4], _STATE))
    elif capture_section:
        parts.append("_No current-state note was recorded. Check the captured conversation below for recent progress._")
    else:
        parts.append(
            "_No current-state entry was recorded. Ask the user where things stand "
            "before assuming, and record the answer with `liaison_note(kind='state')`._"
        )

    if boundaries:
        b = boundaries[0]
        parts.append(f"\n**Last session ended:** {b.title} - {b.body}".rstrip(" -"))

    parts.append("\n## Open questions\n")
    if questions:
        parts.extend(_fit(questions, _QUESTIONS))
    else:
        parts.append("_None recorded._")

    parts.append("\n## Decisions already made (do not re-open without saying why)\n")
    if decisions:
        parts.extend(_fit(decisions, _DECISIONS))
    else:
        parts.append("_None recorded._")

    if facts:
        parts.append("\n## Things learned the hard way\n")
        parts.extend(_fit(facts, _FACTS))

    if artifacts:
        parts.append("\n## Artifacts produced\n")
        parts.extend(_fit(artifacts, _ARTIFACTS))

    if focus:
        parts.append(f'\n## Additional context matching "{focus}"\n')
        extra_ids = {e.id for e in state + questions + decisions + facts + artifacts}
        hits = [
            (e, s)
            for e, s in search(live, focus, limit=12, include_superseded_ids=dead)
            if e.id not in extra_ids and e.kind != "boundary"
        ][:5]
        if hits:
            parts.extend(_fit([e for e, _ in hits], _EXTRA))
        else:
            parts.append("_Nothing further._")

    if capture_section:
        parts.append(capture_section)

    parts.append(_FOOTER)
    return "\n".join(parts)
