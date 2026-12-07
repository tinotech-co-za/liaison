# Installing Liaison (instructions for an AI agent)

You are an AI coding agent and the user has asked you to set up Liaison for them. Liaison keeps a project's working
context (decisions, open questions, state) in a local store so a different AI client can pick the work up without a
recap. It runs entirely on this machine. Follow the steps in order, run the commands yourself, and report what you
did at the end in plain language. Do not skip the checks.

Rules:

* Only change what these steps change: install the `liaison-sync` package, and let `liaison setup` edit the AI
  clients' own MCP configuration (it backs up each file first). Do not edit anything else.
* Do not use `sudo` or change the system Python unless the user says yes. If a step needs it, ask first.
* Never print or ask for API keys. Liaison needs none.
* If a command fails, read the error, fix the cause if it is in scope, and otherwise stop and tell the user exactly
  what failed and what you tried. Do not paper over a failure.

## 1. Check the machine

Run these and note the answers:

```bash
python3 --version        # Windows: python --version. Needs 3.10 or newer.
pipx --version           # optional
uv --version             # optional
liaison --version        # if it prints 0.3 or newer, Liaison is already installed; skip to step 3
```

Also note which AI clients are installed (`claude`, `codex`, `opencode`, Cursor, Gemini CLI) and which one you are.

## 2. Install the package

The package is `liaison-sync` on PyPI (it provides the `liaison` and `liaison-mcp` commands). Prefer, in this order:

1. `pipx install liaison-sync` if `pipx` exists.
2. `uv tool install liaison-sync` if `uv` exists.
3. Otherwise a virtual environment: `python3 -m venv ~/.venvs/liaison && ~/.venvs/liaison/bin/pip install liaison-sync`
   (Windows: `python -m venv %USERPROFILE%\.venvs\liaison` and `%USERPROFILE%\.venvs\liaison\Scripts\pip install liaison-sync`).
   Then make sure the venv's `bin` (Windows: `Scripts`) directory is on `PATH`, or use absolute paths below.

On Debian and Ubuntu a bare `pip install` is refused by the system Python (PEP 668), and `python3-venv` or `pipx` may
need `sudo apt install`. Ask the user before running `sudo`. If `pipx` was just installed, run `pipx ensurepath` and
use a new shell or the absolute path `~/.local/bin/liaison`.

Check it worked: `liaison --version` (or the absolute path) prints a version.

## 3. Connect the clients

```bash
liaison setup            # dry run: prints the plan, changes nothing
```

Show the plan to the user. It lists the clients it found, and for each one the change it would make. If the plan
contains anything other than registering the `liaison-mcp` MCP server, a capture hook for Claude Code and a periodic
background capture, stop and ask the user. Otherwise apply it:

```bash
liaison setup --apply    # backs up each file it edits first
liaison doctor           # must end with "OK"; if it warns about a virtualenv, use the absolute path it prints
```

`liaison setup` handles Claude Code, Codex and OpenCode. For Cursor and Gemini CLI, add the MCP server by hand
following https://github.com/tinotech-co-za/liaison/blob/main/SETUP.md (Cursor: `~/.cursor/mcp.json`; Gemini CLI:
`~/.gemini/settings.json`, key `mcpServers`, command `liaison-mcp`, env `LIAISON_AGENT` set to the client's name).
Only do this for clients the user actually has, and show them the entry you added.

## 4. Verify

1. Run `liaison status`. It should print a workspace and a store line without errors.
2. If you can call MCP tools in this session already, call `liaison_status`. If the tools are not available yet, that
   is expected: the client has to be restarted to pick up the new MCP server.
3. Do not write test notes into the user's real projects. The MCP tools are checked after the restart in step 5:
   in the new session, the first call to `liaison_status` should answer without an error.

## 5. Tell the user what to do next

* **Restart** every AI client that was already open (the MCP server is only read at start). Say which ones.
* In a new session in any client, the first thing the assistant should do in a project is call `liaison_resume`. When
  the user hits a usage limit or wants to switch, they say "hand off" and the client calls `liaison_handoff`; the next
  client calls `liaison_resume` and continues.
* Where the data lives: `~/.liaison/<project>/` on this machine only. How to stop capture and delete data is in the
  Privacy section of https://github.com/tinotech-co-za/liaison#privacy .
* To undo the client changes: `liaison setup --remove --apply` (without `--apply` it only prints the plan; it never touches the stored data).

Finish with a short report: what you installed and how, which clients were connected, what you added to Cursor or
Gemini by hand (if anything), the `liaison doctor` result, and what the user must restart.
