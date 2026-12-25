# Changelog

All notable changes to this project are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.6] - 2026-12-25

### Fixed

* A server stopped with SIGTERM, SIGHUP or SIGINT now always records the session and exits. A signal that landed on a
  worker thread could leave the server waiting for client input with the session still open.

### Changed

* Python 3.10 or newer is supported. CI now tests through the newest stable and watches the next pre-release, the
  package classifiers list through the newest stable, and the README badge no longer suggests a closed list.

### Maintenance

* A newer push no longer cancels a CI run on `main`; only superseded pull request runs are cancelled.
* Plugin deadline and child process tests no longer depend on tight wall-clock timing.
* The fresh install test retries its network steps and prints the captured output when one still fails.
* `scripts/ci-local.sh` runs a local mirror of the CI workflow and prints one PASS or FAIL line per job.

## [0.3.5] - 2026-12-24

### Fixed

* `liaison setup` now does what the docs say. It backs up the Claude Code and OpenCode config files before their
  commands edit them, adds no Claude Code hook where Claude Code is absent, and `--remove` handles `opencode.jsonc`.
  `liaison doctor` also warns about installs in `.venvs` and Windows virtualenvs.
* `liaison projects path` now pins only the named folder when given a relative path such as `.`, and new notes are filed
  under the linked project after `liaison projects link`. Run `liaison projects migrate --apply` to bring earlier notes
  across.
* Entries that contain Unicode line separators are now read back, and non-object lines and broken transcript links are
  skipped instead of causing a failure.

### Added

* `liaison setup` registers the MCP server with Grok Build in `~/.grok/config.toml` (or `$GROK_HOME`), and `--remove`
  takes it out. Grok also loads Claude Code's MCP servers, so before this a Grok session could record its notes as
  Claude Code. Grok transcripts are not captured yet. Checked against the Grok Build docs, not a running `grok`.
* `liaison doctor` shows which clients have Liaison registered and where, and warns about a missing `LIAISON_AGENT` or a
  command path that does not exist.
* `liaison doctor --json` and `liaison status --json` print the same facts as one JSON object, for scripts and CI.

## [0.3.4] - 2026-12-08

Version 0.3.3 was tagged but never published; its changes shipped in 0.3.4.

### Fixed

* Include the latest captured conversation in `liaison_resume` when the current project has no notes to brief.
* Report when Linux setup cannot schedule background capture and show the manual capture command.

## [0.3.2] - 2026-12-07

### Added

* Plugins can keep matching notes separate when they carry different plugin metadata.

## [0.3.1] - 2026-12-07

### Fixed

* Clarify how to find the installed command, review the setup plan and run `liaison doctor` from a project folder.
* Explain in the setup plan which client configuration files Liaison backs up before editing.
* Point the README badges to CI on `main` and the current PyPI release.

## [0.3.0] - 2026-12-07

First open source release.

### Added

* Released under the Apache License 2.0.
* Published on PyPI as `liaison-sync`; the import package is `liaison` and the commands are `liaison` and `liaison-mcp`.
  It depends on the MCP SDK and pydantic.
* A plugin extension point. Separate packages can add `liaison` subcommands and MCP tools and react to events, through
  the `liaison.plugins` entry point group. `liaison plugins` lists what was found. See `docs/plugins.md`.
* A copy-and-paste prompt in the README, and `llms-install.md`, so an AI agent can install and connect Liaison for you.
* Project files for contributors: contributing guide, code of conduct, security policy, governance note, issue and pull
  request templates.
* Continuous integration on Linux, macOS and Windows for Python 3.10 to 3.13, a build check, a fresh-install smoke test
  that performs an MCP handshake against the built wheel, and a tag-driven release workflow that publishes to PyPI with
  trusted publishing.
* `scripts/fresh-install-test.sh`: installs the built wheel on clean containers (Python 3.10, 3.12, 3.13 and Ubuntu 24.04)
  and exercises the commands, the MCP server, capture, autosave recovery and the test suite from the sdist, with a
  report under `evidence/fresh-install/`.

### Fixed

* `liaison brief` and the brief that `liaison_handoff` returns now end with a "Last captured conversation" section when
  the project has a captured conversation, so a person who relied on automatic capture alone no longer gets a brief
  with nothing in it. The section holds the end of the most recent conversation of that project, bounded to about 3,000
  characters, and says it is captured text rather than curated decisions. A brief with no captured conversation is
  unchanged, and `liaison_resume` keeps its list of conversations to pick from.
* On Windows, `liaison setup` finds `liaison` and `liaison-mcp` in the Python install's `Scripts` folder, so the paths it
  writes into client configuration are absolute for a python.org install too.
* On Windows, Cursor conversations are filed under their project: the drive letter in Cursor's workspace address is now
  read correctly.
* Two notes written within the same instant no longer risk sharing an id (Windows clocks tick about every 16 ms).

[Unreleased]: https://github.com/tinotech-co-za/liaison/compare/v0.3.6...HEAD
[0.3.6]: https://github.com/tinotech-co-za/liaison/compare/v0.3.5...v0.3.6
[0.3.5]: https://github.com/tinotech-co-za/liaison/compare/v0.3.4...v0.3.5
[0.3.4]: https://github.com/tinotech-co-za/liaison/compare/v0.3.2...v0.3.4
[0.3.2]: https://github.com/tinotech-co-za/liaison/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/tinotech-co-za/liaison/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/tinotech-co-za/liaison/releases/tag/v0.3.0
