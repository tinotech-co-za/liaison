"""Tests never read or write the machine they run on.

Every test starts in a throwaway home directory. Without this a test that scans
"every client", resolves a workspace or writes a store would touch the
developer's real `~/.liaison`, shell configs or AI client data. Capture also
discovers other clients' data by well-known locations (OpenCode, Cursor, Codex,
Claude Code), so those point at nothing too. A test that wants a client installs
its own fixture and overrides these.

Plugins are off for every test, so a plugin installed in the developer's
environment can never change a core result. tests/test_plugins.py loads fake
plugins explicitly instead.
"""

import pytest


@pytest.fixture(autouse=True)
def _isolated_machine(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("home")
    nothing = tmp_path_factory.mktemp("no-clients") / "absent"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / ".local" / "share"))
    monkeypatch.setenv("LIAISON_HOME", str(home / ".liaison"))
    for name in (
        "CODEX_HOME",
        "GROK_HOME",
        "CLAUDE_CONFIG_DIR",
        "LIAISON_WORKSPACE",
        "LIAISON_AGENT",
        "LIAISON_SESSION",
        "LIAISON_MODEL",
        "LIAISON_AUTHOR",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENCODE_DATA_DIR", str(nothing))
    monkeypatch.setenv("CURSOR_USER_DIR", str(nothing))
    monkeypatch.setenv("LIAISON_NO_PLUGINS", "1")
