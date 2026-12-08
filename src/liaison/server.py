"""Liaison MCP server.

Six tools. The count is a design constraint, not an accident -- every tool you
add is one the client model has to choose between correctly, and a model that
is unsure which tool to call defaults to calling none.

    liaison_resume      read in:  start here, every session
    liaison_note        write:    record a decision / fact / state / question
    liaison_search      read in:  ask the librarian
    liaison_supersede   write:    replace something that is now wrong
    liaison_handoff     write:    close this session, produce the brief
    liaison_status      read in:  what is in the store

Transport is stdio, which every MCP client supports. There is no network
listener: the store is a directory on your disk. Plugins can extend the server
(see docs/plugins.md).
"""

from __future__ import annotations

import functools
import os
import re
import threading

# The MCP Python SDK renamed FastMCP to MCPServer in 2.0 and moved the module.
# The decorator and run() APIs are otherwise identical, so one import shim keeps
# this server working on both. Pinning to a single major version would be an odd
# thing for a tool whose entire premise is not being locked to one vendor's
# release cycle.
try:  # mcp >= 2.0
    from mcp.server.mcpserver import MCPServer as _MCPServer
except ModuleNotFoundError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _MCPServer

from . import conversations, notes, plugins
from .autosave import (
    SessionRecorder,
    autosave_enabled,
    autosave_interval,
    describe_live,
    install_exit_hooks,
    live_sessions,
    recover_orphans,
)
from .handoff import build_brief
from .locate import describe, list_workspaces, resolve, store_for
from .retrieval import search as bm25_search
from .schema import Entry, Provenance
from .store import Store, os_error_lines

INSTRUCTIONS = """Liaison holds the working context for this project so it can move
between AI clients without the user re-explaining anything.

Call `liaison_resume` once at the start of a session, before asking the user for
background. During the session call `liaison_note` whenever a decision is made,
a non-obvious fact is discovered, the state of the work changes, or a question
is left open -- do this as it happens, not at the end, because the session may
end abruptly when the user's quota runs out. When the user says they are hitting
a limit or switching providers, call `liaison_handoff` and give them the brief.

You do not have to work out which project this is. The server resolves it
from the directory it was launched in -- do not ask the user for it.

The session is autosaved, so a session that dies before it can hand off is
still recorded. That is a floor, not a substitute: an autosaved digest says
what you called, while `liaison_note` says what you learned."""

mcp = _MCPServer("liaison", instructions=INSTRUCTIONS)


def _store() -> Store:
    return Store()


def _readable_write_errors(tool):
    """Let a tool that cannot write the store answer with the reason, not "Error executing tool".

    The text is what the command line prints in the same situation. The tool's signature, and so
    its schema, is unchanged.
    """

    @functools.wraps(tool)
    def wrapper(*args, **kwargs):
        try:
            return tool(*args, **kwargs)
        except OSError as exc:
            return "\n".join(os_error_lines(exc)) + "\nNothing was recorded."

    return wrapper


_RECORDER: SessionRecorder | None = None
_RECORDER_LOCK = threading.Lock()


def _recorder() -> SessionRecorder:
    """The session recorder for this server process, started on first use.

    Lazily built so that importing this module -- which the tests and the CLI
    both do -- neither spawns a thread nor registers an exit hook that would
    write a stray boundary into the user's real store.
    """
    global _RECORDER
    with _RECORDER_LOCK:
        if _RECORDER is None:
            _RECORDER = SessionRecorder(_store)
            if autosave_enabled():
                _RECORDER.start()
                install_exit_hooks(_RECORDER)
        return _RECORDER


def _workspace_line(store: Store) -> str:
    """State which project this is and how the server decided.

    The model must never have to ask the user which project they are in -- and
    must never silently guess wrong either. When the launch directory gives no
    answer, say so plainly instead of inventing a plausible-looking name.
    """
    if store.source == "unknown":
        return (
            f"**Workspace `{store.workspace}`.** This client was launched from a "
            f"directory that is not inside any project (`{os.getcwd()}`), so this is "
            "a shared catch-all store rather than this project's context. If that is "
            "wrong, the user should set `LIAISON_WORKSPACE` in this client's MCP config."
        )
    how = {
        "env": "LIAISON_WORKSPACE",
        "registry": "the project registry (`liaison projects link`)",
        "marker": "a `.liaison/workspace` marker in this project",
        "worktree": "the repository this worktree belongs to",
        "project": "the project directory this client was launched in",
        "cwd": "the directory this client was launched in",
        "explicit": "set explicitly",
    }.get(store.source, store.source)
    return f"**Workspace `{store.workspace}`** -- resolved from {how}. Do not ask the user which project this is."


def _provenance(agent: str | None, model: str | None, session: str | None) -> Provenance:
    return Provenance(
        author=os.environ.get("LIAISON_AUTHOR", os.environ.get("USER", "unknown")),
        # Clients that set LIAISON_AGENT in their MCP config get correct
        # attribution without the model having to guess its own name.
        agent=agent or os.environ.get("LIAISON_AGENT"),
        model=model or os.environ.get("LIAISON_MODEL"),
        session=session or os.environ.get("LIAISON_SESSION"),
    )


@mcp.tool()
@_readable_write_errors
def liaison_resume(focus: str = "", agent: str = "", ref: str = "", conversation: str = "") -> str:
    """Load the project's working context. Call this at the start of a session,
    before asking the user to explain the project.

    Args:
        focus: optional topic to bias the brief toward, e.g. "payment settlement".
        agent: which client you are, e.g. "claude-code", "codex", "cursor", "gemini-cli".
        ref: which project to resume, when this client was not launched inside
              one -- chat clients never are. Accepts the short code a handoff
              printed, or the project name in any capitalisation or spacing
              ("My App" finds "my-app"). Leave blank to use the
              directory this client started in.
        conversation: continue one specific earlier chat, from any client.
              The brief lists recent ones with ids; pass an id or a few words of
              the title. This overrides `ref`, because a conversation knows which
              project it belonged to.
    """
    # Plugins may add a line under the workspace line. This runs before anything
    # is read, and is bounded: a slow plugin is abandoned rather than allowed to
    # hang the client.
    extra = plugins.emit_lines("before_resume", store=_store(), agent=agent, focus=focus, conversation=conversation)

    conv_text = ""
    if conversation:
        everything = conversations.gather()
        hits = conversations.find(everything, conversation)
        if not hits:
            return f"No conversation matches `{conversation}`.\n\n" + (
                conversations.describe(everything) or "No conversations have been recorded yet."
            )
        if len(hits) > 1:
            return (
                f"`{conversation}` matches {len(hits)} conversations. Ask the user which, "
                f"rather than guessing:\n\n{conversations.describe(hits)}"
            )
        chosen = hits[0]
        ref = ""
        focus = focus or chosen.title
        conv_text = (
            f'## Resuming the conversation "{chosen.title}"\n\n'
            f"_{chosen.client_name}, last active {conversations._ago(chosen.last_at)}, "
            f"project `{chosen.workspace}`. Carry on from where it left off; do not ask the user "
            f"to recap it._\n\n{conversations.excerpt(chosen)}\n\n"
        )
    if conversation:
        store = store_for(chosen.workspace)
    elif ref:
        matches = resolve(ref)
        if not matches:
            known = list_workspaces()
            return f"Nothing here matches `{ref}`.\n\n" + (
                f"Projects on this machine:\n{describe(known)}\n\n"
                "Resume one with its name, or ask the user which they meant."
                if known
                else "No projects have been recorded on this machine yet."
            )
        if len(matches) > 1:
            return (
                f"`{ref}` matches more than one project. Ask the user which, "
                f"rather than guessing:\n\n{describe(matches)}"
            )
        store = store_for(matches[0]["name"])
    else:
        store = _store()
    recorder = _recorder()
    recorder.record("liaison_resume", agent=agent or None, focus=focus or None)

    # Adopt anything a previous session left behind BEFORE reading the store,
    # so a session that was killed without handing off still shows up in this
    # brief rather than as a silent gap in it.
    recovered = recover_orphans(store, current_session=recorder.session_id)

    header = _workspace_line(store) + "".join(f"\n_{line}_" for line in extra)
    if not store.all():
        # A dead end here is the failure that looks like a broken product: the
        # context exists, this client simply resolved to the wrong store
        # because it was never launched inside a project. Point at what is
        # actually on disk instead of reporting emptiness.
        others = [w for w in list_workspaces() if w["name"] != store.workspace]
        if others:
            return (
                f"{header}\n\n"
                f"This store is empty, but {len(others)} other project(s) on this "
                f"machine are not. This client was probably not launched inside a "
                f"project directory, which is normal for chat clients.\n\n"
                f"{describe(others)}\n\n"
                "Call `liaison_resume` again with `ref` set to the right one -- "
                "the name works in any capitalisation. Ask the user if it is not obvious."
                + conversations.section(conversations.gather())
            )
        return (
            f"{header}\n\n"
            f"The store is empty ({store.root}). Nothing to resume. As this "
            "session produces decisions and findings, record them with "
            "`liaison_note` so the next session -- in this client or another -- "
            "starts warm."
        )
    # Build the brief BEFORE recording the resume, so the brief reflects the
    # store exactly as the previous session left it.
    brief = build_brief(
        store,
        focus=focus or None,
        from_agent=_last_writer(store, agent),
        last_conversation=False if conversation else "fallback",
    )
    store.append(
        Entry(
            workspace=store.workspace,
            kind="boundary",
            title=f"Session resumed in {agent or 'unknown client'}",
            body=f"focus={focus or 'none'}",
            provenance=_provenance(agent, None, None),
        )
    )
    notice = ""
    if recovered:
        notice += (
            f"\n\n_Recovered {len(recovered)} session(s) that ended without a "
            "handoff; their autosaved digests are in the brief above._"
        )

    # The log is only as fresh as the last `liaison_note`. A session working
    # right now may have recorded nothing for twenty minutes and still be deep
    # in the problem, so say so rather than letting this brief read as the
    # current state of the work.
    due = store.needs_review()
    if due:
        notice += "\n\n## Your entries due for review\n\n"
        notice += (
            "_These are past their review date and are shown as unconfirmed. "
            "Re-affirm with `liaison_supersede` (same wording is fine -- it "
            "records that you checked) or correct it._\n\n"
        )
        notice += "\n".join(
            f"- `{e.id}` {e.title}: {int(e.age_days())}d old, review set at {e.review_after()}d" for e in due
        )

    others = live_sessions(store, exclude=recorder.session_id)
    if others:
        notice += "\n\n## Sessions open right now\n\n" + "\n".join(f"- {describe_live(d)}" for d in others)
        notice += (
            "\n\n_Another client is working in this project as you read this. "
            "Coordinate with the user before redoing anything above, and expect "
            "the store to change underneath you._"
        )
    pick = "" if conversation else conversations.section(conversations.gather())
    return f"{header}\n\n{conv_text}{brief}{pick}{notice}"


def _last_writer(store: Store, current_agent: str) -> str:
    for e in reversed(store.all()):
        a = e.provenance.agent
        if a and a != current_agent:
            return a
    return "a previous session"


@mcp.tool()
@_readable_write_errors
def liaison_note(
    kind: str,
    title: str,
    body: str = "",
    tags: str = "",
    status: str = "",
    review_days: int = 0,
    agent: str = "",
    model: str = "",
    subject: str = "",
) -> str:
    """Record one piece of working context so it survives into the next session.

    Record as it happens, not in a batch at the end -- sessions end abruptly.

    Args:
        kind: one of decision | fact | state | question | artifact.
              decision = a choice made and the reason for it (most valuable).
              fact     = something discovered that cost effort to learn.
              state    = where the work stands right now.
              question = unresolved, needs the user or another session.
              artifact = a file, URL or output produced.
              heartbeat = a scheduled check that found nothing new. Counted, never
              briefed; do not use it for project progress.
        title: one line, specific. "Chose JSONL over SQLite for the store", not "storage".
        body: the reasoning, constraint or detail. A decision without its reason
              is worth very little to the next session.
        tags: comma-separated.
        status: for state use "current"; for question use "open" or "resolved".
        subject: optional workstream name ("payment settlement"). A new state
              only retires earlier states about the same subject, so two
              parallel streams do not overwrite each other. Leave blank for
              the single project-wide "where the work stands" line.
        review_days: how many days before the user should be asked to confirm
              this is still true. Set it for anything that goes out of date on
              a schedule -- a deploy procedure, a rate, a contact. Leave at 0
              for the project default; omit it for reasoning that does not rot.
        agent: which client you are.
        model: your model identifier, if you know it.
    """
    valid = {"decision", "fact", "state", "question", "artifact", "heartbeat"}
    if kind not in valid:
        return f"Invalid kind '{kind}'. Use one of: {', '.join(sorted(valid - {'heartbeat'}))}."
    if not title.strip():
        return "A title is required."

    store = _store()
    entry, duplicate = notes.record(
        store,
        kind=kind,
        title=title,
        body=body,
        tags=[t for t in tags.split(",") if t.strip()],
        status=status,
        review_days=review_days,
        provenance=_provenance(agent, model, None),
        subject=subject,
    )
    if duplicate is not None:
        return f"Already recorded as `{duplicate.id}` ({kind}): {duplicate.title}. Nothing new was written."
    _recorder().record("liaison_note", title=entry.title, agent=agent or None)
    return f"Recorded {kind} `{entry.id}`: {entry.title}"


_ID = re.compile(r"[0-9a-f]{12}")

# Entries are stored whole, and a captured reply can run to many KB, so what a
# search *returns* is bounded here rather than at capture. A list shows the start
# of each hit; asking for one entry by id returns it a page at a time.
_HIT_CHARS = 1200
_PAGE_CHARS = 12_000


def _speaker(e) -> str:
    return f" | {e.role}" if e.kind == "transcript" and e.role else ""


@mcp.tool()
def liaison_search(query: str, kinds: str = "", limit: int = 8, offset: int = 0) -> str:
    """Ask the librarian for context already recorded in this project.

    Use this instead of asking the user to re-explain something they may have
    already told a previous session.

    Args:
        query: natural language or keywords, or an entry id from a brief.
        kinds: optional comma-separated filter, e.g. "decision,question".
        limit: max results.
        offset: when `query` is an entry id and the entry is longer than one page,
              the character to continue from (the reply says what to pass).
    """
    store = _store()
    _recorder().record("liaison_search", query=query)
    kind_list = [k.strip() for k in kinds.split(",") if k.strip()] or None
    pool = store.all()
    # The brief points at truncated entries by id, so an id has to work as a
    # query. This is a lookup, not a ranking.
    wanted = query.strip().strip("`")
    exact, home = (next((e for e in pool if e.id == wanted), None), store) if _ID.fullmatch(wanted) else (None, None)
    if _ID.fullmatch(wanted) and not exact:
        # A resumed conversation names its entries by id, and the client resuming it is
        # usually in some other project: an id has to resolve wherever it was written.
        exact, home = conversations.find_entry(wanted)
    if exact:
        flag = "  [SUPERSEDED - historical only]" if exact.id in home.superseded_ids() else exact.age_note()
        body = exact.shown_body() or "_(no body)_"
        start = max(0, int(offset or 0))
        page = body[start : start + _PAGE_CHARS]
        more = ""
        if start + _PAGE_CHARS < len(body):
            more = (
                f"\n\n_[characters {start}-{start + len(page)} of {len(body)}; "
                f"continue with liaison_search `{exact.id}` offset={start + len(page)}]_"
            )
        return (
            f"### {exact.title}{flag}\n"
            f"`{exact.id}` | {exact.kind}{_speaker(exact)} | {exact.provenance.agent or '?'} | "
            f"{exact.created_at[:10]}\n{page}{more}\n"
        )
    hits = bm25_search(
        pool,
        query,
        limit=limit,
        kinds=kind_list,
        include_superseded_ids=store.superseded_ids(),
    )
    if not hits:
        return (
            f"No context recorded for '{query}'. Say so plainly rather "
            "than inferring an answer -- an empty result is information, and "
            "the honest move is to ask the user and then record what they say."
        )
    dead = store.superseded_ids()
    out = [f"{len(hits)} result(s) for '{query}':\n"]
    for e, score in hits:
        flag = "  [SUPERSEDED - historical only]" if e.id in dead else e.age_note()
        body = e.shown_body() or "_(no body)_"
        if len(body) > _HIT_CHARS:
            body = (
                body[:_HIT_CHARS].rstrip()
                + f" ...[{len(body) - _HIT_CHARS} more chars; all of it: liaison_search `{e.id}`]"
            )
        out.append(
            f"### {e.title}{flag}\n"
            f"`{e.id}` | {e.kind}{_speaker(e)} | {e.provenance.agent or '?'} | "
            f"{e.created_at[:10]} | score {score:.2f}\n"
            f"{body}\n"
        )
    return "\n".join(out)


@mcp.tool()
@_readable_write_errors
def liaison_supersede(entry_id: str, title: str, body: str = "", agent: str = "", status: str = "") -> str:
    """Replace a previous entry that is now wrong or out of date.

    Nothing is deleted: the old entry stays readable as history but stops being
    treated as current. Use this rather than quietly contradicting recorded
    context -- an unexplained contradiction is how a handoff loses trust.

    Args:
        entry_id: the id shown in search results or the brief.
        title: the corrected statement.
        body: what changed and why.
        agent: which client you are.
        status: leave blank to keep the old entry's status. Pass "resolved" to
              close an open question -- the only way a question leaves the brief.
    """
    if status and status not in ("current", "open", "resolved"):
        return f'Invalid status \'{status}\'. Use "current", "open" or "resolved".'
    store = _store()
    old = store.get(entry_id)
    if not old:
        return f"No entry `{entry_id}` in workspace `{store.workspace}`."
    entry = Entry(
        workspace=store.workspace,
        kind=old.kind,
        title=title.strip(),
        body=body.strip(),
        tags=old.tags,
        status=status or old.status,
        review_days=old.review_days,
        supersedes=old.id,
        provenance=_provenance(agent, None, None),
    )
    store.append(entry)
    _recorder().record("liaison_supersede", title=entry.title, agent=agent or None)
    return f"`{entry.id}` supersedes `{old.id}` ({old.title})."


@mcp.tool()
@_readable_write_errors
def liaison_handoff(reason: str = "manual", note: str = "", agent: str = "", focus: str = "") -> str:
    """Close this session and produce a brief for the next one.

    Call this when the user says they are running out of quota, switching
    provider, or stopping for the day. Give them the returned brief -- they can
    paste it into the other client, or that client can call `liaison_resume`
    and get the same thing.

    Args:
        reason: rate_limit | quota | switching_provider | end_of_session | manual.
        note: what you were in the middle of. Be concrete -- this is the single
              most useful line in the brief.
        agent: which client you are.
        focus: optional topic to bias the brief toward.
    """
    store = _store()
    recorder = _recorder()
    recorder.record("liaison_handoff", agent=agent or None)
    marker = store.append(
        Entry(
            workspace=store.workspace,
            kind="boundary",
            title=f"Session ended ({reason})",
            body=note.strip() or "No note recorded.",
            provenance=_provenance(agent, None, None),
        )
    )
    # An explicit note beats anything autosave could reconstruct, so tell the
    # recorder this session is closed. If work continues after the handoff,
    # autosave picks it back up and closes that tail on the way out.
    recorder.mark_handoff()
    brief = build_brief(store, focus=focus or None, from_agent=agent or "a previous session", last_conversation=True)
    # Give the user one line to carry, so picking this up elsewhere never
    # depends on the next client guessing which project it is looking at.
    pickup = (
        "## Give the user this line to paste anywhere\n\n"
        f"    liaison_resume  ref: {marker.id[:6]}\n\n"
        f"_Or `ref: {store.workspace}` for the whole project. Either works in any "
        "client on this machine, including ones with no project directory._\n"
    )
    return f"{pickup}\n---\n\n{brief}"


@mcp.tool()
def liaison_status() -> str:
    """Report what is in this project's Liaison store."""
    store = _store()
    _recorder().record("liaison_status")
    s = store.stats()
    kinds = ", ".join(f"{k}: {v}" for k, v in sorted(s["by_kind"].items())) or "nothing yet"
    agents = ", ".join(s["agents_seen"]) or "none recorded"
    saving = f"every {autosave_interval()}s and on exit" if autosave_enabled() else "OFF"
    out = (
        f"Workspace `{s['workspace']}` at {s['path']}\n"
        f"Resolved from: {s['source']}\n"
        f"{s['entries']} entries ({s['live']} current)\n"
        f"By kind: {kinds}\n"
        f"Clients that have written here: {agents}\n"
        f"Autosave: {saving}"
    )
    for line in plugins.emit_lines("status_lines", store=store):
        out += f"\n{line}"
    others = live_sessions(store, exclude=_recorder().session_id)
    if others:
        lines = "\n".join(f"  - {describe_live(d)}" for d in others)
        out += f"\nOther sessions open right now:\n{lines}"
    return out


# Surfaces some clients show as menus rather than leaving to the model: a prompt
# becomes a slash command, a resource something the user can attach. Registered
# defensively, since SDK versions differ and a missing menu must never stop the
# server. Which clients actually render them is not something this file can know.
try:

    @mcp.prompt()
    def resume(conversation: str = "") -> str:
        """Pick up an earlier conversation, from any client."""
        if conversation:
            return (
                f'Call liaison_resume with conversation="{conversation}" and carry on from there '
                "without asking me to recap."
            )
        return "Call liaison_resume, show me my recent conversations, and let me choose one to continue."

    @mcp.resource("liaison://conversations")
    def conversations_resource() -> str:
        """Recent conversations from every client, newest first."""
        return conversations.describe(conversations.gather(), limit=30) or "No conversations recorded yet."
except Exception:
    pass


_BUILTIN_TOOLS = (
    "liaison_resume",
    "liaison_note",
    "liaison_search",
    "liaison_supersede",
    "liaison_handoff",
    "liaison_status",
)


def _register_plugin_tools(server=None) -> None:
    """Add the tools plugins asked for. Called once, before the server runs."""
    server = server or mcp
    for tool in plugins.collect_tools(_BUILTIN_TOOLS):
        try:
            if tool.replace:
                plugins.remember_original(tool.name, globals()[tool.name])
                server.remove_tool(tool.name)
            server.tool(name=tool.name)(tool.fn)
        except Exception as exc:  # one bad tool must not stop the server
            plugins.record_failure(tool.plugin, f"tool {tool.name!r} not registered: {exc!r}")


def main() -> None:
    plugins.load_plugins(surface="mcp")
    _register_plugin_tools()
    # Build the recorder before serving so the exit hooks are installed while
    # we are still on the main thread -- signal handlers cannot be registered
    # from anywhere else, and the first tool call may not arrive on one.
    _recorder()
    plugins.emit_server_start(surface="mcp", store_factory=_store)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
