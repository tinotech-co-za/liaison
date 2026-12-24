# Installing Liaison (instructions for an AI agent)

You are an AI coding agent and the user has asked you to set up Liaison for them. Liaison keeps a project's working
context (decisions, open questions, state) in a local store so a different AI client can pick the work up without a
recap. It runs entirely on this machine. Follow the steps in order, run the commands yourself, and report what you
did at the end in plain language. Do not skip the checks.

Rules:

* Only change what these steps change: install the `liaison-sync` package, and let `liaison setup` edit the AI
  clients' own MCP configuration (a config file that already exists is copied to a `.liaison-bak-<timestamp>` file
  before it is edited). Do not edit anything else.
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
liaison --version        # if it prints 0.3.5 or newer, Liaison is already installed; skip to step 3
```

Also note which AI clients are installed (`claude`, `codex`, `grok`, `opencode`, Cursor, Gemini CLI) and which one you are.

## 2. Install the package

The package is `liaison-sync` on PyPI (it provides the `liaison` and `liaison-mcp` commands). Prefer, in this order:

1. `pipx install liaison-sync` if `pipx` exists.
2. `uv tool install liaison-sync` if `uv` exists.
3. Otherwise a virtual environment (Linux and macOS):

   ```bash
   python3 -m venv ~/.venvs/liaison && ~/.venvs/liaison/bin/pip install liaison-sync
   export PATH="$HOME/.venvs/liaison/bin:$PATH"     # for this shell session; the commands below then work as written
   ```

   Windows (PowerShell):

   ```powershell
   python -m venv $env:USERPROFILE\.venvs\liaison
   & "$env:USERPROFILE\.venvs\liaison\Scripts\pip" install liaison-sync
   $env:PATH = "$env:USERPROFILE\.venvs\liaison\Scripts;$env:PATH"
   ```

   The `PATH` change lasts only for the current shell, which is enough to finish this guide. `liaison setup` writes
   the absolute path of `liaison-mcp` into the client configuration, so the clients do not need the `PATH` change.

On Debian and Ubuntu a bare `pip install` is refused by the system Python (PEP 668), and `python3-venv` or `pipx` may
need `sudo apt install`. Ask the user before running `sudo`. `pipx` and `uv tool` put the command in `~/.local/bin`,
which may not be on `PATH` yet. `pipx ensurepath` only takes effect in a new shell, so for this session run
`export PATH="$HOME/.local/bin:$PATH"` (or call `~/.local/bin/liaison` in place of `liaison` below) and tell the user
to open a new terminal later.

Check it worked: `liaison --version` (or the absolute path) prints a version.

## 3. Connect the clients

```bash
liaison setup            # dry run: prints the plan, changes nothing
```

Show the plan to the user. It lists the clients it found, and for each one the change it would make. If the plan
contains anything other than registering the `liaison-mcp` MCP server, a capture hook for Claude Code and a periodic
background capture, stop and ask the user. Otherwise apply it:

```bash
liaison setup --apply    # edits the client configuration; existing files are backed up first
```

Read the `--apply` output line by line, one line per step:

* `[x]` means the step was done (or was already done).
* `[~]` or `[!]` means the step did **not** happen. Do not assume success. Typical causes: `[~]` on the scheduled
  scan when the machine has no `systemctl`. Setup suggests a crontab line if `crontab` is available, or a manual
  capture command otherwise. `[!]` can appear when a client command or config folder is missing (`claude` or
  `opencode` is missing from `PATH`, there is no `~/.codex`, or neither `grok` nor `~/.grok` is found). A failed step
  shows the error beneath it.
* A `[!]` for a client that is simply not installed is not an error. Report it as "client not installed, skipped".
* For any other `[~]` or `[!]` line, try the fix in scope. If a step still cannot be applied, leave it.

In the final report list every step that was not applied and why, in plain words, so the user knows exactly what is
and is not set up (for example "the background scan was not installed: no systemd and no crontab here").

Then run the health check from **inside a project directory**, meaning any folder with a project marker such as
`.git`, `pyproject.toml` or `package.json` (use the user's project, or the folder you were started in if it is one):

```bash
cd /path/to/a/project    # any folder that has .git, pyproject.toml, package.json or similar
liaison doctor           # must end with "OK"; if it warns about a virtualenv, use the absolute path it prints
```

`liaison doctor` also reports which project it thinks you are in. Run from a home directory or another folder with no
project marker, it exits 1 with "workspace could not be resolved from the current directory". That is expected there
and is **not** an install failure: change into a project folder and run it again, and do not report a failure unless
it still does not end with "OK" there.

`liaison setup` handles Claude Code, Codex, Grok Build and OpenCode. For Cursor and Gemini CLI, add the MCP server by hand
following https://github.com/tinotech-co-za/liaison/blob/main/SETUP.md (Cursor: `~/.cursor/mcp.json`; Gemini CLI:
`~/.gemini/settings.json`, key `mcpServers`, command `liaison-mcp`, env `LIAISON_AGENT` set to the client's name).
Only do this for clients the user actually has, and show them the entry you added.

## 4. Verify

1. Run `liaison status` from inside a project directory. It should print a workspace and a store line without errors.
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

Finish with a short report: what you installed and how, which clients were connected, every setup step that was not
applied and why (including clients reported as not installed), what you added to Cursor or
Gemini by hand (if anything), the `liaison doctor` result, and what the user must restart.
