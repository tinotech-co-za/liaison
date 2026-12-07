# Fresh install test report

**Result: PASS.** Started 2026-12-07T16:27:29Z, finished 2026-12-07T16:32:33Z.

Liaison was installed and exercised on clean containers that hold nothing of the developer's machine: no mounted home directory, no `LIAISON_*` variables, no prior configuration, and an ordinary non-root user. The only read-only mounts are the built packages and the test driver.

Tested artifact: `liaison-sync==0.3.0` from PyPI, version 0.3.0.


## Scenario matrix

| Scenario | `python:3.10-slim` | `python:3.12-slim` | `python:3.13-slim` | `ubuntu:24.04` |
|---|---|---|---|---|
| (a) Install from the built wheel: pip in a venv, pipx, uv tool | PASS | PASS | PASS | PASS |
| (b) Command line basics: --help, doctor, plugins, status | PASS | PASS | PASS | PASS |
| (c) liaison setup: dry run, apply, idempotence, clients that are absent, unknown names | PASS | PASS | PASS | PASS |
| (d) MCP server over stdio, all six tools, driven with the real mcp client | PASS | PASS | PASS | PASS |
| (e) End to end: capture a transcript, resume from a second client, survive a killed session | PASS | PASS | PASS | PASS |
| (f) Full pytest suite from the sdist, with an empty HOME | PASS (1 skipped) | PASS (1 skipped) | PASS (1 skipped) | PASS (1 skipped) |
| (g) Negative cases: bad input, read-only storage, corruption, concurrent writers, odd text | PASS | PASS | PASS | PASS |

## What was tested

* **(a)** Install from the built wheel: pip in a venv, pipx, uv tool.
* **(b)** Command line basics: --help, doctor, plugins, status.
* **(c)** liaison setup: dry run, apply, idempotence, clients that are absent, unknown names.
* **(d)** MCP server over stdio, all six tools, driven with the real mcp client.
* **(e)** End to end: capture a transcript, resume from a second client, survive a killed session.
* **(f)** Full pytest suite from the sdist, with an empty HOME.
* **(g)** Negative cases: bad input, read-only storage, corruption, concurrent writers, odd text.

README commands exercised as written (the wheel's path stands in for the package name): `pipx install liaison-sync`, `uv tool install liaison-sync`, `pip install liaison-sync`, `liaison setup --apply`, `liaison doctor`.

## Environments

| Image | Digest | Python | OS | liaison-sync | mcp | pydantic | pipx | uv |
|---|---|---|---|---|---|---|---|---|
| `python:3.10-slim` | `sha256:6ff506466f8b...` | 3.10.22 | Debian GNU/Linux 13 (trixie) | 0.3.0 | 2.3.0 | 2.14.4 | 1.17.12 | 0.13.13 |
| `python:3.12-slim` | `sha256:5b5fe805d367...` | 3.12.16 | Debian GNU/Linux 13 (trixie) | 0.3.0 | 2.3.0 | 2.14.4 | 1.19.3 | 0.13.13 |
| `python:3.13-slim` | `sha256:168d3a5d10f2...` | 3.13.18 | Debian GNU/Linux 13 (trixie) | 0.3.0 | 2.3.0 | 2.14.4 | 1.19.3 | 0.13.13 |
| `ubuntu:24.04` | `sha256:168a88cc61bd...` | 3.12.3 | Ubuntu 24.04.5 LTS | 0.3.0 | 2.3.0 | 2.14.4 | 1.19.3 | 0.13.13 |

Full digests:

* `python:3.10-slim`: `python@sha256:6ff506466f8b1e981719b468cc0023b8ef000b983cdec0eafe119d01f379e31d`
* `python:3.12-slim`: `python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016`
* `python:3.13-slim`: `python@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7`
* `ubuntu:24.04`: `ubuntu@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391`

## Skipped

* `python:3.10-slim`, scenario (f), 13 tests that pytest skips on its own: could not import 'tomllib': No module named 'tomllib'; git is not available
* `python:3.12-slim`, scenario (f), 12 tests that pytest skips on its own: git is not available
* `python:3.13-slim`, scenario (f), 12 tests that pytest skips on its own: git is not available
* `ubuntu:24.04`, scenario (f), 12 tests that pytest skips on its own: git is not available

## Failures

None.

## Observations

* (e) The unfocused brief of a project whose only history is a captured conversation lists that conversation and points at it; the decisions themselves arrive through `conversation=`, a `focus`, or a search, not in the brief's Decisions section (that section holds notes written on purpose). Seen on every image.
* (g) Damaged lines in the log are skipped silently: neither `liaison doctor` nor `liaison report` says so. Seen on every image.
* (g) A tool call whose JSON holds a lone surrogate escape (\ud83d) gets no reply: the mcp SDK cannot parse the message and drops it, so that client waits until its own timeout. Nothing is written. Seen on every image.
* (a) On this image a reader who runs only `pip install liaison-sync` is stopped by the system Python; the venv, pipx and uv flows work. Seen on `ubuntu:24.04`.

## What this report does not cover

Windows and macOS cannot be run on this machine, because containers always run on the Linux kernel of their host. Those platforms are covered by the CI matrix only (the test and smoke jobs in `.github/workflows/ci.yml` run on `windows-latest` and `macos-latest`). Real Claude Code, Codex, Cursor and OpenCode installations were not used: their configuration directories and transcripts are fixtures, and the `claude` and `opencode` commands in scenario (c) are stubs that record their arguments.

## Artifact comparison

The files PyPI serves for `liaison-sync` 0.3.0 match the assets of the GitHub release `v0.3.0` byte for byte. Sizes and digests were read from the PyPI JSON API (`https://pypi.org/pypi/liaison-sync/0.3.0/json`), the release assets were fetched with `gh release download v0.3.0`, and both sets were compared with `sha256sum` and `cmp`.

| File | Bytes | SHA-256 |
|---|---|---|
| `liaison_sync-0.3.0-py3-none-any.whl` | 99245 | `0516b08e13d85b3d61a850669e5f7ddc7c1aa3dc8c51dff4a5437cdd3bd53d61` |
| `liaison_sync-0.3.0.tar.gz` | 210162 | `f23f2483d67aff855b762364711bac1a7969a8e72ffba1b3961e138a25f42614` |

## Note on the first run

A first run, started 90 seconds after the upload, failed on two images because PyPI's package index had not propagated yet. The immediate rerun passed on all four images, and this report is that rerun.

## Details per image

### `python:3.10-slim`

Container exit code 0, 304 s wall clock. Raw log: `logs/python-3.10-slim.txt`.

| Scenario | Result | Checks passed | Failed | Skipped | Duration |
|---|---|---|---|---|---|
| (a) | PASS | 22 | 0 | 0 | 124.2 s |
| (b) | PASS | 15 | 0 | 0 | 8.8 s |
| (c) | PASS | 24 | 0 | 0 | 13.0 s |
| (d) | PASS | 27 | 0 | 0 | 3.7 s |
| (e) | PASS | 32 | 0 | 0 | 21.7 s |
| (f) | PASS | 6 | 0 | 1 | 75.6 s |
| (g) | PASS | 61 | 0 | 0 | 50.4 s |

<details><summary>(a) Install from the built wheel: pip in a venv, pipx, uv tool: 23 checks</summary>

* ok, no LIAISON_* variable in the container
* ok, running as an ordinary user, not root
* ok, no prior liaison or client configuration in the home directory
* ok, python -m venv creates an environment
* ok, pip install of the package into the venv succeeds
* ok, installed liaison-sync version matches the artifact
* info, dependency versions: mcp 2.3.0, pydantic 2.14.4, pip 23.0.1
* ok, `liaison --version` prints the installed version
* ok, both console scripts were installed
* ok, venv: liaison-mcp exits cleanly when its client goes away
* ok, bare `pip install` (user site) installs a working `liaison`
* ok, pipx is installed (python -m pip install --user)
* ok, pipx install succeeds
* ok, pipx list shows the package
* ok, pipx: `liaison --version` works
* ok, pipx: `liaison doctor` passes
* ok, pipx: liaison-mcp exits cleanly when its client goes away
* ok, uv is installed (python -m pip install --user)
* ok, uv tool install succeeds
* ok, uv tool list shows the package
* ok, uv: `liaison --version` works
* ok, uv: `liaison doctor` passes
* ok, uv: liaison-mcp exits cleanly when its client goes away

</details>

<details><summary>(b) Command line basics: --help, doctor, plugins, status: 15 checks</summary>

* ok, `liaison --help` exits 0 and lists the commands
* ok, `liaison doctor` on a pristine box exits 0
* ok, doctor output mentions `python`
* ok, doctor output mentions `mcp sdk`
* ok, doctor output mentions `liaison-mcp`
* ok, doctor output mentions `workspace   demo-app`
* ok, doctor output mentions `plugins     none installed`
* ok, doctor output mentions `OK --`
* ok, doctor reports no problems
* ok, doctor started in the home directory exits 1 and says why
* ok, doctor without the venv on PATH exits 1 and says liaison-mcp is not on PATH
* ok, `liaison plugins` exits 0 and reports none installed
* ok, `liaison status` exits 0 and shows an empty store for this project
* ok, read-only commands did not create ~/.liaison
* ok, no command printed a traceback

</details>

<details><summary>(c) liaison setup: dry run, apply, idempotence, clients that are absent, unknown names: 25 checks</summary>

* ok, `liaison setup` (dry run) exits 0 and says nothing was changed
* ok, dry run left both client files byte for byte unchanged
* ok, dry run lists the Codex step against the fake CODEX_HOME
* ok, clients that are not installed are named, not hidden
* ok, `liaison setup --apply` exits 0
* ok, settings.json is still valid JSON after apply
* ok, the capture hook was added and points at an absolute path
* ok, the user's own hook and settings survived
* ok, config.toml is still valid TOML after apply
* ok, Codex registration carries an absolute command and LIAISON_AGENT
* ok, the user's own Codex settings survived
* ok, each modified file was backed up first
* ok, a second `--apply` exits 0
* ok, a second `--apply` changes nothing
* ok, a second `--apply` reports the steps as already done
* ok, no new backups were made by the second apply
* ok, `liaison setup --remove --apply` exits 0
* ok, removal took only liaison's entries out
* ok, an empty CODEX_HOME gets a valid config.toml
* ok, a client that is not installed gives a clear message, exit 0, and no directory is invented
* ok, a malformed settings.json is refused with a clear message and left untouched
* ok, with `claude` and `opencode` present, setup calls their own `mcp add` with absolute paths
* info, stub clients: claude and opencode were small shell scripts that only record their arguments; no real client ran
* ok, `setup nosuchclient` exits 2 with a usage message and no traceback
* ok, `setup --client nosuchclient` exits 2 with a usage message and no traceback

</details>

<details><summary>(d) MCP server over stdio, all six tools, driven with the real mcp client: 27 checks</summary>

* ok, initialize succeeds and the server names itself `liaison`
* ok, the server hands the client its usage instructions
* ok, exactly the six tools are listed
* ok, every tool has a description and an input schema
* ok, the `resume` prompt is offered
* ok, the liaison://conversations resource is offered
* ok, liaison_note records a decision
* ok, liaison_note records an open question
* ok, the same note sent twice is recognised as a retry, not written twice
* ok, an invalid kind is refused with the list of valid ones
* ok, liaison_resume returns a brief with the decision and the open question
* ok, liaison_search finds the note by its words (BM25)
* ok, liaison_search matches words in the body
* ok, a search with no match says so without an error
* ok, liaison_supersede replaces the decision
* ok, superseding an unknown id is a clear message
* ok, a question can be resolved with liaison_supersede
* ok, the superseded decision is no longer live
* ok, the old entry still exists in the log (nothing is deleted)
* ok, search ranks the replacement above the old entry and marks the old one as history
* ok, liaison_handoff returns a brief that carries the current decision and the open question
* ok, the brief leaves out the superseded decision and the resolved question
* ok, the brief carries the handoff note and a line to paste into another client
* ok, liaison_status reports the workspace, counts and clients
* ok, after the session every log line is valid JSON
* ok, every entry has a readable Markdown copy
* ok, the session ended cleanly: no checkpoint is left behind

</details>

<details><summary>(e) End to end: capture a transcript, resume from a second client, survive a killed session: 35 checks</summary>

* ok, the Stop hook path (`liaison capture` with the event on stdin) exits 0
* ok, five visible turns were captured from the Claude Code transcript
* ok, scaffolding, hidden reasoning, tool results and side chains were not stored
* ok, the conversation is recorded under the title the client gave it
* ok, the capture landed in the project the conversation ran in
* ok, `liaison capture --all` picks up the Codex rollout too
* ok, capturing again is idempotent: nothing is written twice
* ok, the second client resumes in the right project without being told which
* ok, the brief lists the captured conversation by its title
* ok, resuming that conversation carries its decisions
* ok, resuming that conversation carries its open question and what was said about it
* info, conversation id in the brief: 81d05d3c
* info, observation: The unfocused brief of a project whose only history is a captured conversation lists that conversation and points at it; the decisions themselves arrive thro...
* ok, a handoff with a focus brings in the transcript's decision and open question
* ok, search also reaches the Codex conversation
* info, brief excerpt: **Workspace `invoice-app`** -- resolved from the project directory this client was launched in. Do not ask the user which project this is. # Liaison handoff ...
* ok, SIGKILL: the note was written before the kill
* ok, SIGKILL: a checkpoint exists as soon as the session did something
* ok, SIGKILL: the 5 second interval refreshed the checkpoint while the session was idle
* ok, SIGKILL: the server process is gone
* ok, SIGKILL: the note is in the store
* ok, SIGKILL: no end-of-session entry was written (the process could not)
* ok, SIGKILL: the autosave checkpoint is left on disk for the next session
* ok, SIGKILL: `liaison doctor` reports the orphaned checkpoint
* ok, SIGKILL: the next session's resume shows the work of the killed one
* ok, SIGKILL: resume adopted the orphaned session and said so
* ok, SIGKILL: the recovered record is in the log and the checkpoint is gone
* ok, SIGTERM: the note was written before the kill
* ok, SIGTERM: a checkpoint exists as soon as the session did something
* ok, SIGTERM: the server process is gone
* ok, SIGTERM: the note is in the store
* ok, SIGTERM: the server wrote its own end-of-session entry before dying
* ok, SIGTERM: the checkpoint was removed
* ok, SIGTERM: the next session's resume shows the work of the killed one
* ok, SIGTERM: the brief names how the last session ended

</details>

<details><summary>(f) Full pytest suite from the sdist, with an empty HOME: 9 checks</summary>

* ok, the sdist unpacks to one source directory with tests
* ok, a fresh venv for the test run
* ok, `pip install .[dev]` from the unpacked sdist builds and installs
* info, test environment: liaison-sync 0.3.0, mcp 2.3.0, pydantic 2.14.4
* ok, pytest exits 0 on the whole suite
* ok, the suite actually ran tests
* info, pytest summary: 321 passed, 13 skipped, 16 subtests passed in 22.14s
* SKIPPED, 13 tests that pytest skips on its own: could not import 'tomllib': No module named 'tomllib'; git is not available
* ok, pytest left nothing in the empty HOME except what it was given

</details>

<details><summary>(g) Negative cases: bad input, read-only storage, corruption, concurrent writers, odd text: 64 checks</summary>

* ok, `frobnicate` exits 2 with a usage message and no traceback
* ok, `note rumour title` exits 2 with a usage message and no traceback
* ok, `note` exits 2 with a usage message and no traceback
* ok, `search` exits 2 with a usage message and no traceback
* ok, `capture --since-hours soon` exits 2 with a usage message and no traceback
* ok, capture of a transcript that does not exist is a calm no-op
* ok, none of that created a store
* ok, a read-only LIAISON_HOME makes `liaison note` fail with a one line error and exit 1
* ok, `status` still works against a read-only store
* ok, `brief` still works against a read-only store
* ok, `search` still works against a read-only store
* ok, `doctor` still works against a read-only store
* ok, nothing was written into the read-only directory
* ok, a read-only HOME fails the same way, once, clearly
* ok, `liaison status` works with a read-only HOME
* ok, a LIAISON_HOME that is a file fails clearly with exit 1
* ok, over MCP a write to a read-only store is reported to the client as an error
* ok, the server stays up and answers the next call
* ok, the store skips damaged lines and still reports its 3 good entries
* ok, `brief` works around damaged lines
* ok, `search` works around damaged lines
* ok, `export` works around damaged lines
* ok, `report` works around damaged lines
* ok, `doctor` works around damaged lines
* info, does the install check mention damaged lines?: Damaged lines in the log are skipped silently: neither `liaison doctor` nor `liaison report` says so.
* ok, new notes can still be written after the damage
* ok, and the new note is found
* ok, the good lines before the damage were not rewritten
* ok, a note written right after a half-written last line is not lost
* ok, 6 writer processes (50 notes each, bodies up to 9000 characters) all finished
* ok, every line of the log is valid JSON, and the log ends with a newline
* ok, all 300 notes are present exactly once
* ok, the ids are all distinct
* ok, every note has its Markdown copy
* ok, the CLI reads the busy log without trouble
* ok, `liaison brief` on an empty store explains itself and exits 0
* ok, `liaison search` on an empty store says `no results` and exits 1
* ok, `review` and `export` on an empty store do not fail
* ok, liaison_resume on an empty store says it is empty and how to start
* ok, resuming a project that does not exist is a message, not an error
* ok, liaison_search on an empty store does not fail
* ok, a session that only resumed an empty store wrote session markers and no notes
* ok, a note of 2,170,022 characters is accepted
* info, time to store the long note: 0.2s
* ok, the brief stays bounded (4,354 characters, ceiling 24,000)
* ok, search still answers, and its result is bounded
* ok, the whole body is on disk in the log
* ok, a note with unicode, control characters and a NUL byte is stored
* ok, and it can be found again, intact
* ok, the server is still answering after the odd text
* ok, a hand-written client can initialize
* info, observation: A tool call whose JSON holds a lone surrogate escape (\ud83d) gets no reply: the mcp SDK cannot parse the message and drops it, so that client waits until it...
* ok, the server stays up and answers the next call
* ok, the log is still valid UTF-8 after that
* ok, argument bytes that are not UTF-8 are stored as replacement characters, exit 0
* ok, the log is still valid UTF-8 after that
* ok, no lone surrogate was written (it became U+FFFD)
* ok, a 100,000 character body through the command line is stored
* ok, printing unicode to an ASCII-only stream degrades instead of crashing
* ok, a transcript turn containing a lone surrogate is captured with U+FFFD
* ok, `liaison capture --all` with no client installed exits 0 and prints nothing
* ok, `liaison capture --quiet` with nothing to read exits 0 and prints nothing
* ok, `liaison capture` with nothing to read says so on stderr and exits 1
* ok, the capture settings commands work on a bare machine

</details>

### `python:3.12-slim`

Container exit code 0, 292 s wall clock. Raw log: `logs/python-3.12-slim.txt`.

| Scenario | Result | Checks passed | Failed | Skipped | Duration |
|---|---|---|---|---|---|
| (a) | PASS | 22 | 0 | 0 | 116.1 s |
| (b) | PASS | 15 | 0 | 0 | 8.3 s |
| (c) | PASS | 24 | 0 | 0 | 8.9 s |
| (d) | PASS | 27 | 0 | 0 | 3.6 s |
| (e) | PASS | 32 | 0 | 0 | 22.6 s |
| (f) | PASS | 6 | 0 | 1 | 62.8 s |
| (g) | PASS | 61 | 0 | 0 | 62.0 s |

<details><summary>(a) Install from the built wheel: pip in a venv, pipx, uv tool: 23 checks</summary>

* ok, no LIAISON_* variable in the container
* ok, running as an ordinary user, not root
* ok, no prior liaison or client configuration in the home directory
* ok, python -m venv creates an environment
* ok, pip install of the package into the venv succeeds
* ok, installed liaison-sync version matches the artifact
* info, dependency versions: mcp 2.3.0, pydantic 2.14.4, pip 25.0.1
* ok, `liaison --version` prints the installed version
* ok, both console scripts were installed
* ok, venv: liaison-mcp exits cleanly when its client goes away
* ok, bare `pip install` (user site) installs a working `liaison`
* ok, pipx is installed (python -m pip install --user)
* ok, pipx install succeeds
* ok, pipx list shows the package
* ok, pipx: `liaison --version` works
* ok, pipx: `liaison doctor` passes
* ok, pipx: liaison-mcp exits cleanly when its client goes away
* ok, uv is installed (python -m pip install --user)
* ok, uv tool install succeeds
* ok, uv tool list shows the package
* ok, uv: `liaison --version` works
* ok, uv: `liaison doctor` passes
* ok, uv: liaison-mcp exits cleanly when its client goes away

</details>

<details><summary>(b) Command line basics: --help, doctor, plugins, status: 15 checks</summary>

* ok, `liaison --help` exits 0 and lists the commands
* ok, `liaison doctor` on a pristine box exits 0
* ok, doctor output mentions `python`
* ok, doctor output mentions `mcp sdk`
* ok, doctor output mentions `liaison-mcp`
* ok, doctor output mentions `workspace   demo-app`
* ok, doctor output mentions `plugins     none installed`
* ok, doctor output mentions `OK --`
* ok, doctor reports no problems
* ok, doctor started in the home directory exits 1 and says why
* ok, doctor without the venv on PATH exits 1 and says liaison-mcp is not on PATH
* ok, `liaison plugins` exits 0 and reports none installed
* ok, `liaison status` exits 0 and shows an empty store for this project
* ok, read-only commands did not create ~/.liaison
* ok, no command printed a traceback

</details>

<details><summary>(c) liaison setup: dry run, apply, idempotence, clients that are absent, unknown names: 25 checks</summary>

* ok, `liaison setup` (dry run) exits 0 and says nothing was changed
* ok, dry run left both client files byte for byte unchanged
* ok, dry run lists the Codex step against the fake CODEX_HOME
* ok, clients that are not installed are named, not hidden
* ok, `liaison setup --apply` exits 0
* ok, settings.json is still valid JSON after apply
* ok, the capture hook was added and points at an absolute path
* ok, the user's own hook and settings survived
* ok, config.toml is still valid TOML after apply
* ok, Codex registration carries an absolute command and LIAISON_AGENT
* ok, the user's own Codex settings survived
* ok, each modified file was backed up first
* ok, a second `--apply` exits 0
* ok, a second `--apply` changes nothing
* ok, a second `--apply` reports the steps as already done
* ok, no new backups were made by the second apply
* ok, `liaison setup --remove --apply` exits 0
* ok, removal took only liaison's entries out
* ok, an empty CODEX_HOME gets a valid config.toml
* ok, a client that is not installed gives a clear message, exit 0, and no directory is invented
* ok, a malformed settings.json is refused with a clear message and left untouched
* ok, with `claude` and `opencode` present, setup calls their own `mcp add` with absolute paths
* info, stub clients: claude and opencode were small shell scripts that only record their arguments; no real client ran
* ok, `setup nosuchclient` exits 2 with a usage message and no traceback
* ok, `setup --client nosuchclient` exits 2 with a usage message and no traceback

</details>

<details><summary>(d) MCP server over stdio, all six tools, driven with the real mcp client: 27 checks</summary>

* ok, initialize succeeds and the server names itself `liaison`
* ok, the server hands the client its usage instructions
* ok, exactly the six tools are listed
* ok, every tool has a description and an input schema
* ok, the `resume` prompt is offered
* ok, the liaison://conversations resource is offered
* ok, liaison_note records a decision
* ok, liaison_note records an open question
* ok, the same note sent twice is recognised as a retry, not written twice
* ok, an invalid kind is refused with the list of valid ones
* ok, liaison_resume returns a brief with the decision and the open question
* ok, liaison_search finds the note by its words (BM25)
* ok, liaison_search matches words in the body
* ok, a search with no match says so without an error
* ok, liaison_supersede replaces the decision
* ok, superseding an unknown id is a clear message
* ok, a question can be resolved with liaison_supersede
* ok, the superseded decision is no longer live
* ok, the old entry still exists in the log (nothing is deleted)
* ok, search ranks the replacement above the old entry and marks the old one as history
* ok, liaison_handoff returns a brief that carries the current decision and the open question
* ok, the brief leaves out the superseded decision and the resolved question
* ok, the brief carries the handoff note and a line to paste into another client
* ok, liaison_status reports the workspace, counts and clients
* ok, after the session every log line is valid JSON
* ok, every entry has a readable Markdown copy
* ok, the session ended cleanly: no checkpoint is left behind

</details>

<details><summary>(e) End to end: capture a transcript, resume from a second client, survive a killed session: 35 checks</summary>

* ok, the Stop hook path (`liaison capture` with the event on stdin) exits 0
* ok, five visible turns were captured from the Claude Code transcript
* ok, scaffolding, hidden reasoning, tool results and side chains were not stored
* ok, the conversation is recorded under the title the client gave it
* ok, the capture landed in the project the conversation ran in
* ok, `liaison capture --all` picks up the Codex rollout too
* ok, capturing again is idempotent: nothing is written twice
* ok, the second client resumes in the right project without being told which
* ok, the brief lists the captured conversation by its title
* ok, resuming that conversation carries its decisions
* ok, resuming that conversation carries its open question and what was said about it
* info, conversation id in the brief: 81d05d3c
* info, observation: The unfocused brief of a project whose only history is a captured conversation lists that conversation and points at it; the decisions themselves arrive thro...
* ok, a handoff with a focus brings in the transcript's decision and open question
* ok, search also reaches the Codex conversation
* info, brief excerpt: **Workspace `invoice-app`** -- resolved from the project directory this client was launched in. Do not ask the user which project this is. # Liaison handoff ...
* ok, SIGKILL: the note was written before the kill
* ok, SIGKILL: a checkpoint exists as soon as the session did something
* ok, SIGKILL: the 5 second interval refreshed the checkpoint while the session was idle
* ok, SIGKILL: the server process is gone
* ok, SIGKILL: the note is in the store
* ok, SIGKILL: no end-of-session entry was written (the process could not)
* ok, SIGKILL: the autosave checkpoint is left on disk for the next session
* ok, SIGKILL: `liaison doctor` reports the orphaned checkpoint
* ok, SIGKILL: the next session's resume shows the work of the killed one
* ok, SIGKILL: resume adopted the orphaned session and said so
* ok, SIGKILL: the recovered record is in the log and the checkpoint is gone
* ok, SIGTERM: the note was written before the kill
* ok, SIGTERM: a checkpoint exists as soon as the session did something
* ok, SIGTERM: the server process is gone
* ok, SIGTERM: the note is in the store
* ok, SIGTERM: the server wrote its own end-of-session entry before dying
* ok, SIGTERM: the checkpoint was removed
* ok, SIGTERM: the next session's resume shows the work of the killed one
* ok, SIGTERM: the brief names how the last session ended

</details>

<details><summary>(f) Full pytest suite from the sdist, with an empty HOME: 9 checks</summary>

* ok, the sdist unpacks to one source directory with tests
* ok, a fresh venv for the test run
* ok, `pip install .[dev]` from the unpacked sdist builds and installs
* info, test environment: liaison-sync 0.3.0, mcp 2.3.0, pydantic 2.14.4
* ok, pytest exits 0 on the whole suite
* ok, the suite actually ran tests
* info, pytest summary: 322 passed, 12 skipped, 16 subtests passed in 18.87s
* SKIPPED, 12 tests that pytest skips on its own: git is not available
* ok, pytest left nothing in the empty HOME except what it was given

</details>

<details><summary>(g) Negative cases: bad input, read-only storage, corruption, concurrent writers, odd text: 64 checks</summary>

* ok, `frobnicate` exits 2 with a usage message and no traceback
* ok, `note rumour title` exits 2 with a usage message and no traceback
* ok, `note` exits 2 with a usage message and no traceback
* ok, `search` exits 2 with a usage message and no traceback
* ok, `capture --since-hours soon` exits 2 with a usage message and no traceback
* ok, capture of a transcript that does not exist is a calm no-op
* ok, none of that created a store
* ok, a read-only LIAISON_HOME makes `liaison note` fail with a one line error and exit 1
* ok, `status` still works against a read-only store
* ok, `brief` still works against a read-only store
* ok, `search` still works against a read-only store
* ok, `doctor` still works against a read-only store
* ok, nothing was written into the read-only directory
* ok, a read-only HOME fails the same way, once, clearly
* ok, `liaison status` works with a read-only HOME
* ok, a LIAISON_HOME that is a file fails clearly with exit 1
* ok, over MCP a write to a read-only store is reported to the client as an error
* ok, the server stays up and answers the next call
* ok, the store skips damaged lines and still reports its 3 good entries
* ok, `brief` works around damaged lines
* ok, `search` works around damaged lines
* ok, `export` works around damaged lines
* ok, `report` works around damaged lines
* ok, `doctor` works around damaged lines
* info, does the install check mention damaged lines?: Damaged lines in the log are skipped silently: neither `liaison doctor` nor `liaison report` says so.
* ok, new notes can still be written after the damage
* ok, and the new note is found
* ok, the good lines before the damage were not rewritten
* ok, a note written right after a half-written last line is not lost
* ok, 6 writer processes (50 notes each, bodies up to 9000 characters) all finished
* ok, every line of the log is valid JSON, and the log ends with a newline
* ok, all 300 notes are present exactly once
* ok, the ids are all distinct
* ok, every note has its Markdown copy
* ok, the CLI reads the busy log without trouble
* ok, `liaison brief` on an empty store explains itself and exits 0
* ok, `liaison search` on an empty store says `no results` and exits 1
* ok, `review` and `export` on an empty store do not fail
* ok, liaison_resume on an empty store says it is empty and how to start
* ok, resuming a project that does not exist is a message, not an error
* ok, liaison_search on an empty store does not fail
* ok, a session that only resumed an empty store wrote session markers and no notes
* ok, a note of 2,170,022 characters is accepted
* info, time to store the long note: 0.2s
* ok, the brief stays bounded (4,354 characters, ceiling 24,000)
* ok, search still answers, and its result is bounded
* ok, the whole body is on disk in the log
* ok, a note with unicode, control characters and a NUL byte is stored
* ok, and it can be found again, intact
* ok, the server is still answering after the odd text
* ok, a hand-written client can initialize
* info, observation: A tool call whose JSON holds a lone surrogate escape (\ud83d) gets no reply: the mcp SDK cannot parse the message and drops it, so that client waits until it...
* ok, the server stays up and answers the next call
* ok, the log is still valid UTF-8 after that
* ok, argument bytes that are not UTF-8 are stored as replacement characters, exit 0
* ok, the log is still valid UTF-8 after that
* ok, no lone surrogate was written (it became U+FFFD)
* ok, a 100,000 character body through the command line is stored
* ok, printing unicode to an ASCII-only stream degrades instead of crashing
* ok, a transcript turn containing a lone surrogate is captured with U+FFFD
* ok, `liaison capture --all` with no client installed exits 0 and prints nothing
* ok, `liaison capture --quiet` with nothing to read exits 0 and prints nothing
* ok, `liaison capture` with nothing to read says so on stderr and exits 1
* ok, the capture settings commands work on a bare machine

</details>

### `python:3.13-slim`

Container exit code 0, 281 s wall clock. Raw log: `logs/python-3.13-slim.txt`.

| Scenario | Result | Checks passed | Failed | Skipped | Duration |
|---|---|---|---|---|---|
| (a) | PASS | 22 | 0 | 0 | 108.5 s |
| (b) | PASS | 15 | 0 | 0 | 9.7 s |
| (c) | PASS | 24 | 0 | 0 | 6.9 s |
| (d) | PASS | 27 | 0 | 0 | 4.5 s |
| (e) | PASS | 32 | 0 | 0 | 24.4 s |
| (f) | PASS | 6 | 0 | 1 | 54.9 s |
| (g) | PASS | 61 | 0 | 0 | 64.5 s |

<details><summary>(a) Install from the built wheel: pip in a venv, pipx, uv tool: 23 checks</summary>

* ok, no LIAISON_* variable in the container
* ok, running as an ordinary user, not root
* ok, no prior liaison or client configuration in the home directory
* ok, python -m venv creates an environment
* ok, pip install of the package into the venv succeeds
* ok, installed liaison-sync version matches the artifact
* info, dependency versions: mcp 2.3.0, pydantic 2.14.4, pip 26.2.2
* ok, `liaison --version` prints the installed version
* ok, both console scripts were installed
* ok, venv: liaison-mcp exits cleanly when its client goes away
* ok, bare `pip install` (user site) installs a working `liaison`
* ok, pipx is installed (python -m pip install --user)
* ok, pipx install succeeds
* ok, pipx list shows the package
* ok, pipx: `liaison --version` works
* ok, pipx: `liaison doctor` passes
* ok, pipx: liaison-mcp exits cleanly when its client goes away
* ok, uv is installed (python -m pip install --user)
* ok, uv tool install succeeds
* ok, uv tool list shows the package
* ok, uv: `liaison --version` works
* ok, uv: `liaison doctor` passes
* ok, uv: liaison-mcp exits cleanly when its client goes away

</details>

<details><summary>(b) Command line basics: --help, doctor, plugins, status: 15 checks</summary>

* ok, `liaison --help` exits 0 and lists the commands
* ok, `liaison doctor` on a pristine box exits 0
* ok, doctor output mentions `python`
* ok, doctor output mentions `mcp sdk`
* ok, doctor output mentions `liaison-mcp`
* ok, doctor output mentions `workspace   demo-app`
* ok, doctor output mentions `plugins     none installed`
* ok, doctor output mentions `OK --`
* ok, doctor reports no problems
* ok, doctor started in the home directory exits 1 and says why
* ok, doctor without the venv on PATH exits 1 and says liaison-mcp is not on PATH
* ok, `liaison plugins` exits 0 and reports none installed
* ok, `liaison status` exits 0 and shows an empty store for this project
* ok, read-only commands did not create ~/.liaison
* ok, no command printed a traceback

</details>

<details><summary>(c) liaison setup: dry run, apply, idempotence, clients that are absent, unknown names: 25 checks</summary>

* ok, `liaison setup` (dry run) exits 0 and says nothing was changed
* ok, dry run left both client files byte for byte unchanged
* ok, dry run lists the Codex step against the fake CODEX_HOME
* ok, clients that are not installed are named, not hidden
* ok, `liaison setup --apply` exits 0
* ok, settings.json is still valid JSON after apply
* ok, the capture hook was added and points at an absolute path
* ok, the user's own hook and settings survived
* ok, config.toml is still valid TOML after apply
* ok, Codex registration carries an absolute command and LIAISON_AGENT
* ok, the user's own Codex settings survived
* ok, each modified file was backed up first
* ok, a second `--apply` exits 0
* ok, a second `--apply` changes nothing
* ok, a second `--apply` reports the steps as already done
* ok, no new backups were made by the second apply
* ok, `liaison setup --remove --apply` exits 0
* ok, removal took only liaison's entries out
* ok, an empty CODEX_HOME gets a valid config.toml
* ok, a client that is not installed gives a clear message, exit 0, and no directory is invented
* ok, a malformed settings.json is refused with a clear message and left untouched
* ok, with `claude` and `opencode` present, setup calls their own `mcp add` with absolute paths
* info, stub clients: claude and opencode were small shell scripts that only record their arguments; no real client ran
* ok, `setup nosuchclient` exits 2 with a usage message and no traceback
* ok, `setup --client nosuchclient` exits 2 with a usage message and no traceback

</details>

<details><summary>(d) MCP server over stdio, all six tools, driven with the real mcp client: 27 checks</summary>

* ok, initialize succeeds and the server names itself `liaison`
* ok, the server hands the client its usage instructions
* ok, exactly the six tools are listed
* ok, every tool has a description and an input schema
* ok, the `resume` prompt is offered
* ok, the liaison://conversations resource is offered
* ok, liaison_note records a decision
* ok, liaison_note records an open question
* ok, the same note sent twice is recognised as a retry, not written twice
* ok, an invalid kind is refused with the list of valid ones
* ok, liaison_resume returns a brief with the decision and the open question
* ok, liaison_search finds the note by its words (BM25)
* ok, liaison_search matches words in the body
* ok, a search with no match says so without an error
* ok, liaison_supersede replaces the decision
* ok, superseding an unknown id is a clear message
* ok, a question can be resolved with liaison_supersede
* ok, the superseded decision is no longer live
* ok, the old entry still exists in the log (nothing is deleted)
* ok, search ranks the replacement above the old entry and marks the old one as history
* ok, liaison_handoff returns a brief that carries the current decision and the open question
* ok, the brief leaves out the superseded decision and the resolved question
* ok, the brief carries the handoff note and a line to paste into another client
* ok, liaison_status reports the workspace, counts and clients
* ok, after the session every log line is valid JSON
* ok, every entry has a readable Markdown copy
* ok, the session ended cleanly: no checkpoint is left behind

</details>

<details><summary>(e) End to end: capture a transcript, resume from a second client, survive a killed session: 35 checks</summary>

* ok, the Stop hook path (`liaison capture` with the event on stdin) exits 0
* ok, five visible turns were captured from the Claude Code transcript
* ok, scaffolding, hidden reasoning, tool results and side chains were not stored
* ok, the conversation is recorded under the title the client gave it
* ok, the capture landed in the project the conversation ran in
* ok, `liaison capture --all` picks up the Codex rollout too
* ok, capturing again is idempotent: nothing is written twice
* ok, the second client resumes in the right project without being told which
* ok, the brief lists the captured conversation by its title
* ok, resuming that conversation carries its decisions
* ok, resuming that conversation carries its open question and what was said about it
* info, conversation id in the brief: 81d05d3c
* info, observation: The unfocused brief of a project whose only history is a captured conversation lists that conversation and points at it; the decisions themselves arrive thro...
* ok, a handoff with a focus brings in the transcript's decision and open question
* ok, search also reaches the Codex conversation
* info, brief excerpt: **Workspace `invoice-app`** -- resolved from the project directory this client was launched in. Do not ask the user which project this is. # Liaison handoff ...
* ok, SIGKILL: the note was written before the kill
* ok, SIGKILL: a checkpoint exists as soon as the session did something
* ok, SIGKILL: the 5 second interval refreshed the checkpoint while the session was idle
* ok, SIGKILL: the server process is gone
* ok, SIGKILL: the note is in the store
* ok, SIGKILL: no end-of-session entry was written (the process could not)
* ok, SIGKILL: the autosave checkpoint is left on disk for the next session
* ok, SIGKILL: `liaison doctor` reports the orphaned checkpoint
* ok, SIGKILL: the next session's resume shows the work of the killed one
* ok, SIGKILL: resume adopted the orphaned session and said so
* ok, SIGKILL: the recovered record is in the log and the checkpoint is gone
* ok, SIGTERM: the note was written before the kill
* ok, SIGTERM: a checkpoint exists as soon as the session did something
* ok, SIGTERM: the server process is gone
* ok, SIGTERM: the note is in the store
* ok, SIGTERM: the server wrote its own end-of-session entry before dying
* ok, SIGTERM: the checkpoint was removed
* ok, SIGTERM: the next session's resume shows the work of the killed one
* ok, SIGTERM: the brief names how the last session ended

</details>

<details><summary>(f) Full pytest suite from the sdist, with an empty HOME: 9 checks</summary>

* ok, the sdist unpacks to one source directory with tests
* ok, a fresh venv for the test run
* ok, `pip install .[dev]` from the unpacked sdist builds and installs
* info, test environment: liaison-sync 0.3.0, mcp 2.3.0, pydantic 2.14.4
* ok, pytest exits 0 on the whole suite
* ok, the suite actually ran tests
* info, pytest summary: 322 passed, 12 skipped, 16 subtests passed in 15.86s
* SKIPPED, 12 tests that pytest skips on its own: git is not available
* ok, pytest left nothing in the empty HOME except what it was given

</details>

<details><summary>(g) Negative cases: bad input, read-only storage, corruption, concurrent writers, odd text: 64 checks</summary>

* ok, `frobnicate` exits 2 with a usage message and no traceback
* ok, `note rumour title` exits 2 with a usage message and no traceback
* ok, `note` exits 2 with a usage message and no traceback
* ok, `search` exits 2 with a usage message and no traceback
* ok, `capture --since-hours soon` exits 2 with a usage message and no traceback
* ok, capture of a transcript that does not exist is a calm no-op
* ok, none of that created a store
* ok, a read-only LIAISON_HOME makes `liaison note` fail with a one line error and exit 1
* ok, `status` still works against a read-only store
* ok, `brief` still works against a read-only store
* ok, `search` still works against a read-only store
* ok, `doctor` still works against a read-only store
* ok, nothing was written into the read-only directory
* ok, a read-only HOME fails the same way, once, clearly
* ok, `liaison status` works with a read-only HOME
* ok, a LIAISON_HOME that is a file fails clearly with exit 1
* ok, over MCP a write to a read-only store is reported to the client as an error
* ok, the server stays up and answers the next call
* ok, the store skips damaged lines and still reports its 3 good entries
* ok, `brief` works around damaged lines
* ok, `search` works around damaged lines
* ok, `export` works around damaged lines
* ok, `report` works around damaged lines
* ok, `doctor` works around damaged lines
* info, does the install check mention damaged lines?: Damaged lines in the log are skipped silently: neither `liaison doctor` nor `liaison report` says so.
* ok, new notes can still be written after the damage
* ok, and the new note is found
* ok, the good lines before the damage were not rewritten
* ok, a note written right after a half-written last line is not lost
* ok, 6 writer processes (50 notes each, bodies up to 9000 characters) all finished
* ok, every line of the log is valid JSON, and the log ends with a newline
* ok, all 300 notes are present exactly once
* ok, the ids are all distinct
* ok, every note has its Markdown copy
* ok, the CLI reads the busy log without trouble
* ok, `liaison brief` on an empty store explains itself and exits 0
* ok, `liaison search` on an empty store says `no results` and exits 1
* ok, `review` and `export` on an empty store do not fail
* ok, liaison_resume on an empty store says it is empty and how to start
* ok, resuming a project that does not exist is a message, not an error
* ok, liaison_search on an empty store does not fail
* ok, a session that only resumed an empty store wrote session markers and no notes
* ok, a note of 2,170,022 characters is accepted
* info, time to store the long note: 0.4s
* ok, the brief stays bounded (4,354 characters, ceiling 24,000)
* ok, search still answers, and its result is bounded
* ok, the whole body is on disk in the log
* ok, a note with unicode, control characters and a NUL byte is stored
* ok, and it can be found again, intact
* ok, the server is still answering after the odd text
* ok, a hand-written client can initialize
* info, observation: A tool call whose JSON holds a lone surrogate escape (\ud83d) gets no reply: the mcp SDK cannot parse the message and drops it, so that client waits until it...
* ok, the server stays up and answers the next call
* ok, the log is still valid UTF-8 after that
* ok, argument bytes that are not UTF-8 are stored as replacement characters, exit 0
* ok, the log is still valid UTF-8 after that
* ok, no lone surrogate was written (it became U+FFFD)
* ok, a 100,000 character body through the command line is stored
* ok, printing unicode to an ASCII-only stream degrades instead of crashing
* ok, a transcript turn containing a lone surrogate is captured with U+FFFD
* ok, `liaison capture --all` with no client installed exits 0 and prints nothing
* ok, `liaison capture --quiet` with nothing to read exits 0 and prints nothing
* ok, `liaison capture` with nothing to read says so on stderr and exits 1
* ok, the capture settings commands work on a bare machine

</details>

### `ubuntu:24.04`

Container exit code 0, 277 s wall clock. Raw log: `logs/ubuntu-24.04.txt`.

| Scenario | Result | Checks passed | Failed | Skipped | Duration |
|---|---|---|---|---|---|
| (a) | PASS | 22 | 0 | 0 | 95.8 s |
| (b) | PASS | 15 | 0 | 0 | 3.8 s |
| (c) | PASS | 24 | 0 | 0 | 2.2 s |
| (d) | PASS | 27 | 0 | 0 | 2.0 s |
| (e) | PASS | 32 | 0 | 0 | 18.1 s |
| (f) | PASS | 6 | 0 | 1 | 68.9 s |
| (g) | PASS | 61 | 0 | 0 | 38.0 s |

<details><summary>(a) Install from the built wheel: pip in a venv, pipx, uv tool: 25 checks</summary>

* ok, no LIAISON_* variable in the container
* ok, running as an ordinary user, not root
* ok, no prior liaison or client configuration in the home directory
* info, system packages: python3 3.12.3-0ubuntu2.1; python3-pip 24.0+dfsg-1ubuntu1.3; python3-venv 3.12.3-0ubuntu2.1
* ok, python -m venv creates an environment
* ok, pip install of the package into the venv succeeds
* ok, installed liaison-sync version matches the artifact
* info, dependency versions: mcp 2.3.0, pydantic 2.14.4, pip 24.0
* ok, `liaison --version` prints the installed version
* ok, both console scripts were installed
* ok, venv: liaison-mcp exits cleanly when its client goes away
* ok, bare `pip install` is refused with the operating system's own explanation (PEP 668)
* info, observation: On this image a reader who runs only `pip install liaison-sync` is stopped by the system Python; the venv, pipx and uv flows work.
* ok, pipx is installed (pip in a helper venv (pip --user is refused by PEP 668))
* ok, pipx install succeeds
* ok, pipx list shows the package
* ok, pipx: `liaison --version` works
* ok, pipx: `liaison doctor` passes
* ok, pipx: liaison-mcp exits cleanly when its client goes away
* ok, uv is installed (pip in a helper venv (pip --user is refused by PEP 668))
* ok, uv tool install succeeds
* ok, uv tool list shows the package
* ok, uv: `liaison --version` works
* ok, uv: `liaison doctor` passes
* ok, uv: liaison-mcp exits cleanly when its client goes away

</details>

<details><summary>(b) Command line basics: --help, doctor, plugins, status: 15 checks</summary>

* ok, `liaison --help` exits 0 and lists the commands
* ok, `liaison doctor` on a pristine box exits 0
* ok, doctor output mentions `python`
* ok, doctor output mentions `mcp sdk`
* ok, doctor output mentions `liaison-mcp`
* ok, doctor output mentions `workspace   demo-app`
* ok, doctor output mentions `plugins     none installed`
* ok, doctor output mentions `OK --`
* ok, doctor reports no problems
* ok, doctor started in the home directory exits 1 and says why
* ok, doctor without the venv on PATH exits 1 and says liaison-mcp is not on PATH
* ok, `liaison plugins` exits 0 and reports none installed
* ok, `liaison status` exits 0 and shows an empty store for this project
* ok, read-only commands did not create ~/.liaison
* ok, no command printed a traceback

</details>

<details><summary>(c) liaison setup: dry run, apply, idempotence, clients that are absent, unknown names: 25 checks</summary>

* ok, `liaison setup` (dry run) exits 0 and says nothing was changed
* ok, dry run left both client files byte for byte unchanged
* ok, dry run lists the Codex step against the fake CODEX_HOME
* ok, clients that are not installed are named, not hidden
* ok, `liaison setup --apply` exits 0
* ok, settings.json is still valid JSON after apply
* ok, the capture hook was added and points at an absolute path
* ok, the user's own hook and settings survived
* ok, config.toml is still valid TOML after apply
* ok, Codex registration carries an absolute command and LIAISON_AGENT
* ok, the user's own Codex settings survived
* ok, each modified file was backed up first
* ok, a second `--apply` exits 0
* ok, a second `--apply` changes nothing
* ok, a second `--apply` reports the steps as already done
* ok, no new backups were made by the second apply
* ok, `liaison setup --remove --apply` exits 0
* ok, removal took only liaison's entries out
* ok, an empty CODEX_HOME gets a valid config.toml
* ok, a client that is not installed gives a clear message, exit 0, and no directory is invented
* ok, a malformed settings.json is refused with a clear message and left untouched
* ok, with `claude` and `opencode` present, setup calls their own `mcp add` with absolute paths
* info, stub clients: claude and opencode were small shell scripts that only record their arguments; no real client ran
* ok, `setup nosuchclient` exits 2 with a usage message and no traceback
* ok, `setup --client nosuchclient` exits 2 with a usage message and no traceback

</details>

<details><summary>(d) MCP server over stdio, all six tools, driven with the real mcp client: 27 checks</summary>

* ok, initialize succeeds and the server names itself `liaison`
* ok, the server hands the client its usage instructions
* ok, exactly the six tools are listed
* ok, every tool has a description and an input schema
* ok, the `resume` prompt is offered
* ok, the liaison://conversations resource is offered
* ok, liaison_note records a decision
* ok, liaison_note records an open question
* ok, the same note sent twice is recognised as a retry, not written twice
* ok, an invalid kind is refused with the list of valid ones
* ok, liaison_resume returns a brief with the decision and the open question
* ok, liaison_search finds the note by its words (BM25)
* ok, liaison_search matches words in the body
* ok, a search with no match says so without an error
* ok, liaison_supersede replaces the decision
* ok, superseding an unknown id is a clear message
* ok, a question can be resolved with liaison_supersede
* ok, the superseded decision is no longer live
* ok, the old entry still exists in the log (nothing is deleted)
* ok, search ranks the replacement above the old entry and marks the old one as history
* ok, liaison_handoff returns a brief that carries the current decision and the open question
* ok, the brief leaves out the superseded decision and the resolved question
* ok, the brief carries the handoff note and a line to paste into another client
* ok, liaison_status reports the workspace, counts and clients
* ok, after the session every log line is valid JSON
* ok, every entry has a readable Markdown copy
* ok, the session ended cleanly: no checkpoint is left behind

</details>

<details><summary>(e) End to end: capture a transcript, resume from a second client, survive a killed session: 35 checks</summary>

* ok, the Stop hook path (`liaison capture` with the event on stdin) exits 0
* ok, five visible turns were captured from the Claude Code transcript
* ok, scaffolding, hidden reasoning, tool results and side chains were not stored
* ok, the conversation is recorded under the title the client gave it
* ok, the capture landed in the project the conversation ran in
* ok, `liaison capture --all` picks up the Codex rollout too
* ok, capturing again is idempotent: nothing is written twice
* ok, the second client resumes in the right project without being told which
* ok, the brief lists the captured conversation by its title
* ok, resuming that conversation carries its decisions
* ok, resuming that conversation carries its open question and what was said about it
* info, conversation id in the brief: 81d05d3c
* info, observation: The unfocused brief of a project whose only history is a captured conversation lists that conversation and points at it; the decisions themselves arrive thro...
* ok, a handoff with a focus brings in the transcript's decision and open question
* ok, search also reaches the Codex conversation
* info, brief excerpt: **Workspace `invoice-app`** -- resolved from the project directory this client was launched in. Do not ask the user which project this is. # Liaison handoff ...
* ok, SIGKILL: the note was written before the kill
* ok, SIGKILL: a checkpoint exists as soon as the session did something
* ok, SIGKILL: the 5 second interval refreshed the checkpoint while the session was idle
* ok, SIGKILL: the server process is gone
* ok, SIGKILL: the note is in the store
* ok, SIGKILL: no end-of-session entry was written (the process could not)
* ok, SIGKILL: the autosave checkpoint is left on disk for the next session
* ok, SIGKILL: `liaison doctor` reports the orphaned checkpoint
* ok, SIGKILL: the next session's resume shows the work of the killed one
* ok, SIGKILL: resume adopted the orphaned session and said so
* ok, SIGKILL: the recovered record is in the log and the checkpoint is gone
* ok, SIGTERM: the note was written before the kill
* ok, SIGTERM: a checkpoint exists as soon as the session did something
* ok, SIGTERM: the server process is gone
* ok, SIGTERM: the note is in the store
* ok, SIGTERM: the server wrote its own end-of-session entry before dying
* ok, SIGTERM: the checkpoint was removed
* ok, SIGTERM: the next session's resume shows the work of the killed one
* ok, SIGTERM: the brief names how the last session ended

</details>

<details><summary>(f) Full pytest suite from the sdist, with an empty HOME: 9 checks</summary>

* ok, the sdist unpacks to one source directory with tests
* ok, a fresh venv for the test run
* ok, `pip install .[dev]` from the unpacked sdist builds and installs
* info, test environment: liaison-sync 0.3.0, mcp 2.3.0, pydantic 2.14.4
* ok, pytest exits 0 on the whole suite
* ok, the suite actually ran tests
* info, pytest summary: 322 passed, 12 skipped, 16 subtests passed in 16.61s
* SKIPPED, 12 tests that pytest skips on its own: git is not available
* ok, pytest left nothing in the empty HOME except what it was given

</details>

<details><summary>(g) Negative cases: bad input, read-only storage, corruption, concurrent writers, odd text: 64 checks</summary>

* ok, `frobnicate` exits 2 with a usage message and no traceback
* ok, `note rumour title` exits 2 with a usage message and no traceback
* ok, `note` exits 2 with a usage message and no traceback
* ok, `search` exits 2 with a usage message and no traceback
* ok, `capture --since-hours soon` exits 2 with a usage message and no traceback
* ok, capture of a transcript that does not exist is a calm no-op
* ok, none of that created a store
* ok, a read-only LIAISON_HOME makes `liaison note` fail with a one line error and exit 1
* ok, `status` still works against a read-only store
* ok, `brief` still works against a read-only store
* ok, `search` still works against a read-only store
* ok, `doctor` still works against a read-only store
* ok, nothing was written into the read-only directory
* ok, a read-only HOME fails the same way, once, clearly
* ok, `liaison status` works with a read-only HOME
* ok, a LIAISON_HOME that is a file fails clearly with exit 1
* ok, over MCP a write to a read-only store is reported to the client as an error
* ok, the server stays up and answers the next call
* ok, the store skips damaged lines and still reports its 3 good entries
* ok, `brief` works around damaged lines
* ok, `search` works around damaged lines
* ok, `export` works around damaged lines
* ok, `report` works around damaged lines
* ok, `doctor` works around damaged lines
* info, does the install check mention damaged lines?: Damaged lines in the log are skipped silently: neither `liaison doctor` nor `liaison report` says so.
* ok, new notes can still be written after the damage
* ok, and the new note is found
* ok, the good lines before the damage were not rewritten
* ok, a note written right after a half-written last line is not lost
* ok, 6 writer processes (50 notes each, bodies up to 9000 characters) all finished
* ok, every line of the log is valid JSON, and the log ends with a newline
* ok, all 300 notes are present exactly once
* ok, the ids are all distinct
* ok, every note has its Markdown copy
* ok, the CLI reads the busy log without trouble
* ok, `liaison brief` on an empty store explains itself and exits 0
* ok, `liaison search` on an empty store says `no results` and exits 1
* ok, `review` and `export` on an empty store do not fail
* ok, liaison_resume on an empty store says it is empty and how to start
* ok, resuming a project that does not exist is a message, not an error
* ok, liaison_search on an empty store does not fail
* ok, a session that only resumed an empty store wrote session markers and no notes
* ok, a note of 2,170,022 characters is accepted
* info, time to store the long note: 0.4s
* ok, the brief stays bounded (4,354 characters, ceiling 24,000)
* ok, search still answers, and its result is bounded
* ok, the whole body is on disk in the log
* ok, a note with unicode, control characters and a NUL byte is stored
* ok, and it can be found again, intact
* ok, the server is still answering after the odd text
* ok, a hand-written client can initialize
* info, observation: A tool call whose JSON holds a lone surrogate escape (\ud83d) gets no reply: the mcp SDK cannot parse the message and drops it, so that client waits until it...
* ok, the server stays up and answers the next call
* ok, the log is still valid UTF-8 after that
* ok, argument bytes that are not UTF-8 are stored as replacement characters, exit 0
* ok, the log is still valid UTF-8 after that
* ok, no lone surrogate was written (it became U+FFFD)
* ok, a 100,000 character body through the command line is stored
* ok, printing unicode to an ASCII-only stream degrades instead of crashing
* ok, a transcript turn containing a lone surrogate is captured with U+FFFD
* ok, `liaison capture --all` with no client installed exits 0 and prints nothing
* ok, `liaison capture --quiet` with nothing to read exits 0 and prints nothing
* ok, `liaison capture` with nothing to read says so on stderr and exits 1
* ok, the capture settings commands work on a bare machine

</details>

