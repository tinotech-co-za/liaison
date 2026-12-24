# Setting up Liaison

Follow this top to bottom. Each step has a check, so you know it worked before you move on. It covers macOS, Linux and
Windows; where they differ, the difference is noted.

## 1. Install

Supported Python: 3.10 or newer; we test the oldest and the newest stable on every change, and every stable version in between.

Install into an isolated environment so it never collides with anything else:

```bash
pipx install liaison-sync        # or: uv tool install liaison-sync
```

Plain `pip install liaison-sync` also works. If you use it inside a virtual environment, read the note about absolute
paths in section 3.

The package installs two commands: `liaison` (the command line) and `liaison-mcp` (the MCP server your clients launch).

**Check:**

```bash
liaison --version
liaison doctor
```

`liaison doctor` prints your Python version, the MCP SDK version, where `liaison-mcp` lives, which project it thinks
you are in, whether autosave is on and which clients have Liaison registered. It exits non-zero and says what is wrong
if anything is. Run it before blaming a client for anything. For scripts, `liaison doctor --json` prints the same facts
as one JSON object.

If you get `liaison: command not found`, the folder that holds the command is not on your PATH. For `pipx` that is
usually `~/.local/bin`; `pipx ensurepath` fixes it. Open a new terminal afterwards.

## 2. Connect your clients with one command

```bash
liaison setup            # shows the plan; changes nothing
liaison setup --apply    # makes the changes; config files that already exist are backed up first
```

The backup sits next to the file, with `.liaison-bak-` and the time in its name. This includes files that a client's
own command edits for setup, such as `~/.claude.json`.

For each client it finds, setup does one of these:

| Client | What `liaison setup --apply` does |
|---|---|
| Claude Code | Runs `claude mcp add liaison --scope user ...` with the absolute path to `liaison-mcp`, and adds a Stop hook to `~/.claude/settings.json` so every turn is captured |
| Codex | Appends an `[mcp_servers.liaison]` block to `~/.codex/config.toml` |
| Grok Build | Appends an `[mcp_servers.liaison]` block to `~/.grok/config.toml` (`$GROK_HOME/config.toml` if `GROK_HOME` is set) |
| OpenCode | Runs `opencode mcp add --global ...` |
| Cursor, Gemini CLI | Nothing; configure these by hand (section 3) |
| All of them | Installs a scheduled scan that runs `liaison capture --all` every two minutes: a launchd agent on macOS, a systemd user timer on Linux, or a scheduled task named `LiaisonCapture` on Windows. On Linux without systemd, it suggests a crontab line if `crontab` is available, or a manual capture command otherwise. |

It is safe to run again: a step that is already done reports "already done" instead of duplicating. It refuses to touch a
settings file that does not parse, and a step that fails does not stop the others. A client that is not installed is
listed as blocked and skipped.

Restart any client that was running. MCP servers are launched once, when a session starts, and nothing tells you that a
running client has not picked up new config.

The rest of this file is what setup does, for when you want to do it by hand or something goes wrong.

## 3. Client by client, by hand

All clients speak MCP over stdio, so the command is the same everywhere. Only the config file and the key name differ.

**Use the absolute path to `liaison-mcp`.** Clients launch the server as a subprocess. A client started from a desktop
launcher does not inherit your shell, so a bare `liaison-mcp` may resolve to nothing and the server simply appears not to
start. Find the path with `which liaison-mcp` (macOS, Linux) or `where liaison-mcp` (Windows). The snippets below use the
bare name for readability; replace it with the absolute path.

Set `LIAISON_AGENT` in every client's config. It is what makes a brief say "a previous session in codex built this"
instead of "unknown client".

You do not normally need `LIAISON_WORKSPACE`. The server walks up from the directory the client was launched in to the
nearest project marker (`.git`, `pyproject.toml`, `package.json`, `CLAUDE.md` and others). Set it only when that is not
what you want: one project spanning several directories, two projects with the same folder name, or a client that starts
in your home directory.

### Claude Code

```bash
claude mcp add liaison --scope user \
  --env LIAISON_AGENT=claude-code \
  -- "$(which liaison-mcp)"
```

`--scope user` is not optional. The default scope is `local`, which registers the server under the one directory you ran
the command in, so the tools exist there and nowhere else.

**Check:** `claude mcp list` shows `liaison` as connected.

Alternatively, put it in `.mcp.json` at the project root:

```json
{
  "mcpServers": {
    "liaison": {
      "command": "/absolute/path/to/liaison-mcp",
      "env": { "LIAISON_AGENT": "claude-code" }
    }
  }
}
```

The Stop hook for capture goes in `~/.claude/settings.json`. Merge it with what is already there rather than replacing
the file:

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/absolute/path/to/liaison capture --quiet",
            "async": true,
            "timeout": 30
          }
        ]
      }
    ]
  }
}
```

`async: true` matters: it means capture can never make you wait for a turn. If the settings file is not valid JSON,
Claude Code ignores every setting in it, so check it parses (`python -m json.tool ~/.claude/settings.json`).

### Codex

In `~/.codex/config.toml`:

```toml
[mcp_servers.liaison]
command = "/absolute/path/to/liaison-mcp"
env = { LIAISON_AGENT = "codex" }
```

Note the underscore: Codex uses `mcp_servers`, while Claude Code, Cursor and Gemini CLI use `mcpServers`. Codex has no
Stop hook that Liaison uses; its conversations are picked up by the scheduled scan.

### Grok Build

In `~/.grok/config.toml`, or `$GROK_HOME/config.toml` if you set `GROK_HOME`:

```toml
[mcp_servers.liaison]
command = "/absolute/path/to/liaison-mcp"
env = { LIAISON_AGENT = "grok" }
```

Add this entry even if Liaison is already set up for Claude Code. Grok also loads MCP servers from `~/.claude.json`,
`.cursor/mcp.json` and `.mcp.json`. Without its own entry, Grok can start Liaison with Claude Code's
`LIAISON_AGENT=claude-code`, and Grok's notes are then labelled as Claude Code's. A `config.toml` entry with the same
name wins over those files. A `[mcp_servers.liaison]` table in a project's `.grok/config.toml` replaces the user one.

`liaison setup` writes the file itself because `grok mcp add` documents no way to set an environment variable. If an
`[mcp_servers.liaison]` table is already there, setup leaves it as it is, so check that it sets `LIAISON_AGENT`.

Grok's notes and handoffs are written through the MCP tools. Automatic capture of Grok transcripts is not yet
supported. This was checked against the [Grok Build MCP docs](https://docs.grok.com/build/features/mcp-servers) and
[settings reference](https://docs.grok.com/build/settings/reference), not against a running `grok`.

**Check:** `grok inspect` lists each MCP server and the file it came from.

### Cursor

In `.cursor/mcp.json` in the project, or `~/.cursor/mcp.json` for every project:

```json
{
  "mcpServers": {
    "liaison": {
      "command": "/absolute/path/to/liaison-mcp",
      "env": { "LIAISON_AGENT": "cursor" }
    }
  }
}
```

Capture needs nothing more: the scheduled scan reads Cursor's local database (`state.vscdb`) read-only. Each
conversation is filed under the project folder it was opened in. A conversation with no recoverable folder goes to a
project called `cursor`, never to whichever project the scan happened to run from. The scan only looks at data touched
in the last 24 hours; to pull in older history once:

```bash
liaison capture --all --since-hours 9999
```

### OpenCode

```bash
opencode mcp add --global --env LIAISON_AGENT=opencode liaison -- "$(which liaison-mcp)"
```

This writes to OpenCode's global config. If you prefer to edit it, the entry in `~/.config/opencode/opencode.json` (or
`opencode.jsonc`) looks like this:

```json
{
  "mcp": {
    "servers": {
      "liaison": {
        "type": "local",
        "command": ["/absolute/path/to/liaison-mcp"],
        "environment": { "LIAISON_AGENT": "opencode" }
      }
    }
  }
}
```

That is the layout of OpenCode 2.x. Other major versions lay the file out differently, and `opencode mcp add` knows the
right layout for yours, so prefer it. Capture reads OpenCode's `opencode.db` read-only, selecting from two tables only.

### Gemini CLI

In `~/.gemini/settings.json`:

```json
{
  "mcpServers": {
    "liaison": {
      "command": "/absolute/path/to/liaison-mcp",
      "env": { "LIAISON_AGENT": "gemini-cli" }
    }
  }
}
```

Gemini CLI gets the six tools and can resume, note and hand off. Nothing is captured automatically from it.

### A client with no MCP

```bash
liaison brief | pbcopy                  # macOS
liaison brief | xclip -selection clip   # Linux
liaison brief | clip                    # Windows
```

Paste it as your first message into any chat window, including a web UI or a phone. This path matters more than it
looks: when you are actually out of quota you may not be able to open the client that has the server attached.

## 4. Automatic capture

If you ran `liaison setup --apply`, this is already on. There are two mechanisms, and they cover different gaps:

* **The Claude Code Stop hook** fires at the end of every turn and runs `liaison capture --quiet`.
* **The scheduled scan** runs `liaison capture --all` every two minutes. It covers every client that writes its
  conversation to disk, including ones with no hook at all.

Both are incremental and idempotent: a watermark per session means running capture a hundred times duplicates nothing.

On Linux without systemd, add a crontab line if `crontab` is available:

```
*/2 * * * * /absolute/path/to/liaison capture --all --quiet
```

If neither scheduler is available, run `liaison capture --all` whenever you want to scan for new conversations.

**Prove it works:**

```bash
liaison capture --all --since-hours 720
liaison capture --all --since-hours 720
liaison status
```

The first run scans every supported client on the machine and files what it has not seen. The second should find
nothing new. `liaison status` shows a `transcript:` count: those are conversation turns saved without anyone asking.

### ChatGPT and claude.ai

These keep your conversations on their servers, so there is nothing on disk to capture. Both offer a data export; request
one in the app's settings, then:

```bash
liaison import ~/Downloads/export.zip --into my-project --match "billing" --dry-run
liaison import ~/Downloads/export.zip --into my-project --match "billing"
```

* `--into` names the project. A chat has no folder to infer it from, and guessing would file one project's conversation
  under another. Without it, turns go to `chat-imports`.
* `--match` keeps only conversations whose title contains the text.
* `--dry-run` lists what would be imported and writes nothing.
* Re-running on a newer export adds only what is new.

This recovers history; it is not live capture.

## 5. Try the thing it is for

1. In one client, do some real work on a project. Have it record decisions as you go.
2. When you want to switch, tell it so. It calls `liaison_handoff` and gives you the brief.
3. Open another client in the same directory and ask it to call `liaison_resume`.

It should start knowing what you were doing. If the second client comes up empty, it is almost certainly looking at a
different project; see the first item in section 6.

You can also ask for a specific project or conversation: `liaison_resume` takes a `ref` (a project name, in any
capitalisation) and a `conversation` (a few words from a chat's title).

## 6. When it does not work

**"Nothing to resume", but you know you saved something.** This is not data loss. Liaison picks the project from the
directory the client started in. Run `liaison doctor` in that directory and read the `from` line, which says how the
project was resolved. Run `liaison status` from the right directory to confirm the entries are all still there. If the
client starts somewhere meaningless (your home directory, a desktop launcher), set `LIAISON_WORKSPACE` in its config, or
pin the directory with `liaison projects path FOLDER WORKSPACE`.

**Is my client wired up?** Run `liaison doctor` from the project directory and read the `mcp clients` list. It shows
whether each client has Liaison registered, in which file, and warns about a missing `LIAISON_AGENT` or a command path
that no longer exists. It reads config files only; it does not check that the client started the server.

**The client does not see the tools at all.** In order of likelihood: the client was not restarted after the config
changed; the config uses a bare `liaison-mcp` instead of an absolute path; or, with Claude Code, the server was
registered at the default `local` scope and exists in one directory only. `claude mcp list` shows what is registered.

**Capture is not capturing.** Run `liaison capture --all` by hand and read the output. If that works but the automatic
version does not, the hook or the scan is not firing:

* macOS: `launchctl list | grep liaison`
* Linux with systemd: `systemctl --user status liaison-capture.timer`
* Windows: `schtasks /Query /TN LiaisonCapture`
* Claude Code hook: check that `~/.claude/settings.json` parses and contains a Stop hook

A scan with nothing to do writes nothing, so anything in `~/.liaison/capture.log` (macOS) is a real save.

**One project's entries ended up under another name.** Two directories can name the same project. See "Command line" in
the README, and `liaison projects` to list stores and `liaison projects migrate` to plan a merge. Migration copies and
never deletes the source.

**A plugin is misbehaving.** `liaison --no-plugins <command>` or `LIAISON_NO_PLUGINS=1` runs without any plugin, and
`liaison plugins` says what happened to each one.

When you report a bug, include the output of `liaison doctor` and the client and version you used. Say whether context was
captured without you asking (`liaison status`, the `transcript:` count) and, if a handoff failed, what the second client
actually said: "nothing to resume" and "I cannot see the tools" are different bugs. Use the issue forms on GitHub.

## 7. Uninstall

Taking the plumbing out never touches your context:

```bash
liaison setup --remove            # shows the plan; changes nothing
liaison setup --remove --apply    # unregisters the server, removes the hook and the scheduled scan
```

It removes only Liaison's own entries, leaves your other hooks and settings alone and backs up each config file it
edits first.

OpenCode has no command to remove a server, so Liaison edits `opencode.json` or `opencode.jsonc` itself. If that file
has comments or trailing commas, rewriting it would lose them. Setup leaves it alone and asks you to delete the
`liaison` entry under `mcp` by hand. Then remove the program:

```bash
pipx uninstall liaison-sync       # or: uv tool uninstall liaison-sync, or: pip uninstall liaison-sync
```

Cursor and Gemini CLI entries added by hand are removed by deleting the `liaison` block from their config files.

Your context stays in `~/.liaison/` until you delete it yourself:

```bash
rm -rf ~/.liaison
```

## 8. Settings you may want

All optional; set them per client in that client's MCP config so each is attributed correctly. The full table is in the
README under "Configuration".
