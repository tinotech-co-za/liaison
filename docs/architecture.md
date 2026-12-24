# Architecture

Liaison is a small Python package. It keeps working context in plain files on one machine and exposes it to AI clients
over MCP. This page describes how the pieces fit together. The source is in `src/liaison/`.

```
                 ┌──────────────┐        ┌───────────────────┐
 AI client ─MCP─▶│ liaison-mcp  │──────▶ │                   │
                 │  (server.py) │        │   Store           │   ~/.liaison/<project>/
                 └──────────────┘        │   (store.py)      │──▶  entries.jsonl
 liaison CLI ───────────────────────────▶│                   │     context/*.md
                                         │                   │     capture/ sessions/
 Stop hook + scheduled scan              │                   │
   └─▶ liaison capture ─▶ capture.py ───▶│                   │
        reads client transcripts and     └───────────────────┘
        databases (read-only)
```

## Store layout

A project is a directory under the store root. The root is `~/.liaison`, or `LIAISON_HOME`.

```
~/.liaison/
  <project>/
    entries.jsonl      the append-only log, one JSON entry per line
    context/           one Markdown file per entry, named <date>-<slug>-<id>.md
    capture/           one small JSON watermark per captured session
    sessions/          one JSON checkpoint per live or recently ended session
  capture-exclude.txt  projects capture leaves alone (one per line)
  capture-skip-agents.txt  clients capture leaves alone (one per line)
  scan-state.json      state for the background scan
  plugins/<name>/      a directory each plugin may use
  plugins.log          plugin failures
```

`entries.jsonl` is the source of truth. The Markdown files are a readable copy so a person, a `grep`, or a client with
filesystem access but no MCP can read the same context. A write appends one line to the log and writes one Markdown
file. Nothing is ever rewritten or deleted. Two clients writing at the same time cannot lose each other's work, because
an append never overwrites. A line that does not parse is skipped when reading, so one bad write cannot hide the rest.

`capture/` and `sessions/` are scratch state, not context. They are small files overwritten in place, and they are kept
out of the log on purpose: appending bookkeeping every couple of minutes would grow the store without making any brief
better.

## The entry

Every line of `entries.jsonl` is one entry (`schema.py`). Lines end at a newline only, so U+2028, U+2029 and U+0085
may appear unescaped inside a string:

| Field | Meaning |
|---|---|
| `id` | 12 hex characters, derived from the content and the time |
| `workspace` | the project name |
| `kind` | `decision`, `fact`, `state`, `question`, `artifact`, `boundary`, `transcript`, `conversation` or `heartbeat` |
| `title`, `body` | one specific line, and the reasoning or detail |
| `tags` | list of strings |
| `status` | `current`, `open`, `resolved` or `superseded`, where it applies |
| `supersedes`, `also_supersedes` | the entry (or further entries) this one replaces |
| `review_days` | per-entry override of the review interval (default `LIAISON_STALE_DAYS`, 90) |
| `role` | `user` or `assistant`, on `transcript` entries only |
| `provenance` | `author`, `agent` (the client), `model`, `session` |
| `created_at` | ISO 8601 timestamp, UTC |

The first five kinds are what a model chooses between when it calls `liaison_note`. `boundary` entries are written by
resume, handoff and autosave. `transcript` and `conversation` entries are written by capture. `heartbeat` is a scheduled
check that found nothing new; it is counted but never briefed or searched unless asked for by name.

A `conversation` entry records the chat's title and the folder it ran in. Entries written by earlier versions may also
carry the name of the computer; it is kept untouched on disk and never shown in briefs, search results, conversation
lists or `liaison export`.

Fields a version does not know about are kept and written back unchanged, so a plugin can add its own fields.

Supersession is how the store stays honest. A correction is a new entry whose `supersedes` points at the old one. The old
entry stays in the log; the brief leaves it out, and search ranks it at 15% of its score so it can never outrank its
replacement but can still be found. A new `state` entry retires earlier `state` entries about the same `subject`, so two
parallel workstreams do not overwrite each other. `also_supersedes` exists because two sessions that append at once can
each retire only the state they saw, leaving two live branches, and a single field cannot retire both.

## Which project is this

The server does not ask. `store.resolve_workspace` picks the project from the directory the client was launched in. In
order, the first statement wins:

1. `LIAISON_WORKSPACE`
2. a folder pinned with `liaison projects path` (the registry in `registry.py`)
3. a `.liaison/workspace` or `.liaison-workspace` file naming the project
4. for a linked git worktree, the main repository it belongs to
5. for `~/.t3/worktrees/<project>/<thread>`, the project directory
6. the nearest ancestor with a project marker (`.git`, `pyproject.toml`, `package.json`, `CLAUDE.md`, `AGENTS.md` and
   others), by directory name

The walk stops at your home directory and at the filesystem root without treating either as a project. A client launched
from there gets the workspace `default`, and the brief says so, rather than quietly mixing every project together.
`liaison projects link ALIAS WORKSPACE` makes two names mean one project. The name found above, or given with
`--workspace`, is replaced by the one it is linked to. `liaison projects migrate` plans a merge of
stores that were split by an earlier mismatch; it copies and never deletes.

## The MCP server

`liaison-mcp` (`server.py`) is an MCP server over standard input and output, built on the official MCP Python SDK.
It works with SDK 1.x and 2.x through one import shim, since 2.0 renamed `FastMCP` to `MCPServer`. Standard output carries
the protocol, so nothing in the server may print to it.

It registers six tools. Six is a ceiling: each tool is one more choice a client model has to get right.

| Tool | What it does |
|---|---|
| `liaison_resume` | Builds the brief for the resolved project (or a `ref`, or a `conversation`) and records that a session started |
| `liaison_note` | Appends one entry; a repeat of the same kind, title and body inside `LIAISON_DEDUPE_SECONDS` is treated as a retry |
| `liaison_search` | BM25 search over the store |
| `liaison_supersede` | Writes a replacement entry that points at the old one |
| `liaison_handoff` | Writes the end-of-session entry and returns the brief |
| `liaison_status` | Counts, which clients have written, and which sessions are running |

It also registers a `resume` prompt and a `liaison://conversations` resource, defensively, because SDK versions differ and
a missing menu must never stop the server.

Plugins load when the `liaison` command or `liaison-mcp` starts (see [plugins.md](plugins.md)) and may add tools and
react to events such as an entry being written.

## Capture

Models do not reliably record what they learn, and a store that depends on that is empty when you need it. So capture
reads the conversation the client already wrote down.

Two triggers run the same code (`capture.py`):

* A **Stop hook** in Claude Code runs `liaison capture --quiet` at the end of every turn.
* A **scheduled scan** runs `liaison capture --all` every two minutes (launchd, a systemd user timer, cron, or a Windows
  scheduled task). It covers every client that writes conversations to disk, including those with no hook.

`capture --all` discovers sources: JSONL transcripts under `~/.claude/projects/`, JSONL rollouts under
`~/.codex/sessions/`, Cursor's `state.vscdb` and OpenCode's `opencode.db`. The last two have their own readers
(`cursor.py`, `opencode.py`) because they are SQLite databases in undocumented formats. Those readers open the database
read-only (immutable when the client is closed, since a write-ahead-log database with no `-shm` file cannot be opened
plain read-only), select only the columns and tables they need, and never write. OpenCode's file also holds credentials,
so its reader selects from two tables and no others.

For each session the reader produces turns: the text of what the person said and the visible replies. Hidden reasoning,
tool calls, tool results and the harness's own injected instructions are dropped. The turns are written as `transcript`
entries with `role` set, together with one `conversation` entry per chat holding its title and the folder it ran in. The
project comes from that folder. A Cursor conversation whose folder cannot be recovered goes to a project called `cursor`,
and imported chats go to `chat-imports` unless `--into` says otherwise.

Capture is incremental and idempotent. A watermark per session in `capture/` records which turns were seen, so running it
a hundred times writes nothing twice. A lock keeps the hook, the scan and a hand-run backfill from writing the same
turns at once. A single turn is capped at 100,000 characters. Projects (`capture-exclude.txt`) and clients
(`capture-skip-agents.txt`) can be left alone entirely.

`liaison import` (`chatimport.py`) does the same for a ChatGPT or claude.ai data export, which is a file you download
rather than something on disk.

## Autosave

A session can end abruptly; that is why the tool exists. So `liaison_handoff` is not the only way a session is recorded
(`autosave.py`).

* While the server runs it rewrites one checkpoint file in `sessions/` on every tool call and on an interval
  (`LIAISON_AUTOSAVE_INTERVAL`).
* It appends exactly one `boundary` entry to the log when the session ends, however it ends: a handoff, a signal from the
  client, standard input closing, or the next `liaison_resume` finding a checkpoint whose process is gone.
* A session that only called `liaison_status` leaves no trace.
* An explicit handoff note is never overwritten by a generated one.

The digest says which tools the session called and what it searched for. Only `liaison_note` records what it learned.

## Resume and the handoff brief

`handoff.build_brief` writes the brief. It is addressed to a model, not a person: it opens with instructions, states what
is current and says what not to re-open. Sections, in order: where the work stands (current `state` entries), how the
last session ended, open questions, decisions already made, things learned the hard way, artifacts produced, and, when a
`focus` is given, additional entries that match it. Superseded entries are left out.

The brief is bounded because the reason to switch client is usually that you ran out of budget, and 60,000 tokens of
history spends the budget you just bought. Each section has a character budget and each entry a cap; the whole brief is
held to about 5,000 tokens (`BRIEF_MAX_CHARS`, 24,000 characters, is asserted in the tests). An entry that does not fit is
listed by title and id, and `liaison_search` given the id returns it whole.

`liaison_resume` also reports other sessions open right now, with how long ago each last did anything, and entries past
their review date. The log is only as fresh as the last note, so a brief that stayed silent about a running session would
read as the current state of work that has moved on.

`liaison brief` prints the same document so it can be pasted into a client that has no MCP. That client cannot call
tools, and a person who relied on automatic capture alone has no `liaison_note` entries, so `liaison brief` and the brief
`liaison_handoff` returns (`build_brief(..., last_conversation=True)`) add a "Last captured conversation" section when the
project has one. It is the most recent conversation of this project only, found with `conversations.gather` and cut with
`conversations.excerpt`, which keeps the end of the conversation and holds the whole section to
`CONVERSATION_MAX_CHARS` (3,000 characters). It says the turns are verbatim captured text, not curated decisions, and,
when there are no open questions or decisions, that nothing was recorded with `liaison_note` and the conversation is the
record. A project with no captured conversation gets exactly the brief it got before. `liaison_resume` does not add the
section: it offers the list of recent conversations to pick from, and a chosen one is shown whole by `conversation`.

## Search

`retrieval.py` is BM25 over each entry's title, body and tags. There is no embedding model and no network call. A small
suffix stripper handles plurals and verb endings, which recovers most of what a real stemmer would over short technical
notes. Scores are adjusted by kind: decisions, state and questions get a small boost, artifacts and boundaries are
lowered, and captured transcript turns are weighted at half so that raw conversation never outranks a note written on
purpose. Superseded entries are multiplied by 0.15. Heartbeats are excluded unless asked for.

## Plugins

Everything above is the core. Optional behaviour lives in separate packages that register through the `liaison.plugins`
entry point group: extra subcommands, extra MCP tools, and handlers for events such as `before_append` and
`after_append`. A broken plugin is skipped and cannot break the core. See [plugins.md](plugins.md).
