"""One command that does what SETUP.md used to ask a person to do by hand.

Setup was five steps across three config files, each with its own silent
failure: a bare command name that a GUI-launched client cannot resolve, a
default scope that registers the server in one directory only, a hook file
that is ignored entirely if its JSON is malformed. Anything that fragile gets
skipped, and a product whose capture is not switched on has no product.

Rules this follows, because it edits files the user did not write:

  Plan first. Nothing changes without --apply, and the plan says exactly what.
  Idempotent. Re-running reports "already done" instead of duplicating.
  Back up before touching. Every modified file is copied aside first.
  Refuse rather than guess. A settings file that does not parse is left alone:
  rewriting it would destroy whatever the user had in it.
  Absolute paths. The binary is resolved here, once, so no client has to.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

PLIST_LABEL = "com.liaison.capture"


@dataclass
class Step:
    name: str
    state: str  # todo | done | blocked | manual
    detail: str
    apply: Callable[[], str] | None = None


def _bin_dir() -> Path:
    return Path(sys.executable).parent


def _tool(name: str) -> str:
    """Absolute path to one of our own commands, next to this interpreter."""
    # Windows installs console scripts as NAME.exe in the Scripts folder. For a
    # python.org install that folder is beside, not inside, the interpreter's own.
    for folder in (_bin_dir(), Path(sysconfig.get_path("scripts"))):
        for candidate in (folder / name, folder / f"{name}.exe"):
            if candidate.exists():
                return str(candidate)
    return shutil.which(name) or name


def _backup(path: Path) -> Path | None:
    if not path.exists():
        return None
    dest = path.with_name(f"{path.name}.liaison-bak-{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(path, dest)
    return dest


def _backup_note(*backups: Path | None) -> str:
    names = ", ".join(b.name for b in backups if b)
    return f" (backup: {names})" if names else ""


def _claude_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))


def _claude_json() -> Path:
    """The file `claude mcp add` and `remove` edit. It moves with CLAUDE_CONFIG_DIR."""
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home()) / ".claude.json"


def _codex_dir() -> Path:
    return Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))


# --- Claude Code: MCP server ------------------------------------------------


def _claude_mcp(run: Callable) -> Step:
    if not shutil.which("claude"):
        return Step(
            "Claude Code: register the MCP server",
            "blocked",
            "`claude` is not on PATH. Install Claude Code, or skip this client.",
        )
    registered = _claude_json()
    try:
        servers = (json.loads(registered.read_text()) or {}).get("mcpServers", {})
    except (OSError, ValueError):
        servers = {}
    if "liaison" in servers:
        return Step("Claude Code: register the MCP server", "done", "already registered at user scope")

    def apply() -> str:
        # --scope user is not optional: the default registers the server under
        # the one directory the command was run in, and nowhere else.
        backup = _backup(registered)
        r = run(
            [
                "claude",
                "mcp",
                "add",
                "liaison",
                "--scope",
                "user",
                "--env",
                "LIAISON_AGENT=claude-code",
                "--",
                _tool("liaison-mcp"),
            ]
        )
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout or "claude mcp add failed").strip())
        return "registered at user scope" + _backup_note(backup)

    return Step(
        "Claude Code: register the MCP server",
        "todo",
        f"claude mcp add liaison --scope user -- {_tool('liaison-mcp')}",
        apply,
    )


# --- OpenCode: MCP server ---------------------------------------------------
# OpenCode has its own `mcp add`, which knows where its config lives and how it is
# laid out (mcp.servers.<name> in v2), so setup asks it rather than editing the file.
# Capture needs no hook: the scheduled scan reads OpenCode's database (opencode.py).


def _opencode_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "opencode"


# `opencode mcp add --global` writes to opencode.json if it exists, else to an
# existing opencode.jsonc. There is no `opencode mcp remove`.
_OPENCODE_FILES = ("opencode.json", "opencode.jsonc")


def _opencode_mcp(run: Callable) -> Step:
    name = "OpenCode: register the MCP server"
    if not shutil.which("opencode"):
        return Step(name, "blocked", "`opencode` is not on PATH. Install OpenCode, or skip this client.")
    for f in _OPENCODE_FILES:
        try:
            if '"liaison"' in (_opencode_dir() / f).read_text(encoding="utf-8"):
                return Step(name, "done", f"already registered in {f}")
        except OSError:
            pass

    def apply() -> str:
        backups = [_backup(_opencode_dir() / f) for f in _OPENCODE_FILES]
        r = run(
            [
                "opencode",
                "mcp",
                "add",
                "--global",
                "--env",
                "LIAISON_AGENT=opencode",
                "liaison",
                "--",
                _tool("liaison-mcp"),
            ]
        )
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout or "opencode mcp add failed").strip())
        return "registered in OpenCode's global config" + _backup_note(*backups)

    return Step(name, "todo", f"opencode mcp add --global liaison -- {_tool('liaison-mcp')}", apply)


# --- Claude Code: Stop hook -------------------------------------------------


def _stop_hook_command() -> str:
    """Claude Code runs hooks through a shell (Git Bash on Windows), so the path is quoted
    when it has a space and written with forward slashes on Windows."""
    exe = str(_tool("liaison"))
    if sys.platform == "win32":
        exe = exe.replace("\\", "/")
    if " " in exe or sys.platform == "win32":
        exe = f'"{exe}"'
    return f"{exe} capture --quiet"


def _claude_hook() -> Step:
    name = "Claude Code: capture after every turn (Stop hook)"
    if not (shutil.which("claude") or _claude_dir().is_dir()):
        return Step(name, "blocked", f"`claude` is not on PATH and {_claude_dir()} does not exist; skip this client.")
    path = _claude_dir() / "settings.json"
    data: dict = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig")) or {}
        except ValueError:
            return Step(
                name,
                "blocked",
                f"{path} is not valid JSON, so it was left alone. A malformed "
                "settings file is ignored entirely by Claude Code; fix it first.",
            )
        if not isinstance(data, dict):
            return Step(name, "blocked", f"{path} is not a JSON object; left alone.")

    for group in (data.get("hooks") or {}).get("Stop", []) or []:
        for hook in (group or {}).get("hooks", []) or []:
            if "liaison" in str(hook.get("command", "")) and "capture" in str(hook.get("command", "")):
                return Step(name, "done", "already installed")

    def apply() -> str:
        backup = _backup(path)
        data.setdefault("hooks", {}).setdefault("Stop", []).append(
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": _stop_hook_command(),
                        "async": True,  # a backup must never make anyone wait for a turn
                        "timeout": 30,
                    }
                ]
            }
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return f"added to {path}" + (f" (backup: {backup.name})" if backup else "")

    return Step(name, "todo", f"add a Stop hook running `{_stop_hook_command()}` to {path}", apply)


# --- Codex and Grok Build: a TOML block -------------------------------------


def _toml_block(agent: str) -> str:
    return (
        f"\n[mcp_servers.liaison]\ncommand = {json.dumps(str(_tool('liaison-mcp')))}\n"
        f'env = {{ LIAISON_AGENT = "{agent}" }}\n'
    )


def _replace_text(path: Path, text: str) -> None:
    """Write through a temp file, keeping the file's mode (it can hold tokens) and
    any symlink that points at it."""
    target = path.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    if target.exists():
        shutil.copymode(target, tmp)
    os.replace(tmp, target)


# --- Codex ------------------------------------------------------------------


def _codex() -> Step:
    name = "Codex: register the MCP server"
    cfg = _codex_dir() / "config.toml"
    if not _codex_dir().is_dir():
        return Step(name, "blocked", f"{_codex_dir()} does not exist; Codex is not installed here.")
    text = cfg.read_text(encoding="utf-8") if cfg.exists() else ""
    if "[mcp_servers.liaison]" in text:
        return Step(name, "done", "already in config.toml")

    block = _toml_block("codex")

    def apply() -> str:
        backup = _backup(cfg)
        cfg.write_text(text.rstrip("\n") + "\n" + block, encoding="utf-8")
        return f"appended to {cfg}" + (f" (backup: {backup.name})" if backup else "")

    return Step(name, "todo", f"append [mcp_servers.liaison] to {cfg}", apply)


# --- Grok Build -------------------------------------------------------------
# `grok mcp add` documents no way to set an environment variable, so the entry is
# written directly. Grok also loads ~/.claude.json, so without a native entry its
# notes would carry Claude Code's LIAISON_AGENT. config.toml wins over that file.


def _grok_dir() -> Path:
    return Path(os.environ.get("GROK_HOME") or Path.home() / ".grok")


def _grok() -> Step:
    name = "Grok Build: register the MCP server"
    if not (shutil.which("grok") or _grok_dir().is_dir()):
        return Step(name, "blocked", f"`grok` is not on PATH and {_grok_dir()} does not exist; skip this client.")
    cfg = _grok_dir() / "config.toml"
    if cfg.exists() and "[mcp_servers.liaison]" in cfg.read_text(encoding="utf-8"):
        return Step(name, "done", "already in config.toml")

    def apply() -> str:
        text = cfg.read_text(encoding="utf-8") if cfg.exists() else ""
        backup = _backup(cfg)
        _replace_text(cfg, text.rstrip("\n") + "\n" + _toml_block("grok"))
        return f"appended to {cfg}" + (f" (backup: {backup.name})" if backup else "")

    return Step(name, "todo", f"append [mcp_servers.liaison] to {cfg}", apply)


# --- the scan that covers clients with no hook ------------------------------


def _plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{PLIST_LABEL}.plist"


def _plist() -> str:
    log = Path.home() / ".liaison" / "capture.log"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>{PLIST_LABEL}</string>
    <key>ProgramArguments</key>
    <array>
        <string>{_tool("liaison")}</string>
        <string>capture</string>
        <string>--all</string>
    </array>
    <key>StartInterval</key><integer>120</integer>
    <key>RunAtLoad</key><true/>
    <key>StandardOutPath</key><string>{log}</string>
    <key>StandardErrorPath</key><string>{log}</string>
    <key>ProcessType</key><string>Background</string>
    <key>LowPriorityIO</key><true/>
    <key>Nice</key><integer>5</integer>
</dict>
</plist>
"""


TASK_NAME = "LiaisonCapture"
_TIMER = "liaison-capture"


def _win_task_command() -> str:
    """What the scheduled task runs. pythonw has no console, so the task does not
    flash a window on screen every two minutes; the console script is the fallback."""
    pyw = _bin_dir() / "pythonw.exe"
    if pyw.exists():
        return f'"{pyw}" -m liaison.cli capture --all --quiet'
    return f'"{_tool("liaison")}" capture --all --quiet'


def _systemd_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd" / "user"


def _systemd_units() -> tuple[str, str]:
    service = (
        "[Unit]\nDescription=Liaison: capture recent AI conversations into the local store\n\n"
        "[Service]\nType=oneshot\n"
        f"ExecStart={_tool('liaison')} capture --all --quiet\n"
        "TimeoutStartSec=300\nUMask=0077\nNoNewPrivileges=true\nNice=10\n"
    )
    timer = (
        "[Unit]\nDescription=Liaison: capture conversations every 2 minutes\n\n"
        "[Timer]\nOnBootSec=1min\nOnUnitInactiveSec=2min\nAccuracySec=15s\n\n"
        "[Install]\nWantedBy=timers.target\n"
    )
    return service, timer


def _scheduled_scan(run: Callable) -> Step:
    name = "Scheduled scan (covers clients with no hook, e.g. Codex)"
    if sys.platform == "win32":
        queried = run(["schtasks", "/Query", "/TN", TASK_NAME])
        if getattr(queried, "returncode", 1) == 0:
            return Step(name, "done", f"scheduled task {TASK_NAME} already exists")
        command = _win_task_command()

        def apply_win() -> str:
            r = run(["schtasks", "/Create", "/SC", "MINUTE", "/MO", "2", "/TN", TASK_NAME, "/TR", command, "/F"])
            if r.returncode != 0:
                raise RuntimeError((r.stderr or r.stdout or "schtasks /Create failed").strip())
            return f"scheduled task {TASK_NAME} created; runs every 2 minutes as you"

        return Step(name, "todo", f"create scheduled task {TASK_NAME} (every 2 minutes, as you): {command}", apply_win)
    if sys.platform != "darwin":
        if not shutil.which("systemctl"):
            command = f"{_tool('liaison')} capture --all"
            if shutil.which("crontab"):
                return Step(name, "manual", f"add to crontab:  */2 * * * * {command}")
            return Step(
                name,
                "manual",
                f"background scan was not scheduled: systemctl and crontab are unavailable. Run `{command}` manually.",
            )
        unit_dir = _systemd_dir()
        if (unit_dir / f"{_TIMER}.timer").exists():
            return Step(name, "done", f"{_TIMER}.timer already installed")

        def apply_systemd() -> str:
            service, timer = _systemd_units()
            unit_dir.mkdir(parents=True, exist_ok=True)
            (unit_dir / f"{_TIMER}.service").write_text(service, encoding="utf-8")
            (unit_dir / f"{_TIMER}.timer").write_text(timer, encoding="utf-8")
            for cmd in (
                ["systemctl", "--user", "daemon-reload"],
                ["systemctl", "--user", "enable", "--now", f"{_TIMER}.timer"],
            ):
                r = run(cmd)
                if r.returncode != 0:
                    raise RuntimeError((r.stderr or r.stdout or " ".join(cmd) + " failed").strip())
            return f"installed {_TIMER}.timer (every 2 minutes) and started it"

        return Step(name, "todo", f"install {_TIMER}.timer in {unit_dir} (every 2 minutes) and start it", apply_systemd)
    path = _plist_path()
    if path.exists():
        return Step(name, "done", f"{path.name} already installed")

    def apply() -> str:
        path.parent.mkdir(parents=True, exist_ok=True)
        (Path.home() / ".liaison").mkdir(parents=True, exist_ok=True)
        path.write_text(_plist(), encoding="utf-8")
        r = run(["launchctl", "load", str(path)])
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout or "launchctl load failed").strip())
        return f"installed {path.name}; runs every 2 minutes"

    return Step(name, "todo", f"install {path} (every 2 minutes) and load it", apply)


# --- driver -----------------------------------------------------------------


def _default_run(cmd: list[str]):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=60)


def build_plan(run: Callable = _default_run) -> list[Step]:
    steps = [_claude_mcp(run), _claude_hook(), _codex(), _grok()]
    return [*steps, _opencode_mcp(run), _scheduled_scan(run)]


def execute(steps: list[Step]) -> list[tuple[Step, str, bool]]:
    """Run every todo step. One failure must not stop the others."""
    out = []
    for s in steps:
        if s.state != "todo" or not s.apply:
            out.append((s, s.detail, True))
            continue
        try:
            out.append((s, s.apply(), True))
        except Exception as exc:
            out.append((s, str(exc), False))
    return out


# --- removal ----------------------------------------------------------------
# The exact inverse of the above, with the same rules. Nothing here ever touches
# ~/.liaison: taking the plumbing out must not cost anyone their context.


def _is_ours(command: str) -> bool:
    return "liaison" in command and "capture" in command


def _remove_claude_mcp(run: Callable) -> Step:
    name = "Claude Code: unregister the MCP server"
    if not shutil.which("claude"):
        return Step(name, "blocked", "`claude` is not on PATH; nothing to remove through it.")
    try:
        servers = (json.loads(_claude_json().read_text()) or {}).get("mcpServers", {})
    except (OSError, ValueError):
        servers = {}
    if "liaison" not in servers:
        return Step(name, "done", "not registered")

    def apply() -> str:
        backup = _backup(_claude_json())
        r = run(["claude", "mcp", "remove", "liaison", "--scope", "user"])
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout or "claude mcp remove failed").strip())
        return "unregistered" + _backup_note(backup)

    return Step(name, "todo", "claude mcp remove liaison --scope user", apply)


def _remove_claude_hook() -> Step:
    name = "Claude Code: remove the capture hook"
    path = _claude_dir() / "settings.json"
    if not path.exists():
        return Step(name, "done", "no settings file")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig")) or {}
    except ValueError:
        return Step(name, "blocked", f"{path} is not valid JSON, so it was left alone.")
    stop = (data.get("hooks") or {}).get("Stop") or []
    if not any(_is_ours(str(h.get("command", ""))) for g in stop for h in (g or {}).get("hooks", []) or []):
        return Step(name, "done", "no liaison hook present")

    def apply() -> str:
        backup = _backup(path)
        kept = []
        for group in data["hooks"]["Stop"]:
            hooks = [h for h in (group or {}).get("hooks", []) or [] if not _is_ours(str(h.get("command", "")))]
            if hooks:
                kept.append({**group, "hooks": hooks})
        if kept:
            data["hooks"]["Stop"] = kept
        else:
            del data["hooks"]["Stop"]
            if not data["hooks"]:
                del data["hooks"]
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return f"removed from {path}" + (f" (backup: {backup.name})" if backup else "")

    return Step(name, "todo", f"remove liaison's Stop hook from {path}; your other hooks stay", apply)


def _strip_toml_block(text: str) -> str:
    """Drop [mcp_servers.liaison] and any sub-tables, leaving every other line alone."""
    out, skipping = [], False
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("["):
            skipping = stripped.startswith("[mcp_servers.liaison]") or stripped.startswith("[mcp_servers.liaison.")
        if not skipping:
            out.append(line)
    return "".join(out).rstrip("\n") + "\n" if out else ""


def _remove_codex() -> Step:
    name = "Codex: remove the MCP server"
    cfg = _codex_dir() / "config.toml"
    if not cfg.exists() or "[mcp_servers.liaison" not in cfg.read_text(encoding="utf-8"):
        return Step(name, "done", "not configured")

    def apply() -> str:
        backup = _backup(cfg)
        cfg.write_text(_strip_toml_block(cfg.read_text(encoding="utf-8")), encoding="utf-8")
        return f"removed from {cfg}" + (f" (backup: {backup.name})" if backup else "")

    return Step(name, "todo", f"remove [mcp_servers.liaison] from {cfg}; the rest of the file stays", apply)


def _remove_grok() -> Step:
    name = "Grok Build: remove the MCP server"
    cfg = _grok_dir() / "config.toml"
    if not cfg.exists() or "[mcp_servers.liaison" not in cfg.read_text(encoding="utf-8"):
        return Step(name, "done", "not configured")

    def apply() -> str:
        backup = _backup(cfg)
        _replace_text(cfg, _strip_toml_block(cfg.read_text(encoding="utf-8")))
        return f"removed from {cfg}" + (f" (backup: {backup.name})" if backup else "")

    return Step(name, "todo", f"remove [mcp_servers.liaison] from {cfg}; the rest of the file stays", apply)


def _parse_jsonc(text: str):
    """Read JSON that may have comments and trailing commas. For looking only."""
    string = r'("(?:\\.|[^"\\])*")'
    for noise in (r"//[^\n]*|/\*.*?\*/", r",(?=\s*[}\]])"):
        text = re.sub(f"{string}|{noise}", lambda m: m[1] or "", text, flags=re.DOTALL)
    return json.loads(text)


def _remove_opencode_from(cfg: Path) -> Step | None:
    """The step for one OpenCode config file, or None if Liaison is not in it."""
    name = "OpenCode: remove the MCP server"
    try:
        text = cfg.read_text(encoding="utf-8-sig")
    except OSError:
        return None
    try:
        data = _parse_jsonc(text) or {}
    except ValueError:
        return Step(name, "blocked", f"{cfg} could not be parsed, so it was left alone.")
    mcp = data.get("mcp") or {}
    # OpenCode 2 nests servers under mcp.servers; earlier configs put them directly under mcp.
    homes = [h for h in (mcp.get("servers"), mcp) if h and "liaison" in h]
    if not homes:
        return None
    try:
        json.loads(text)
    except ValueError:
        # Rewriting would drop the comments, so this one is the user's to edit.
        return Step(
            name,
            "blocked",
            f"{cfg} has comments or trailing commas. Remove the `liaison` entry under `mcp` by hand from {cfg}",
        )

    def apply() -> str:
        backup = _backup(cfg)
        for servers in homes:
            del servers["liaison"]
        if mcp.get("servers") == {}:
            del mcp["servers"]
        if not mcp:
            del data["mcp"]
        _replace_text(cfg, json.dumps(data, indent=2) + "\n")
        return f"removed from {cfg}" + _backup_note(backup)

    return Step(name, "todo", f"remove liaison from {cfg}; the rest of the file stays", apply)


def _remove_opencode() -> list[Step]:
    steps = [s for f in _OPENCODE_FILES if (s := _remove_opencode_from(_opencode_dir() / f))]
    return steps or [Step("OpenCode: remove the MCP server", "done", "not configured")]


def _remove_scan(run: Callable) -> Step:
    name = "Scheduled scan: stop and remove"
    if sys.platform == "win32":
        if getattr(run(["schtasks", "/Query", "/TN", TASK_NAME]), "returncode", 1) != 0:
            return Step(name, "done", "not installed")

        def apply_win() -> str:
            r = run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"])
            if r.returncode != 0:
                raise RuntimeError((r.stderr or r.stdout or "schtasks /Delete failed").strip())
            return f"deleted scheduled task {TASK_NAME}"

        return Step(name, "todo", f"delete scheduled task {TASK_NAME}", apply_win)
    if sys.platform != "darwin":
        timer = _systemd_dir() / f"{_TIMER}.timer"
        if not timer.exists():
            return Step(
                name,
                "manual" if not shutil.which("systemctl") else "done",
                "remove the `liaison capture --all` line from your crontab"
                if not shutil.which("systemctl")
                else "not installed",
            )

        def apply_systemd() -> str:
            run(["systemctl", "--user", "disable", "--now", f"{_TIMER}.timer"])  # already stopped is fine
            for f in (timer, timer.with_suffix(".service")):
                f.unlink(missing_ok=True)
            run(["systemctl", "--user", "daemon-reload"])
            return f"stopped and removed {_TIMER}.timer"

        return Step(name, "todo", f"stop and remove {_TIMER}.timer from {timer.parent}", apply_systemd)
    path = _plist_path()
    if not path.exists():
        return Step(name, "done", "not installed")

    def apply() -> str:
        run(["launchctl", "unload", str(path)])  # already-unloaded is not an error
        path.unlink()
        return f"unloaded and deleted {path.name}"

    return Step(name, "todo", f"launchctl unload, then delete {path}", apply)


def build_removal_plan(run: Callable = _default_run) -> list[Step]:
    steps = [_remove_claude_mcp(run), _remove_claude_hook(), _remove_codex(), _remove_grok()]
    return [*steps, *_remove_opencode(), _remove_scan(run)]


# --- what is registered, read-only ------------------------------------------
# For `liaison doctor`. Nothing here writes, and no env value is ever returned.


def _toml_string(value: str) -> str:
    """The string at the start of a TOML value, basic or literal. Empty if it is neither."""
    m = re.match(r"""\s*("(?:\\.|[^"\\])*"|'[^']*')""", value)
    if not m:
        return ""
    if m[1].startswith("'"):
        return m[1][1:-1]
    try:
        return json.loads(m[1])
    except ValueError:
        return m[1][1:-1]


def _toml_entry(text: str) -> dict | None:
    """The command and env names of [mcp_servers.liaison], or None if there is no such table.

    Python 3.10 has no TOML parser, and this needs only these two keys.
    """
    entry: dict = {"command": "", "env": set()}
    table, found = "", False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            table = line.split("]")[0].lstrip("[")
            found = found or table == "mcp_servers.liaison" or table.startswith("mcp_servers.liaison.")
            continue
        key, eq, value = line.partition("=")
        key = key.strip()
        if not eq or key.startswith("#"):
            continue
        if table == "mcp_servers.liaison":
            if key == "command":
                entry["command"] = _toml_string(value)
            elif key == "env":
                entry["env"].update(re.findall(r"""[{,]\s*["']?([\w-]+)["']?\s*=""", value))
            elif key.startswith("env."):
                entry["env"].add(key[4:])
        elif table == "mcp_servers.liaison.env":
            entry["env"].add(key)
    return entry if found else None


def _table(value) -> dict:
    """`value` as a JSON object. A missing one is empty; any other type is a config we cannot read."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("not a JSON object")
    return value


def _json_entry(server, env_key: str = "env") -> dict:
    server = _table(server)
    command = server.get("command")
    if isinstance(command, list):  # OpenCode puts the program and its arguments together
        command = command[0] if command else ""
    env = _table(server.get(env_key))
    return {"command": str(command or ""), "env": {k for k, v in env.items() if v}}


def _mcp_servers(text: str, scope: str, parse: Callable = _parse_jsonc) -> list:
    """(scope, entry) for `mcpServers.liaison`."""
    servers = _table(_table(parse(text)).get("mcpServers"))
    return [(scope, _json_entry(servers["liaison"]))] if "liaison" in servers else []


def _claude_user(text: str, folders: tuple[Path, ...]) -> list:
    """User scope, plus the local scope of the folder we are standing in."""
    found = _mcp_servers(text, "user", json.loads)
    projects = _table(_table(json.loads(text)).get("projects"))
    for folder in dict.fromkeys(str(f) for f in folders):
        servers = _table(_table(projects.get(folder)).get("mcpServers"))
        if "liaison" in servers:
            found.append(("local", _json_entry(servers["liaison"])))
    return found


def _opencode_servers(text: str) -> list:
    mcp = _table(_table(_parse_jsonc(text)).get("mcp"))
    for home in (_table(mcp.get("servers")), mcp):
        if "liaison" in home:
            return [("user", _json_entry(home["liaison"], "environment"))]
    return []


def _toml_servers(text: str, scope: str) -> list:
    entry = _toml_entry(text)
    return [(scope, entry)] if entry else []


def _entry_warnings(entry: dict) -> list[str]:
    warnings = []
    if "LIAISON_AGENT" not in entry["env"]:
        warnings.append("LIAISON_AGENT is not set, so notes will not say which client wrote them")
    command = entry["command"]
    if not command:
        warnings.append("no command is set")
    elif "$" in command:
        pass  # the client expands variables; we cannot
    elif os.path.isabs(command):
        if not (os.path.exists(command) or shutil.which(command)):
            warnings.append(f"command path does not exist: {command}")
    elif os.path.basename(command) == command and not shutil.which(command):
        warnings.append(f"command is not on PATH: {command}")
    return warnings


def client_registrations(project: Path) -> list[dict]:
    """For each client Liaison knows: is the MCP server registered, and in which file.

    `state` is registered, not_registered, not_found or unreadable. `project` is the
    folder whose project-level config files count too.
    """
    home = Path.home()
    folders = (project, Path.cwd())

    def user(text: str) -> list:
        return _claude_user(text, folders)

    def servers(scope: str) -> Callable:
        return lambda text: _mcp_servers(text, scope)

    def toml(scope: str) -> Callable:
        return lambda text: _toml_servers(text, scope)

    clients = [
        (
            "claude-code",
            "Claude Code",
            bool(shutil.which("claude")) or _claude_dir().is_dir() or _claude_json().is_file(),
            [(_claude_json(), user), (project / ".mcp.json", servers("project"))],
        ),
        (
            "codex",
            "Codex",
            bool(shutil.which("codex")) or _codex_dir().is_dir(),
            [(_codex_dir() / "config.toml", toml("user"))],
        ),
        (
            "grok",
            "Grok Build",
            bool(shutil.which("grok")) or _grok_dir().is_dir(),
            [(_grok_dir() / "config.toml", toml("user")), (project / ".grok" / "config.toml", toml("project"))],
        ),
        (
            "opencode",
            "OpenCode",
            bool(shutil.which("opencode")) or _opencode_dir().is_dir(),
            [(_opencode_dir() / f, _opencode_servers) for f in _OPENCODE_FILES],
        ),
        (
            "cursor",
            "Cursor",
            bool(shutil.which("cursor") or shutil.which("cursor-agent")) or (home / ".cursor").is_dir(),
            [(home / ".cursor" / "mcp.json", servers("user")), (project / ".cursor" / "mcp.json", servers("project"))],
        ),
        (
            "gemini-cli",
            "Gemini CLI",
            bool(shutil.which("gemini")) or (home / ".gemini").is_dir(),
            [
                (home / ".gemini" / "settings.json", servers("user")),
                (project / ".gemini" / "settings.json", servers("project")),
            ],
        ),
    ]
    out = []
    for client, label, installed, files in clients:
        registrations, unreadable, seen = [], [], set()
        for path, read in files:
            try:
                # Standing in the home folder, the user and project file are one file.
                real = path.resolve()
                if real in seen:
                    continue
                seen.add(real)
                found = read(path.read_text(encoding="utf-8-sig"))
            except (FileNotFoundError, NotADirectoryError):
                continue
            except (OSError, ValueError, RecursionError):
                unreadable.append(str(path))
                continue
            for scope, entry in found:
                registrations.append(
                    {
                        "path": str(path),
                        "scope": scope,
                        "command": entry["command"],
                        "warnings": _entry_warnings(entry),
                    }
                )
        if registrations:
            state = "registered"
        elif unreadable:
            state = "unreadable"
        else:
            state = "not_registered" if installed else "not_found"
        out.append(
            {"client": client, "name": label, "state": state, "registrations": registrations, "unreadable": unreadable}
        )
    return out
