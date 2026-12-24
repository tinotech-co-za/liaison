"""`doctor --json`, `status --json` and doctor's report of which clients have Liaison registered."""

import json

import pytest

from _platform import set_home
from liaison import cli

CLIENTS = ["claude-code", "codex", "grok", "opencode", "cursor", "gemini-cli"]


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A fake home, a project to stand in, and a PATH with only what a test puts on it."""
    home = tmp_path / "home"
    project = tmp_path / "proj"
    (project / ".git").mkdir(parents=True)
    home.mkdir()
    set_home(monkeypatch, home)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(home / "codex"))
    monkeypatch.setenv("GROK_HOME", str(home / "grok"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    monkeypatch.setenv("LIAISON_HOME", str(home / ".liaison"))
    monkeypatch.chdir(project)
    exe = tmp_path / "bin" / "liaison-mcp"
    exe.parent.mkdir()
    exe.write_text("")
    path = {"liaison-mcp": str(exe)}
    monkeypatch.setattr("shutil.which", lambda name, *a, **k: path.get(name))

    class Box:
        pass

    b = Box()
    b.home, b.project, b.exe, b.path = home, project, str(exe), path
    return b


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if isinstance(text, str) else json.dumps(text), encoding="utf-8")
    return path


def entry(command, agent="x"):
    return {"command": command, "env": {"LIAISON_AGENT": agent} if agent else {}}


def toml(command, agent="x"):
    env = f'env = {{ LIAISON_AGENT = "{agent}" }}\n' if agent else ""
    return f"[mcp_servers.liaison]\ncommand = {json.dumps(command)}\n{env}"


def register_everything(box, command, agent="x"):
    write(box.home / "claude" / ".claude.json", {"mcpServers": {"liaison": entry(command, agent)}})
    write(box.home / "codex" / "config.toml", toml(command, agent))
    write(box.home / "grok" / "config.toml", toml(command, agent))
    server = {"type": "local", "command": [command], "environment": {"LIAISON_AGENT": agent} if agent else {}}
    write(box.home / "config" / "opencode" / "opencode.json", {"mcp": {"servers": {"liaison": server}}})
    write(box.home / ".cursor" / "mcp.json", {"mcpServers": {"liaison": entry(command, agent)}})
    write(box.home / ".gemini" / "settings.json", {"mcpServers": {"liaison": entry(command, agent)}})


def doctor(capsys, expect=0):
    assert cli.main(["doctor", "--json"]) == expect
    return json.loads(capsys.readouterr().out)


def clients(data):
    return {c["client"]: c for c in data["clients"]}


def test_doctor_json_has_the_expected_keys(box, capsys):
    data = doctor(capsys)
    assert list(data) == ["ok", "checks", "clients"]
    assert data["ok"] is True
    for check in data["checks"]:
        assert list(check) == ["name", "status", "detail"]
        assert check["status"] in {"ok", "warning", "problem", "info"}
    names = [c["name"] for c in data["checks"]]
    for name in ("python", "mcp_sdk", "liaison_mcp", "workspace", "store", "agents_seen", "plugins", "autosave"):
        assert name in names
    assert [c["client"] for c in data["clients"]] == CLIENTS


def test_every_client_registered(box, capsys):
    register_everything(box, box.exe)
    for c in doctor(capsys)["clients"]:
        assert (c["state"], c["status"]) == ("registered", "ok"), c
        (reg,) = c["registrations"]
        assert reg["command"] == box.exe
        assert reg["scope"] == "user"
        assert reg["warnings"] == []


def test_a_machine_with_no_clients_is_not_a_problem(box, capsys):
    data = doctor(capsys)
    assert {c["state"] for c in data["clients"]} == {"not_found"}
    assert {c["status"] for c in data["clients"]} == {"info"}
    assert data["ok"] is True


def test_installed_but_not_registered(box, capsys):
    for folder in ("claude", "codex", "grok", "config/opencode", ".cursor", ".gemini"):
        (box.home / folder).mkdir(parents=True)
    write(box.home / "codex" / "config.toml", "# [mcp_servers.liaison]\nmodel = 'x'\n")
    data = doctor(capsys)
    assert {c["state"] for c in data["clients"]} == {"not_registered"}
    assert data["ok"] is True


def test_a_stale_command_path_is_a_warning_not_a_failure(box, capsys, tmp_path):
    register_everything(box, str(tmp_path / "old-venv" / "liaison-mcp"))
    data = doctor(capsys)
    for c in data["clients"]:
        assert (c["state"], c["status"]) == ("registered", "warning"), c
        assert "does not exist" in c["registrations"][0]["warnings"][0]
    assert data["ok"] is True


def test_a_missing_liaison_agent_is_a_warning(box, capsys):
    register_everything(box, box.exe, agent="")
    for c in doctor(capsys)["clients"]:
        assert c["status"] == "warning", c
        assert "LIAISON_AGENT" in c["registrations"][0]["warnings"][0]


def test_unreadable_configs(box, capsys):
    write(box.home / "claude" / ".claude.json", "{nope")
    write(box.home / ".cursor" / "mcp.json", "[1]")
    write(box.home / ".gemini" / "settings.json", {"mcpServers": {"liaison": "oops"}})
    (box.home / "codex").mkdir()
    (box.home / "codex" / "config.toml").write_bytes(b"\xff\xfe\x00bad")
    got = clients(doctor(capsys))
    for name in ("claude-code", "codex", "cursor", "gemini-cli"):
        assert (got[name]["state"], got[name]["status"]) == ("unreadable", "warning"), name


def test_project_configs_count(box, capsys):
    server = {"mcpServers": {"liaison": entry(box.exe)}}
    write(box.project / ".cursor" / "mcp.json", server)
    write(box.project / ".gemini" / "settings.json", "// comments are fine here\n" + json.dumps(server))
    write(box.project / ".mcp.json", server)
    got = clients(doctor(capsys))
    for name in ("claude-code", "cursor", "gemini-cli"):
        assert [r["scope"] for r in got[name]["registrations"]] == ["project"], name


def test_claude_local_scope_is_seen(box, capsys):
    local = {"projects": {str(box.project): {"mcpServers": {"liaison": entry(box.exe)}}}}
    write(box.home / "claude" / ".claude.json", local)
    (reg,) = clients(doctor(capsys))["claude-code"]["registrations"]
    assert reg["scope"] == "local"


def test_toml_env_as_a_sub_table(box, capsys):
    text = f"[mcp_servers.liaison]\ncommand = '{box.exe}'\n[mcp_servers.liaison.env]\nLIAISON_AGENT = 'codex'\n"
    write(box.home / "codex" / "config.toml", text + "[other]\ncommand = 'nope'\n")
    got = clients(doctor(capsys))["codex"]
    assert got["status"] == "ok", got


def test_env_values_are_never_printed(box, capsys):
    server = entry(box.exe)
    server["env"]["TOKEN"] = "do-not-print-me"
    write(box.home / ".cursor" / "mcp.json", {"mcpServers": {"liaison": server}})
    cli.main(["doctor", "--json"])
    assert "do-not-print-me" not in capsys.readouterr().out


def test_doctor_text_shows_the_clients(box, capsys):
    write(box.home / ".cursor" / "mcp.json", {"mcpServers": {"liaison": entry(box.exe, agent="")}})
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "mcp clients" in out
    assert "Cursor" in out and str(box.home / ".cursor" / "mcp.json") in out
    assert "WARNING: LIAISON_AGENT is not set" in out
    assert "OK -- server should start" in out


def test_a_problem_gives_the_same_exit_code_with_and_without_json(box, capsys):
    del box.path["liaison-mcp"]
    assert cli.main(["doctor"]) == 1
    capsys.readouterr()
    data = doctor(capsys, expect=1)
    assert data["ok"] is False
    assert [c["name"] for c in data["checks"] if c["status"] == "problem"] == ["liaison_mcp"]


def test_a_plugin_that_prints_cannot_pollute_the_json(box, capsys, monkeypatch):
    def noisy(event, **values):
        print("noise from a plugin")
        return ["extra: 1"]

    monkeypatch.setattr("liaison.plugins.emit_lines", noisy)
    assert doctor(capsys)["ok"] is True
    assert cli.main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["plugin_lines"] == ["extra: 1"]


def test_status_json_matches_the_text(box, capsys):
    cli.main(["note", "decision", "Use SQLite", "--agent", "codex"])
    cli.main(["note", "fact", "Port is 1234", "--agent", "cursor"])
    capsys.readouterr()
    assert cli.main(["status"]) == 0
    text = capsys.readouterr().out
    assert cli.main(["status", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert list(data) == ["workspace", "source", "path", "entries", "live", "by_kind", "agents_seen", "plugin_lines"]
    assert f"workspace: {data['workspace']}  (from {data['source']})\npath: {data['path']}\n" in text
    assert f"entries: {data['entries']} ({data['live']} current)\n" in text
    assert data["by_kind"] == {"decision": 1, "fact": 1}
    assert data["agents_seen"] == ["codex", "cursor"]
    assert "clients: codex, cursor" in text
