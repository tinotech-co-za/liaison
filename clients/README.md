# Connecting clients

**Run `liaison doctor` first.** It checks the two things that break silently:
which MCP SDK major you have, and whether `liaison-mcp` is somewhere your
clients can actually see. It also lists which clients have Liaison registered, and in which file.

**If you installed into a virtualenv, use the absolute path in every config
below**, not the bare `liaison-mcp`. Clients launch the server as a subprocess
and a GUI-launched one does not inherit your shell's activated venv, so a bare
name resolves to nothing and the server "just doesn't start". `which liaison-mcp`
gives you the path to paste.

All of these clients speak MCP over stdio, so the command is the same everywhere.
The only per-client difference is where the config file lives and what the JSON
key is called.

Set `LIAISON_AGENT` per client. It is what makes a brief say *"a previous
session in codex built this"* instead of *"unknown client"*, and it is how you
will later tell which provider's model produced which decision.

The workspace resolves on its own: the server walks up from the directory the
client was launched in to the nearest project marker (`.git`, `pyproject.toml`,
`package.json`, `CLAUDE.md`, ...), so launching from a subdirectory still lands
in the project's store. Set `LIAISON_WORKSPACE` only when that is not what you
want -- one project spanning several directories, two projects sharing a
directory name, or a client that starts in `$HOME` and so has nothing to
resolve from. `liaison doctor` prints what it resolved and how.

Autosave is on by default: the session is checkpointed as it runs and closed
out even if the client dies without calling `liaison_handoff`. `LIAISON_AUTOSAVE=off`
turns it off, `LIAISON_AUTOSAVE_INTERVAL` (seconds, default 30, minimum 5) retimes it.

---

## Claude Code

```bash
claude mcp add liaison --scope user \
  --env LIAISON_AGENT=claude-code \
  -- "$(which liaison-mcp)"
```

**`--scope user` is not optional.** The default scope is `local`, which writes
the server into `~/.claude.json` under the one project directory you ran the
command in -- so the tools exist there and nowhere else. Liaison is only useful
if it is present in every project you work in. Check with `claude mcp list`.

Note that Claude Code CLI config is separate from the Claude desktop app's
Connectors and from claude.ai -- adding the server here does not add it there.

Or in `.mcp.json` at the project root (checked in, so it travels with the repository):

```json
{
  "mcpServers": {
    "liaison": {
      "command": "liaison-mcp",
      "env": { "LIAISON_AGENT": "claude-code" }
    }
  }
}
```

## Codex CLI

`~/.codex/config.toml`:

```toml
[mcp_servers.liaison]
command = "liaison-mcp"
env = { LIAISON_AGENT = "codex" }
```

## Grok Build

`~/.grok/config.toml`, or `$GROK_HOME/config.toml` if you set `GROK_HOME`:

```toml
[mcp_servers.liaison]
command = "liaison-mcp"
env = { LIAISON_AGENT = "grok" }
```

Add this entry even if Liaison is already set up for Claude Code, because Grok also loads Claude Code's MCP servers and
would otherwise label its notes as Claude Code's. This registers the MCP tools only; Grok transcripts are not captured
yet.

## Cursor

`.cursor/mcp.json` in the project, or `~/.cursor/mcp.json` globally:

```json
{
  "mcpServers": {
    "liaison": {
      "command": "liaison-mcp",
      "env": { "LIAISON_AGENT": "cursor" }
    }
  }
}
```

## Gemini CLI

`~/.gemini/settings.json`:

```json
{
  "mcpServers": {
    "liaison": {
      "command": "liaison-mcp",
      "env": { "LIAISON_AGENT": "gemini-cli" }
    }
  }
}
```

---

## No MCP? (web UI, phone, a client you are locked out of)

```bash
liaison brief | pbcopy    # macOS
liaison brief | xclip -sel clip
```

Paste it as your first message. Same brief, one manual step. This path matters
more than it looks: the moment you are actually out of quota you may not be
able to open the client that has the MCP server attached.
