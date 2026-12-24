# Liaison

[![CI on main](https://github.com/tinotech-co-za/liaison/actions/workflows/ci.yml/badge.svg?branch=main&event=push)](https://github.com/tinotech-co-za/liaison/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush)
[![PyPI](https://badge.fury.io/py/liaison-sync.svg)](https://pypi.org/project/liaison-sync/)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](https://pypi.org/project/liaison-sync/)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](https://github.com/tinotech-co-za/liaison/blob/main/LICENSE)

Hand a working session from one AI client to another without re-explaining the project.

If you pay for more than one AI coding subscription, you will hit a usage limit in the middle of a task, or you will
want a different model for the next part. The new client knows nothing about what you decided an hour ago, and you
spend your fresh budget on a recap. Liaison keeps the working context in a local store that every client can read and
write, so the next session starts where the last one stopped.

Everything runs on your machine, and Liaison itself makes no network calls. What it hands to your AI client is a
different matter; see [Privacy](#privacy).

```
Claude Code ─┐
Codex       ─┤
Grok Build  ─┤
Cursor      ─┼─ MCP ─→  liaison  ─→  ~/.liaison/<project>/
OpenCode    ─┤                       entries.jsonl   (append-only log)
Gemini CLI  ─┘                       context/*.md    (readable copy of each entry)
```

## Quick start

### Let your AI agent set it up

Copy this prompt and paste it into Claude Code, Codex, Grok Build, Cursor, OpenCode or any agent that can run commands on your
machine:

```text
Set up Liaison on this machine. Liaison keeps a project's working context in a local store so another AI client can
pick the work up without a recap. Everything runs locally.

1. Read https://raw.githubusercontent.com/tinotech-co-za/liaison/main/llms-install.md and follow it step by step.
2. If you cannot fetch that page, do this instead: install the PyPI package liaison-sync (pipx install liaison-sync,
   or uv tool install liaison-sync, or a virtual environment; Python 3.10 or newer; ask me before using sudo; if
   `liaison` is not on PATH yet, call it by its full path), run `liaison setup` and show me the plan, run
   `liaison setup --apply` and read every line (`[~]` or `[!]` means that step did not happen; a client that is not
   installed is just skipped), then run `liaison doctor` from inside a project folder and make sure it ends with OK.
3. Only change what those steps change. Never ask for or print API keys.
4. Tell me what you installed, which clients you connected, which steps were not applied and why, and which clients I
   need to restart.
```

The agent installs the package, shows you the plan before it edits any client configuration, connects the clients it
finds, runs the health check and tells you what to restart. You can read what it will follow in
[llms-install.md](https://github.com/tinotech-co-za/liaison/blob/main/llms-install.md).

### Or do it yourself

Install with any one of these. The distribution is called `liaison-sync`; it installs the `liaison` and `liaison-mcp`
commands and the `liaison` Python package.
Supported Python: 3.10 or newer; we test the oldest and the newest stable on every change, and every stable version in between.

```bash
pipx install liaison-sync        # or:
uv tool install liaison-sync     # or:
pip install liaison-sync
```

On Debian and Ubuntu the system Python refuses a bare `pip install` (PEP 668). Use `pipx` first
(`sudo apt install pipx && pipx ensurepath`, then open a new terminal and run `pipx install liaison-sync`), or `uv tool`.
A virtual environment also works: `sudo apt install python3-venv`, then
`python3 -m venv ~/.venvs/liaison && ~/.venvs/liaison/bin/pip install liaison-sync`, and add `~/.venvs/liaison/bin` to
your `PATH`, so that `liaison setup` and your clients can find `liaison` and `liaison-mcp`.

Then connect your clients. The first command only shows the plan; the second makes the changes, copying each config
file that already exists to a `.liaison-bak-<timestamp>` file before it edits it:

```bash
liaison setup
liaison setup --apply
liaison doctor
```

`liaison setup --apply` registers the MCP server with the clients it finds (Claude Code, Codex, Grok Build and
OpenCode), adds a capture hook for Claude Code, and schedules a background scan every two minutes. Restart any client that was already
running. For Cursor and Gemini CLI, and for doing everything by hand, see [SETUP.md](https://github.com/tinotech-co-za/liaison/blob/main/SETUP.md).

`liaison doctor` checks the two things that break silently: the MCP SDK version, and whether `liaison-mcp` is somewhere
your clients can start it. It exits non-zero and says what is wrong. Run it before blaming a client.

It also lists which clients have Liaison registered, and in which file. It warns about a registration with no
`LIAISON_AGENT` or with a command that no longer exists. It only reads those files, and a client that is not registered
does not make it fail.

For scripts and CI, `liaison doctor --json` and `liaison status --json` print one JSON object. The exit code is the same
as without `--json`. A trimmed example:

```json
{
  "ok": true,
  "checks": [
    { "name": "mcp_sdk", "status": "ok", "detail": "2.4.1  -> MCPServer (2.x)" },
    { "name": "autosave", "status": "ok", "detail": "on, every 30s and on exit" }
  ],
  "clients": [
    {
      "client": "cursor",
      "name": "Cursor",
      "state": "registered",
      "registrations": [
        {
          "path": "~/.cursor/mcp.json",
          "scope": "user",
          "command": "~/old/bin/liaison-mcp",
          "warnings": [
            "LIAISON_AGENT is not set, so notes will not say which client wrote them",
            "command path does not exist: ~/old/bin/liaison-mcp"
          ]
        }
      ],
      "unreadable": [],
      "status": "warning",
      "detail": "registered in ~/.cursor/mcp.json (user); LIAISON_AGENT is not set, so notes will not say which client wrote them; command path does not exist: ~/old/bin/liaison-mcp"
    }
  ]
}
```

A check's `status` is `ok`, `warning`, `problem` or `info`. `ok` at the top is false only when there is a `problem`. A
client's `state` is `registered`, `not_registered`, `not_found` or `unreadable`.

## What a session looks like

1. **Start.** The client calls `liaison_resume`. It gets a short brief: where the work stands, the decisions already
   made and why, open questions, and what to leave alone. You do not recap anything.
2. **During.** The client calls `liaison_note` when something is decided, learned or left open, as it happens rather
   than at the end. Separately, your conversation is captured in the background, so a session that never writes a note
   still leaves a record.
3. **Limit or switch.** When you say you are hitting a limit, the client calls `liaison_handoff`, which closes the
   session and returns the brief. Open another client in the same project and it calls `liaison_resume` and carries on.

If nothing was recorded with `liaison_note`, the brief still carries the conversation. It has a "Last captured
conversation" section: the most recent conversation of this project, its title, client and age, and its last turns as
captured text (about 3,000 characters, keeping the end, where the conclusions are). That text is verbatim, not curated
decisions; curated decisions and open questions come only from `liaison_note`. When a project has no current notes to
brief, `liaison_resume` also includes the latest captured excerpt. You can still pick another chat from its list of recent
conversations.

If the client you need next has no MCP, or you cannot open it, print the same brief and paste it anywhere:

```bash
liaison brief | pbcopy                 # macOS
liaison brief | xclip -selection clip  # Linux
liaison brief | clip                   # Windows
```

Liaison does not try to detect how much quota you have left. Subscriptions do not expose that. The trigger is you
saying "I am switching", or a rate-limit error the client shows you.

## Supported clients

`liaison setup` registers Claude Code, Codex, Grok Build and OpenCode automatically. Cursor and Gemini CLI are
[configured by hand](https://github.com/tinotech-co-za/liaison/blob/main/SETUP.md#3-client-by-client-by-hand).

| Client | MCP tools | Automatic capture | How capture reads it |
|---|---|---|---|
| Claude Code | yes, set up for you | yes | JSONL transcripts under `~/.claude/projects/` (honours `CLAUDE_CONFIG_DIR`), plus a Stop hook |
| Codex | yes, set up for you | yes | JSONL rollouts under `~/.codex/sessions/` (honours `CODEX_HOME`) |
| Grok Build | yes, set up for you | no | MCP tools only; Grok transcripts are not captured yet |
| Cursor | yes, [set up by hand](https://github.com/tinotech-co-za/liaison/blob/main/SETUP.md#3-client-by-client-by-hand) | yes | Cursor's local `state.vscdb` database, opened read-only |
| OpenCode | yes, set up for you | yes | OpenCode's local `opencode.db` database, opened read-only |
| Gemini CLI | yes, [set up by hand](https://github.com/tinotech-co-za/liaison/blob/main/SETUP.md#3-client-by-client-by-hand) | no | MCP tools only; nothing is read from Gemini CLI |

Any other MCP client can use the six tools; only Claude Code, Codex, Cursor and OpenCode are captured. ChatGPT and claude.ai keep conversations
on their own servers, so for those there is `liaison import`, which reads a data export you download yourself.

Cursor and OpenCode store conversations in formats their makers do not document, so those two readers can break in a
new release of the client. When a reader does not recognise a layout it captures nothing and says nothing; the next
scan tries again. `liaison status` shows a `transcript:` count, so you can see whether capture is producing anything.

## The six tools

| Tool | When the client calls it |
|---|---|
| `liaison_resume` | At the start of a session, before asking you anything |
| `liaison_note` | A decision is made, a fact is learned, the state changes, a question is left open |
| `liaison_search` | Instead of asking you to re-explain something |
| `liaison_supersede` | Something recorded is now wrong, or a question is answered |
| `liaison_handoff` | You hit a limit or switch client; returns the brief |
| `liaison_status` | What is in the store, and which sessions are running |

The server also offers a `resume` prompt and a `liaison://conversations` resource. Whether your client shows them as a
menu is up to the client.

## What it does and does not do

It does:

* Keep an append-only log per project under `~/.liaison/`, plus a plain Markdown copy of every entry you can `grep`.
* Work out which project you are in from the directory the client started in, walking up to the nearest project marker
  (`.git`, `pyproject.toml`, `package.json`, `CLAUDE.md` and others). A client started one directory down does not open
  a second, empty store.
* Rank search results with BM25. It is offline and instant, with no embedding model and no provider dependency.
* Keep corrections honest. `liaison_supersede` points a new entry at the one it replaces. The old entry is never deleted
  and is ranked far below its replacement, but you can still find it.
* Bound the brief to roughly 5,000 tokens. A long entry is cut with its id, and `liaison_search` with that id returns
  it whole.
* Checkpoint a live session as it runs, and write an end-of-session entry even if the client dies without calling
  `liaison_handoff`. That autosaved digest is a floor: it says which tools the session called, while only
  `liaison_note` records what the session learned.

It does not:

* Leave the computer it runs on. The store is a directory on that machine, and Liaison itself sends nothing anywhere.
* Run a server, require you to sign in, or send telemetry.
* Read hidden reasoning or tool calls. Capture takes the text of what you said and the visible replies, and nothing
  else.
* Guarantee that a captured conversation is complete. It depends on what each client writes to disk, and Cursor and
  OpenCode may change their formats without notice.
* Replace your own judgement about what is worth recording. Captured turns are searchable but rank below notes written
  on purpose.

## Privacy

Everything stays under `~/.liaison/` (or `LIAISON_HOME`). Liaison itself sends nothing anywhere and makes no network
calls of its own.

What a client reads through Liaison's tools (the brief, search results, and excerpts of conversations captured from your
other clients) becomes part of that client's conversation. It is sent to that client's model provider like anything else
you type, including text that was captured from a different vendor's client.

Liaison does not record the name of your computer. Entries written by earlier versions may still carry it in a
conversation entry; it is never shown in briefs, search results, conversation lists or `liaison export`.

What capture reads, per client:

| Client | What is read | What is kept |
|---|---|---|
| Claude Code | Session transcripts in `~/.claude/projects/` | The text of your messages and the assistant's visible replies |
| Codex | Rollouts in `~/.codex/sessions/`, and the thread names in `session_index.jsonl` | The same |
| Cursor | The `bubbleId:` and `composerData:` rows of `cursorDiskKV` and the `composerHeaders` table in `state.vscdb`, plus each workspace's `workspace.json` and `composer.composerData` entry (to find the project folder), read-only | The same |
| OpenCode | The `session_v2` and `session_message` tables of `opencode.db`, read-only; no other table is selected | The same |

Not kept: hidden reasoning, tool calls and tool results, and instruction files the client injects itself. The client
databases are never written to. Anything you type into a chat is kept, including anything sensitive, so exclude
projects you do not want recorded.

Turn capture off or narrow it:

```bash
liaison capture --exclude my-project     # never capture this project (undo with --include)
liaison capture --excluded               # list excluded projects
liaison capture --skip-agent codex       # never capture sessions from this client (undo with --allow-agent)
liaison capture --skipped-agents         # list skipped clients
liaison setup --remove --apply           # unregister the server, remove the hook and the scheduled scan
export LIAISON_AUTOSAVE=off              # stop session checkpoints and end-of-session entries
```

`liaison setup --remove` never touches `~/.liaison/`. To delete data, delete the files. One project is one directory:

```bash
rm -rf ~/.liaison/<project>      # one project
rm -rf ~/.liaison                # everything
```

Nothing in Liaison deletes entries itself. A correction supersedes the old entry and leaves it in the log.

## Configuration

All optional. Set them per client in that client's MCP config, so each client is attributed correctly.

| Variable | Default | What it does |
|---|---|---|
| `LIAISON_AGENT` | unset | Which client this is (`claude-code`, `codex`, ...). Makes a brief say "a previous session in codex built this". |
| `LIAISON_WORKSPACE` | resolved from the launch directory | Pin the project. Use it when a project spans several directories, two projects share a directory name, or a client starts in your home directory. |
| `LIAISON_HOME` | `~/.liaison` | Where stores live. |
| `LIAISON_AUTOSAVE` | `on` | `off` disables session checkpointing and the automatic end-of-session entry. |
| `LIAISON_AUTOSAVE_INTERVAL` | `30` | Seconds between checkpoints. Floored at 5. |
| `LIAISON_STALE_DAYS` | `90` | After this many days an entry is flagged as worth re-confirming. `review_days` on `liaison_note` overrides it per entry. |
| `LIAISON_DEDUPE_SECONDS` | `600` | A note with the same kind, title and body inside this window counts as a retry and is not written twice. `0` disables it. |
| `LIAISON_AUTHOR`, `LIAISON_MODEL`, `LIAISON_SESSION` | inferred | Override the recorded provenance. |
| `LIAISON_NO_PLUGINS` | unset | `1` loads no plugins. |
| `LIAISON_PLUGINS_DISABLE` | unset | Comma-separated plugin names to skip. |
| `LIAISON_PLUGIN_TIMEOUT` | `5` | Seconds a plugin event handler may run. |
| `CLAUDE_CONFIG_DIR`, `CODEX_HOME` | `~/.claude`, `~/.codex` | Where capture and `liaison setup` look for those clients. |
| `GROK_HOME` | `~/.grok` | Where `liaison setup` and `liaison doctor` look for Grok Build. |
| `CURSOR_USER_DIR`, `OPENCODE_DATA_DIR` | platform default | Where capture looks for the Cursor and OpenCode databases. |

## Command line

```
liaison status [--json]         what is in this project's store
liaison doctor [--json]         check the install and client registrations; run this first
liaison brief                   print the handoff brief for pasting anywhere
liaison search "query"          search the store
liaison note KIND "title"       record one entry (decision, fact, state, question, artifact)
liaison setup [--apply|--remove] connect your clients and switch on capture
liaison capture [--all]         save new conversation turns from the clients
liaison import EXPORT           bring in a ChatGPT or claude.ai data export
liaison review                  list entries past their review date
liaison export                  dump the whole store as Markdown
liaison projects                name projects, link aliases, pin directories, merge stranded stores
liaison report                  usage and hygiene numbers, including silent failures
liaison plugins                 list installed plugins and what happened to them
```

`--workspace NAME` before any command picks a project explicitly. `liaison <command> --help` lists every flag.

When one project lives under several directories, such as a git worktree, a renamed checkout or a second clone,
resolution tries these in order and the first match wins: `LIAISON_WORKSPACE`; a folder pinned with
`liaison projects path FOLDER WORKSPACE`; a `.liaison/workspace` file naming the project; for a linked git worktree, the
repository it belongs to; the nearest project marker's directory name. `liaison projects link ALIAS WORKSPACE` makes two
names mean the same project: whichever of these finds `ALIAS`, `--workspace` included, new notes go to `WORKSPACE`, and
excluding either name from capture excludes both. If you later link them the other way round, the newer link wins.
`projects path` saves the folder's full path, so `.` means the folder you are in when you run it.

## Plugins

Liaison can be extended by separate Python packages that add commands, MCP tools and event handlers. With none
installed, nothing changes. See [docs/plugins.md](https://github.com/tinotech-co-za/liaison/blob/main/docs/plugins.md).

## More

* [SETUP.md](https://github.com/tinotech-co-za/liaison/blob/main/SETUP.md): client by client setup, manual configuration, troubleshooting, uninstall.
* [docs/architecture.md](https://github.com/tinotech-co-za/liaison/blob/main/docs/architecture.md): how the store, server, capture and brief fit together.
* [CONTRIBUTING.md](https://github.com/tinotech-co-za/liaison/blob/main/CONTRIBUTING.md), [SECURITY.md](https://github.com/tinotech-co-za/liaison/blob/main/SECURITY.md), [CHANGELOG.md](https://github.com/tinotech-co-za/liaison/blob/main/CHANGELOG.md).

## License

Apache License 2.0. See [LICENSE](https://github.com/tinotech-co-za/liaison/blob/main/LICENSE) and [NOTICE](https://github.com/tinotech-co-za/liaison/blob/main/NOTICE).
