#!/usr/bin/env python3
"""Fresh install driver: runs INSIDE a clean container, never on a developer machine.

`scripts/fresh-install-test.sh` starts a container from a bare image, mounts this file, the
built distributions and the fixtures read-only, and runs this driver as an ordinary
(non-root) user. Nothing of the host is visible: no home directory, no LIAISON_* variables,
no prior client configuration.

Modes
    run       the orchestrator (standard library only, any Python 3.10+). It installs the
              package three ways (scenario a), runs the sdist test suite (scenario f), and
              starts the scenarios that need the installed package (b, c, d, e, g) with the
              interpreter of the freshly installed environment.
    scenario  one scenario, started by `run` with the installed interpreter. It talks to
              `liaison-mcp` with the real `mcp` SDK client.
    report    turns the per-image results written by the shell script into report.md and
              report.json. Standard library only.

Everything the container prints is the log. The result of a `run` is also printed between two
marker lines so the shell script can pick it up without any mount to carry it.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
import urllib.request
from pathlib import Path

BEGIN = "@@FRESH-INSTALL-RESULT-BEGIN@@"
END = "@@FRESH-INSTALL-RESULT-END@@"

EXPECTED_TOOLS = [
    "liaison_handoff",
    "liaison_note",
    "liaison_resume",
    "liaison_search",
    "liaison_status",
    "liaison_supersede",
]
SCENARIOS = {
    "a": "Install from the built wheel: pip in a venv, pipx, uv tool",
    "b": "Command line basics: --help, doctor, plugins, status",
    "c": "liaison setup: dry run, apply, idempotence, clients that are absent, unknown names",
    "d": "MCP server over stdio, all six tools, driven with the real mcp client",
    "e": "End to end: capture a transcript, resume from a second client, survive a killed session",
    "f": "Full pytest suite from the sdist, with an empty HOME",
    "g": "Negative cases: bad input, read-only storage, corruption, concurrent writers, odd text",
}
ORDER = ["a", "b", "c", "d", "e", "f", "g"]
TIMEOUT_SECONDS = 900

# Environment variables that would make a machine less than pristine. They are removed from
# every child process so a stray one in the container cannot leak into a result.
SCRUBBED_PREFIXES = ("LIAISON_", "CLAUDE", "CODEX_", "OPENCODE_", "CURSOR_", "PIPX_", "UV_", "XDG_")
SCRUBBED_NAMES = {"VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME", "HOME", "USER", "LOGNAME"}


# --------------------------------------------------------------------------------------
# Logging and results
# --------------------------------------------------------------------------------------


def log(message: str = "") -> None:
    print(message, flush=True)


def clip(text: str, limit: int = 1400) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n... [{len(text) - limit} characters omitted] ...\n{text[-half:]}"


def one_line(text: str, limit: int = 220) -> str:
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[: limit - 3] + "..."


class Scenario:
    """Collects the checks of one scenario and prints them as they happen."""

    def __init__(self, sid: str):
        self.sid = sid
        self.title = SCENARIOS[sid]
        self.checks: list[dict] = []
        self.started = time.monotonic()
        log(f"\n== scenario ({sid}) {self.title}")

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        self.checks.append({"name": name, "status": "pass" if ok else "fail", "detail": clip(str(detail), 1600)})
        if ok:
            log(f"  ok    {name}" + (f"  [{one_line(detail, 120)}]" if detail else ""))
        else:
            log(f"  FAIL  {name}")
            if detail:
                log("        " + clip(str(detail), 1600).replace("\n", "\n        "))
        return ok

    def skip(self, name: str, reason: str) -> None:
        self.checks.append({"name": name, "status": "skipped", "detail": reason})
        log(f"  SKIP  {name}: {reason}")

    def info(self, name: str, detail: str) -> None:
        self.checks.append({"name": name, "status": "info", "detail": clip(str(detail), 1600)})
        log(f"  info  {name}: {one_line(detail, 300)}")

    def finish(self) -> dict:
        statuses = [c["status"] for c in self.checks]
        if "fail" in statuses:
            status = "fail"
        elif "pass" in statuses:
            status = "pass"
        else:
            status = "skipped"
        duration = round(time.monotonic() - self.started, 1)
        log(f"-- scenario ({self.sid}) {status.upper()} in {duration}s")
        return {
            "id": self.sid,
            "title": self.title,
            "status": status,
            "duration_seconds": duration,
            "passed": statuses.count("pass"),
            "failed": statuses.count("fail"),
            "skipped": statuses.count("skipped"),
            "checks": self.checks,
        }


def guarded(sc: Scenario, func, *args, label: str = "") -> None:
    """Run one part of a scenario. A crash is a failed check, never a lost scenario."""
    try:
        func(sc, *args)
    except Exception:
        sc.check(f"{label or func.__name__} ran to the end", False, traceback.format_exc())


class Out:
    def __init__(self, code: int, out: str, err: str, seconds: float):
        self.code, self.out, self.err, self.seconds = code, out, err, seconds

    @property
    def text(self) -> str:
        return (self.out + ("\n" + self.err if self.err else "")).strip()


def run(cmd, env, cwd=None, stdin: str | bytes | None = None, timeout: int = 300, show: bool = True) -> Out:
    """Run one command, log it with an excerpt of its output, and never raise on a bad exit."""
    shown = " ".join(str(c) if not isinstance(c, bytes) else c.decode("utf-8", "replace") for c in cmd)
    log(f"  $ {clip(shown, 300)}")
    started = time.monotonic()
    feed: dict = {"input": stdin.encode("utf-8") if isinstance(stdin, str) else stdin}
    if stdin is None:
        feed = {"stdin": subprocess.DEVNULL}
    try:
        proc = subprocess.run(cmd, env=env, cwd=cwd, capture_output=True, timeout=timeout, **feed)
        code, out, err = proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as exc:
        code, out, err = 124, exc.stdout or b"", (exc.stderr or b"") + b"\n[timed out]"
    result = Out(
        code,
        out.decode("utf-8", "replace"),
        err.decode("utf-8", "replace"),
        round(time.monotonic() - started, 1),
    )
    if show:
        log(f"    exit {code} in {result.seconds}s")
        if result.text:
            log("    | " + clip(result.text, 900).replace("\n", "\n    | "))
    return result


# --------------------------------------------------------------------------------------
# Context
# --------------------------------------------------------------------------------------


class Ctx:
    """Everything a scenario needs to know, passed to child processes as JSON."""

    FIELDS = ("image", "work", "dist", "mode", "version", "fixtures", "base_python", "wheel", "sdist")

    def __init__(self, **values):
        for field in self.FIELDS:
            setattr(self, field, values.get(field))

    def dump(self) -> dict:
        return {field: getattr(self, field) for field in self.FIELDS}

    @property
    def venv(self) -> Path:
        return Path(self.work) / "env"

    @property
    def bin(self) -> Path:
        return self.venv / "bin"

    def home(self, name: str) -> Path:
        path = Path(self.work) / f"home-{name}"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def spec(self) -> list[str]:
        """What to hand to an installer: the built wheel, or the name from PyPI."""
        if self.mode == "pypi":
            return [f"liaison-sync=={self.version}" if self.version else "liaison-sync"]
        return [str(self.wheel)]


def clean_env(home: Path, path_dirs=(), extra: dict | None = None) -> dict:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(SCRUBBED_PREFIXES) and key not in SCRUBBED_NAMES
    }
    env.update({"HOME": str(home), "USER": "user", "LOGNAME": "user", "PYTHONUNBUFFERED": "1"})
    env["PATH"] = os.pathsep.join([*(str(p) for p in path_dirs), os.environ.get("PATH", "")])
    env.update(extra or {})
    return env


def project(home: Path, name: str = "demo-app") -> Path:
    """A project directory with a marker, under the fake home, as a person's checkout would be."""
    directory = home / "work" / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "pyproject.toml").write_text(f'[project]\nname = "{name}"\n', encoding="utf-8")
    return directory


def entries_of(home: Path, workspace: str) -> list[dict]:
    """Every parseable line of a store's log, read without help from the product."""
    log_file = home / ".liaison" / workspace / "entries.jsonl"
    rows = []
    if log_file.exists():
        for line in log_file.read_bytes().decode("utf-8", "replace").splitlines():
            with contextlib.suppress(ValueError):
                row = json.loads(line)
                if isinstance(row, dict):
                    rows.append(row)
    return rows


def mcp_text(result) -> str:
    return "\n".join(getattr(item, "text", "") for item in (getattr(result, "content", None) or []) if item).strip()


def os_name() -> str:
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return platform.platform()


# --------------------------------------------------------------------------------------
# Scenario a: install
# --------------------------------------------------------------------------------------


def installed_versions(python: Path, env: dict) -> dict:
    code = (
        "import importlib.metadata as m, json\n"
        "out = {}\n"
        "for name in ('liaison-sync', 'mcp', 'pydantic', 'pydantic-core', 'pip'):\n"
        "    try:\n"
        "        out[name] = m.version(name)\n"
        "    except m.PackageNotFoundError:\n"
        "        out[name] = None\n"
        "print(json.dumps(out))\n"
    )
    result = run([python, "-c", code], env, show=False)
    try:
        return json.loads(result.out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {}


def wheel_version(ctx: Ctx) -> str | None:
    if ctx.mode == "wheel" and ctx.wheel:
        match = re.match(r"liaison_sync-([^-]+)-", Path(ctx.wheel).name)
        return match.group(1) if match else None
    return ctx.version


def eof_exit(sc: Scenario, label: str, command: str, env: dict, cwd: Path) -> None:
    """`liaison-mcp` reads the client from stdin; with nothing there it must stop by itself."""
    result = run([command], env, cwd=cwd, timeout=60)
    sc.check(f"{label}: liaison-mcp exits cleanly when its client goes away", result.code == 0, result.text)


def scenario_a(ctx: Ctx, sc: Scenario, results: dict) -> None:
    py = ctx.base_python
    leftovers = sorted(key for key in os.environ if key.startswith("LIAISON_"))
    sc.check("no LIAISON_* variable in the container", not leftovers, ", ".join(leftovers))
    sc.check("running as an ordinary user, not root", os.getuid() != 0, f"uid {os.getuid()}")
    pristine = [name for name in (".liaison", ".claude", ".codex", ".config") if (Path.home() / name).exists()]
    sc.check("no prior liaison or client configuration in the home directory", not pristine, ", ".join(pristine))
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        packages = subprocess.run(
            ["dpkg-query", "-W", "-f", "${Package} ${Version}\n", "python3", "python3-venv", "python3-pip"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if packages.returncode == 0 and packages.stdout.strip():
            sc.info("system packages", packages.stdout.strip().replace("\n", "; "))

    # The README's three flows, with the wheel in place of the PyPI name.
    # 1. pip, in a virtual environment: this is the environment every later scenario uses.
    home = ctx.home("a-pip")
    env = clean_env(home)
    made = run([py, "-m", "venv", ctx.venv], env)
    sc.check("python -m venv creates an environment", made.code == 0, made.text)
    installed = run(
        [ctx.bin / "python", "-m", "pip", "install", "--disable-pip-version-check", *ctx.spec()], env, timeout=600
    )
    sc.check("pip install of the package into the venv succeeds", installed.code == 0, installed.text)
    versions = installed_versions(ctx.bin / "python", env)
    results["versions"] = versions
    want = wheel_version(ctx)
    sc.check(
        "installed liaison-sync version matches the artifact",
        bool(versions.get("liaison-sync")) and (want is None or versions.get("liaison-sync") == want),
        f"installed {versions.get('liaison-sync')}, expected {want or 'any'}",
    )
    sc.info(
        "dependency versions",
        f"mcp {versions.get('mcp')}, pydantic {versions.get('pydantic')}, pip {versions.get('pip')}",
    )
    cwd = project(home)
    env_path = clean_env(home, [ctx.bin])
    version = run(["liaison", "--version"], env_path, cwd=cwd)
    sc.check(
        "`liaison --version` prints the installed version",
        version.code == 0 and f"liaison {want or ''}" in version.text,
        version.text,
    )
    sc.check(
        "both console scripts were installed",
        all((ctx.bin / name).exists() for name in ("liaison", "liaison-mcp")),
        ", ".join(sorted(p.name for p in ctx.bin.glob("liaison*"))),
    )
    eof_exit(sc, "venv", "liaison-mcp", env_path, cwd)

    # 2. Bare `pip install`, with no environment of our own, as a first-time reader might type it.
    home = ctx.home("a-barepip")
    env = clean_env(home, [home / ".local" / "bin"])
    bare = run([py, "-m", "pip", "install", "--disable-pip-version-check", *ctx.spec()], env, timeout=600)
    if bare.code == 0:
        shown = run(["liaison", "--version"], env, cwd=project(home))
        sc.check("bare `pip install` (user site) installs a working `liaison`", shown.code == 0, shown.text)
    elif "externally-managed-environment" in bare.text:
        sc.check(
            "bare `pip install` is refused with the operating system's own explanation (PEP 668)",
            True,
            "this image marks its Python as externally managed, so pip insists on a venv, pipx or uv",
        )
        sc.info(
            "observation",
            "On this image a reader who runs only `pip install liaison-sync` is stopped by the system Python; "
            "the venv, pipx and uv flows work.",
        )
    else:
        sc.check("bare `pip install` succeeds or is refused with a clear reason", False, bare.text)

    # 3 and 4. pipx and uv, each installed the way its documentation says, from PyPI.
    for tool in ("pipx", "uv"):
        guarded(sc, install_with_tool, ctx, tool, results)


def bootstrap_tool(ctx: Ctx, tool: str, home: Path) -> tuple[list[Path], str, str]:
    """Install pipx or uv from PyPI. Returns (PATH dirs, method, failure text)."""
    py = ctx.base_python
    env = clean_env(home, [home / ".local" / "bin"])
    tried = run([py, "-m", "pip", "install", "--user", "--disable-pip-version-check", tool], env, timeout=600)
    if tried.code == 0:
        return [home / ".local" / "bin"], "python -m pip install --user", ""
    if "externally-managed-environment" in tried.text:
        helper = Path(ctx.work) / f"tools-{tool}"
        made = run([py, "-m", "venv", helper], env)
        if made.code == 0:
            got = run(
                [helper / "bin" / "python", "-m", "pip", "install", "--disable-pip-version-check", tool],
                env,
                timeout=600,
            )
            if got.code == 0:
                return (
                    [helper / "bin", home / ".local" / "bin"],
                    "pip in a helper venv (pip --user is refused by PEP 668)",
                    "",
                )
            return [], "", got.text
        return [], "", made.text
    return [], "", tried.text


def install_with_tool(sc: Scenario, ctx: Ctx, tool: str, results: dict) -> None:
    home = ctx.home(f"a-{tool}")
    dirs, method, failure = bootstrap_tool(ctx, tool, home)
    if not dirs:
        sc.skip(
            f"{tool} install flow", f"{tool} could not be installed from PyPI in this image: {one_line(failure, 300)}"
        )
        return
    env = clean_env(home, dirs)
    shown = run([tool, "--version"], env)
    sc.check(f"{tool} is installed ({method})", shown.code == 0, shown.text)
    found = re.search(r"\d+\.\d+(?:\.\d+)?", shown.text)
    results.setdefault("tools", {})[tool] = found.group(0) if found else ""
    cwd = project(home)
    if tool == "pipx":
        done = run(["pipx", "install", *ctx.spec()], env, timeout=600)
        sc.check("pipx install succeeds", done.code == 0, done.text)
        run(["pipx", "ensurepath"], env)
        listed = run(["pipx", "list"], env)
        sc.check("pipx list shows the package", "liaison-sync" in listed.text, listed.text)
    else:
        done = run(["uv", "tool", "install", *ctx.spec()], env, timeout=600)
        sc.check("uv tool install succeeds", done.code == 0, done.text)
        listed = run(["uv", "tool", "list"], env)
        sc.check("uv tool list shows the package", "liaison-sync" in listed.text, listed.text)
    env = clean_env(home, [home / ".local" / "bin"])
    version = run(["liaison", "--version"], env, cwd=cwd)
    sc.check(f"{tool}: `liaison --version` works", version.code == 0 and "liaison " in version.text, version.text)
    doctor = run(["liaison", "doctor"], env, cwd=cwd)
    sc.check(f"{tool}: `liaison doctor` passes", doctor.code == 0 and "OK" in doctor.text, doctor.text)
    eof_exit(sc, tool, "liaison-mcp", env, cwd)


# --------------------------------------------------------------------------------------
# Scenario b: command line basics
# --------------------------------------------------------------------------------------


def scenario_b(ctx: Ctx, sc: Scenario) -> None:
    home = ctx.home("b")
    cwd = project(home)
    env = clean_env(home, [ctx.bin])

    helped = run(["liaison", "--help"], env, cwd=cwd)
    commands = ["status", "doctor", "brief", "setup", "capture", "note", "search", "plugins", "export"]
    missing = [name for name in commands if name not in helped.text]
    sc.check("`liaison --help` exits 0 and lists the commands", helped.code == 0 and not missing, f"missing: {missing}")

    doctor = run(["liaison", "doctor"], env, cwd=cwd)
    sc.check("`liaison doctor` on a pristine box exits 0", doctor.code == 0, doctor.text)
    for needle in ("python ", "mcp sdk", "liaison-mcp", "workspace   demo-app", "plugins     none installed", "OK --"):
        sc.check(f"doctor output mentions `{needle.strip()}`", needle in doctor.text, doctor.text)
    sc.check("doctor reports no problems", "PROBLEMS" not in doctor.text)

    elsewhere = run(["liaison", "doctor"], env, cwd=home)
    sc.check(
        "doctor started in the home directory exits 1 and says why",
        elsewhere.code == 1 and "not inside a project" in elsewhere.text and "PROBLEMS" in elsewhere.text,
        elsewhere.text,
    )

    off_path = clean_env(home)
    off_path["PATH"] = "/usr/local/bin:/usr/bin:/bin"
    unreachable = run([str(ctx.bin / "liaison"), "doctor"], off_path, cwd=cwd)
    sc.check(
        "doctor without the venv on PATH exits 1 and says liaison-mcp is not on PATH",
        unreachable.code == 1 and "NOT ON PATH" in unreachable.text,
        unreachable.text,
    )

    plugins = run(["liaison", "plugins"], env, cwd=cwd)
    sc.check(
        "`liaison plugins` exits 0 and reports none installed",
        plugins.code == 0 and "No plugins installed" in plugins.text,
        plugins.text,
    )

    status = run(["liaison", "status"], env, cwd=cwd)
    sc.check(
        "`liaison status` exits 0 and shows an empty store for this project",
        status.code == 0 and "workspace: demo-app" in status.text and "entries: 0" in status.text,
        status.text,
    )
    sc.check("read-only commands did not create ~/.liaison", not (home / ".liaison").exists())
    sc.check(
        "no command printed a traceback",
        all("Traceback" not in r.text for r in (helped, doctor, elsewhere, unreachable, plugins, status)),
    )


# --------------------------------------------------------------------------------------
# Scenario c: setup
# --------------------------------------------------------------------------------------


def toml_loads(ctx: Ctx, path: Path) -> dict:
    """Parse a TOML file. Python 3.10 has no tomllib, so a throwaway venv supplies tomli."""
    if sys.version_info >= (3, 11):
        import tomllib

        return tomllib.loads(path.read_text(encoding="utf-8"))
    helper = Path(ctx.work) / "toml-env"
    if not helper.exists():
        env = clean_env(ctx.home("toml"))
        run([ctx.base_python, "-m", "venv", helper], env, show=False)
        run(
            [helper / "bin" / "python", "-m", "pip", "install", "--disable-pip-version-check", "tomli"], env, show=False
        )
    code = "import json, sys, tomli; print(json.dumps(tomli.loads(open(sys.argv[1], encoding='utf-8').read())))"
    got = subprocess.run(
        [str(helper / "bin" / "python"), "-c", code, str(path)], capture_output=True, text=True, timeout=60
    )
    if got.returncode != 0:
        raise ValueError(got.stderr.strip())
    return json.loads(got.stdout)


def stop_hooks(settings: dict) -> list[str]:
    return [h.get("command", "") for g in (settings.get("hooks") or {}).get("Stop", []) for h in g.get("hooks", [])]


def scenario_c(ctx: Ctx, sc: Scenario) -> None:
    home = ctx.home("c")
    cwd = project(home)
    claude_dir, codex_dir = home / "fake-claude", home / "fake-codex"
    claude_dir.mkdir()
    codex_dir.mkdir()
    settings = claude_dir / "settings.json"
    codex_config = codex_dir / "config.toml"
    settings.write_text(
        json.dumps(
            {"theme": "dark", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}, indent=2
        )
        + "\n",
        encoding="utf-8",
    )
    codex_config.write_text(
        'model = "fixture-model"\n\n[mcp_servers.other]\ncommand = "/usr/bin/other"\n', encoding="utf-8"
    )
    env = clean_env(home, [ctx.bin], {"CLAUDE_CONFIG_DIR": str(claude_dir), "CODEX_HOME": str(codex_dir)})

    before = (settings.read_bytes(), codex_config.read_bytes())
    plan = run(["liaison", "setup"], env, cwd=cwd)
    sc.check(
        "`liaison setup` (dry run) exits 0 and says nothing was changed",
        plan.code == 0 and "nothing has been changed" in plan.text,
        plan.text,
    )
    sc.check(
        "dry run left both client files byte for byte unchanged",
        (settings.read_bytes(), codex_config.read_bytes()) == before,
    )
    sc.check("dry run lists the Codex step against the fake CODEX_HOME", str(codex_config) in plan.text, plan.text)
    sc.check(
        "clients that are not installed are named, not hidden",
        "`claude` is not on PATH" in plan.text and "`opencode` is not on PATH" in plan.text,
        plan.text,
    )

    applied = run(["liaison", "setup", "--apply"], env, cwd=cwd)
    sc.check("`liaison setup --apply` exits 0", applied.code == 0, applied.text)
    try:
        data = json.loads(settings.read_text(encoding="utf-8"))
        hooks = stop_hooks(data)
        sc.check("settings.json is still valid JSON after apply", True)
        sc.check(
            "the capture hook was added and points at an absolute path",
            any(h.endswith("liaison capture --quiet") and h.startswith("/") for h in hooks),
            "; ".join(hooks),
        )
        sc.check(
            "the user's own hook and settings survived",
            "echo mine" in hooks and data.get("theme") == "dark",
            json.dumps(data)[:300],
        )
    except ValueError as exc:
        sc.check("settings.json is still valid JSON after apply", False, str(exc))
    try:
        parsed = toml_loads(ctx, codex_config)
        entry = (parsed.get("mcp_servers") or {}).get("liaison") or {}
        sc.check("config.toml is still valid TOML after apply", True)
        sc.check(
            "Codex registration carries an absolute command and LIAISON_AGENT",
            str(entry.get("command", "")).startswith("/") and (entry.get("env") or {}).get("LIAISON_AGENT") == "codex",
            json.dumps(entry),
        )
        sc.check(
            "the user's own Codex settings survived",
            parsed.get("model") == "fixture-model" and "other" in parsed.get("mcp_servers", {}),
            json.dumps(parsed)[:300],
        )
    except (ValueError, OSError) as exc:
        sc.check("config.toml is still valid TOML after apply", False, str(exc))
    backups = sorted(p.name for p in [*claude_dir.glob("*.liaison-bak-*"), *codex_dir.glob("*.liaison-bak-*")])
    sc.check("each modified file was backed up first", len(backups) == 2, ", ".join(backups))

    snapshot = (settings.read_bytes(), codex_config.read_bytes())
    again = run(["liaison", "setup", "--apply"], env, cwd=cwd)
    sc.check("a second `--apply` exits 0", again.code == 0, again.text)
    sc.check("a second `--apply` changes nothing", (settings.read_bytes(), codex_config.read_bytes()) == snapshot)
    sc.check(
        "a second `--apply` reports the steps as already done",
        "already installed" in again.text and "already in config.toml" in again.text,
        again.text,
    )
    sc.check(
        "no new backups were made by the second apply",
        len(list(claude_dir.glob("*.liaison-bak-*"))) == 1 and len(list(codex_dir.glob("*.liaison-bak-*"))) == 1,
    )

    removed = run(["liaison", "setup", "--remove", "--apply"], env, cwd=cwd)
    sc.check("`liaison setup --remove --apply` exits 0", removed.code == 0, removed.text)
    try:
        data = json.loads(settings.read_text(encoding="utf-8"))
        parsed = toml_loads(ctx, codex_config)
        sc.check(
            "removal took only liaison's entries out",
            stop_hooks(data) == ["echo mine"]
            and "liaison" not in parsed.get("mcp_servers", {})
            and "other" in parsed.get("mcp_servers", {}),
            f"{stop_hooks(data)} {list(parsed.get('mcp_servers', {}))}",
        )
    except (ValueError, OSError) as exc:
        sc.check("files are still valid after removal", False, str(exc))

    # A Codex directory that exists without a config file, and one that does not exist at all.
    bare_codex = home / "bare-codex"
    bare_codex.mkdir()
    env_bare = clean_env(home, [ctx.bin], {"CLAUDE_CONFIG_DIR": str(home / "no-claude"), "CODEX_HOME": str(bare_codex)})
    run(["liaison", "setup", "--apply"], env_bare, cwd=cwd)
    try:
        sc.check(
            "an empty CODEX_HOME gets a valid config.toml",
            "liaison" in toml_loads(ctx, bare_codex / "config.toml").get("mcp_servers", {}),
        )
    except (ValueError, OSError) as exc:
        sc.check("an empty CODEX_HOME gets a valid config.toml", False, str(exc))
    missing = home / "no-such-codex"
    env_none = clean_env(home, [ctx.bin], {"CLAUDE_CONFIG_DIR": str(home / "no-claude-2"), "CODEX_HOME": str(missing)})
    none = run(["liaison", "setup", "--apply"], env_none, cwd=cwd)
    sc.check(
        "a client that is not installed gives a clear message, exit 0, and no directory is invented",
        none.code == 0
        and "does not exist; Codex is not installed here" in none.text
        and not missing.exists()
        and "Traceback" not in none.text,
        none.text,
    )

    # A settings file that does not parse must be left exactly as it was.
    broken_dir = home / "broken-claude"
    broken_dir.mkdir()
    (broken_dir / "settings.json").write_text("{ this is not json", encoding="utf-8")
    env_broken = clean_env(home, [ctx.bin], {"CLAUDE_CONFIG_DIR": str(broken_dir), "CODEX_HOME": str(missing)})
    broken = run(["liaison", "setup", "--apply"], env_broken, cwd=cwd)
    sc.check(
        "a malformed settings.json is refused with a clear message and left untouched",
        broken.code == 0
        and "is not valid JSON" in broken.text
        and (broken_dir / "settings.json").read_text(encoding="utf-8") == "{ this is not json"
        and "Traceback" not in broken.text,
        broken.text,
    )

    # Stub clients put on PATH to record exactly what setup asks them to do.
    stubs = home / "stub-bin"
    stubs.mkdir()
    record = home / "stub-calls.txt"
    for name in ("claude", "opencode"):
        stub = stubs / name
        stub.write_text(f'#!/bin/sh\necho "{name} $*" >> "{record}"\nexit 0\n', encoding="utf-8")
        stub.chmod(0o755)
    env_stub = clean_env(
        home, [stubs, ctx.bin], {"CLAUDE_CONFIG_DIR": str(home / "stub-claude"), "CODEX_HOME": str(missing)}
    )
    stubbed = run(["liaison", "setup", "--apply"], env_stub, cwd=cwd)
    calls = record.read_text(encoding="utf-8") if record.exists() else ""
    sc.check(
        "with `claude` and `opencode` present, setup calls their own `mcp add` with absolute paths",
        stubbed.code == 0
        and "claude mcp add liaison --scope user --env LIAISON_AGENT=claude-code --" in calls
        and "opencode mcp add --global --env LIAISON_AGENT=opencode liaison --" in calls
        and str(ctx.bin / "liaison-mcp") in calls,
        calls or stubbed.text,
    )
    sc.info(
        "stub clients",
        "claude and opencode were small shell scripts that only record their arguments; no real client ran",
    )

    # Unknown client names: setup takes no client argument, so a name is a usage error, not a crash.
    for command in (["liaison", "setup", "nosuchclient"], ["liaison", "setup", "--client", "nosuchclient"]):
        bad = run(command, env, cwd=cwd)
        sc.check(
            f"`{' '.join(command[1:])}` exits 2 with a usage message and no traceback",
            bad.code == 2
            and "usage: liaison" in bad.text
            and "unrecognized arguments" in bad.text
            and "Traceback" not in bad.text,
            bad.text,
        )


# --------------------------------------------------------------------------------------
# MCP helpers (scenarios d, e, g)
# --------------------------------------------------------------------------------------


@contextlib.asynccontextmanager
async def mcp_session(ctx: Ctx, home: Path, cwd: Path, extra_env: dict | None = None):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = {"HOME": str(home)}
    env.update(extra_env or {})
    params = StdioServerParameters(command=str(ctx.bin / "liaison-mcp"), args=[], env=env, cwd=str(cwd))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await asyncio.wait_for(session.initialize(), 60)
            session.init_result = init
            yield session


async def tool(session, name: str, **arguments) -> tuple[str, bool]:
    result = await asyncio.wait_for(session.call_tool(name, arguments), 120)
    return mcp_text(result), bool(getattr(result, "isError", False))


def entry_id(text: str) -> str:
    match = re.search(r"`([0-9a-f]{12})`", text)
    return match.group(1) if match else ""


def scenario_d(ctx: Ctx, sc: Scenario) -> None:
    asyncio.run(asyncio.wait_for(scenario_d_async(ctx, sc), TIMEOUT_SECONDS))


async def scenario_d_async(ctx: Ctx, sc: Scenario) -> None:
    home = ctx.home("d")
    cwd = project(home)
    decision_title = "Stream the export row by row"
    decision_body = "The biggest customer has 400000 invoices, and building the file in memory ran out of memory."
    question_title = "Do credit notes belong in the same file as invoices?"
    new_title = "Stream the export in chunks of 1000 rows"
    async with mcp_session(ctx, home, cwd, {"LIAISON_AGENT": "claude-code"}) as s:
        init = s.init_result
        info = getattr(init, "serverInfo", None) or getattr(init, "server_info", None)
        sc.check(
            "initialize succeeds and the server names itself `liaison`",
            getattr(info, "name", "") == "liaison",
            repr(info),
        )
        instructions = getattr(init, "instructions", "") or ""
        sc.check(
            "the server hands the client its usage instructions",
            "liaison_resume" in instructions and "liaison_note" in instructions,
        )

        listed = await asyncio.wait_for(s.list_tools(), 60)
        names = sorted(t.name for t in listed.tools)
        sc.check("exactly the six tools are listed", names == EXPECTED_TOOLS, ", ".join(names))
        sc.check(
            "every tool has a description and an input schema",
            all(
                t.description and (getattr(t, "inputSchema", None) or getattr(t, "input_schema", None))
                for t in listed.tools
            ),
        )
        prompts = await asyncio.wait_for(s.list_prompts(), 60)
        resources = await asyncio.wait_for(s.list_resources(), 60)
        sc.check(
            "the `resume` prompt is offered",
            "resume" in [p.name for p in prompts.prompts],
            str([p.name for p in prompts.prompts]),
        )
        sc.check(
            "the liaison://conversations resource is offered",
            "liaison://conversations" in [str(r.uri) for r in resources.resources],
            str([str(r.uri) for r in resources.resources]),
        )

        text, err = await tool(s, "liaison_note", kind="decision", title=decision_title, body=decision_body)
        decision_id = entry_id(text)
        sc.check(
            "liaison_note records a decision",
            not err and text.startswith("Recorded decision") and bool(decision_id),
            text,
        )
        text, err = await tool(
            s,
            "liaison_note",
            kind="question",
            title=question_title,
            body="The bookkeeper has not said; it changes the columns.",
        )
        question_id = entry_id(text)
        sc.check(
            "liaison_note records an open question",
            not err and text.startswith("Recorded question") and bool(question_id),
            text,
        )
        text, err = await tool(
            s, "liaison_note", kind="question", title="Which delimiter does the bookkeeper's tool expect?"
        )
        second_question = entry_id(text)
        again, _ = await tool(s, "liaison_note", kind="decision", title=decision_title, body=decision_body)
        sc.check(
            "the same note sent twice is recognised as a retry, not written twice", "Already recorded" in again, again
        )
        invalid, _ = await tool(s, "liaison_note", kind="rumour", title="x")
        sc.check(
            "an invalid kind is refused with the list of valid ones",
            "Invalid kind" in invalid and "decision" in invalid,
            invalid,
        )

        text, err = await tool(s, "liaison_resume", agent="claude-code")
        sc.check(
            "liaison_resume returns a brief with the decision and the open question",
            not err and decision_title in text and question_title in text and "`demo-app`" in text,
            text,
        )
        found, err = await tool(s, "liaison_search", query="credit notes bookkeeper")
        sc.check(
            "liaison_search finds the note by its words (BM25)",
            not err and question_id in found and question_title in found,
            found,
        )
        found, _ = await tool(s, "liaison_search", query="memory customer invoices")
        sc.check("liaison_search matches words in the body", decision_id in found, found)
        nothing, err = await tool(s, "liaison_search", query="zebra giraffe xylophone")
        sc.check("a search with no match says so without an error", not err and decision_id not in nothing, nothing)

        text, err = await tool(
            s,
            "liaison_supersede",
            entry_id=decision_id,
            title=new_title,
            body="Measured: 1000 rows per chunk is fast enough.",
        )
        new_id = entry_id(text.split("supersedes")[0]) if "supersedes" in text else ""
        sc.check(
            "liaison_supersede replaces the decision", not err and decision_id in text and "supersedes" in text, text
        )
        missing, _ = await tool(s, "liaison_supersede", entry_id="000000000000", title="x")
        sc.check("superseding an unknown id is a clear message", "No entry" in missing, missing)
        resolved, _ = await tool(
            s,
            "liaison_supersede",
            entry_id=second_question,
            title="The bookkeeper's tool expects commas",
            status="resolved",
        )
        sc.check("a question can be resolved with liaison_supersede", "supersedes" in resolved, resolved)

        from liaison.store import Store

        store = Store("demo-app", root=home / ".liaison")
        live = {e.id for e in store.live()}
        sc.check(
            "the superseded decision is no longer live", decision_id not in live and new_id in live, f"new {new_id}"
        )
        sc.check("the old entry still exists in the log (nothing is deleted)", store.get(decision_id) is not None)
        history, _ = await tool(s, "liaison_search", query="stream the export")
        sc.check(
            "search ranks the replacement above the old entry and marks the old one as history",
            new_id in history
            and decision_id in history
            and history.index(new_id) < history.index(decision_id)
            and "SUPERSEDED" in history,
            history,
        )

        handoff, err = await tool(
            s,
            "liaison_handoff",
            reason="switching_provider",
            note="Wiring the export route is the remaining step.",
            agent="claude-code",
        )
        sc.check(
            "liaison_handoff returns a brief that carries the current decision and the open question",
            not err and new_title in handoff and question_title in handoff,
            handoff,
        )
        sc.check(
            "the brief leaves out the superseded decision and the resolved question",
            decision_title not in handoff and "Which delimiter" not in handoff,
            handoff,
        )
        sc.check(
            "the brief carries the handoff note and a line to paste into another client",
            "Wiring the export route is the remaining step" in handoff and "liaison_resume  ref:" in handoff,
            handoff,
        )

        status, err = await tool(s, "liaison_status")
        sc.check(
            "liaison_status reports the workspace, counts and clients",
            not err and "`demo-app`" in status and "decision: 2" in status and "claude-code" in status,
            status,
        )

    rows = entries_of(home, "demo-app")
    sc.check(
        "after the session every log line is valid JSON",
        len((home / ".liaison" / "demo-app" / "entries.jsonl").read_text(encoding="utf-8").splitlines()) == len(rows),
    )
    mirror = list((home / ".liaison" / "demo-app" / "context").glob("*.md"))
    sc.check(
        "every entry has a readable Markdown copy",
        len(mirror) == len(rows),
        f"{len(mirror)} files, {len(rows)} entries",
    )
    sc.check(
        "the session ended cleanly: no checkpoint is left behind",
        not list((home / ".liaison" / "demo-app" / "sessions").glob("*.json")),
    )


# --------------------------------------------------------------------------------------
# Scenario e: end to end
# --------------------------------------------------------------------------------------


def install_fixtures(ctx: Ctx, home: Path, cwd: Path) -> tuple[Path, Path]:
    """Write the fake Claude Code transcript and Codex rollout where those clients keep them."""
    fixtures = Path(ctx.fixtures)
    slug = str(cwd.resolve()).replace("/", "-")
    claude_file = home / ".claude" / "projects" / slug / "7c1d2e90-4b7a-4d6e-9a53-3f5e0c1a2b01.jsonl"
    claude_file.parent.mkdir(parents=True)
    claude_file.write_text(
        (fixtures / "claude-transcript.jsonl").read_text(encoding="utf-8").replace("@PROJECT_DIR@", str(cwd)),
        encoding="utf-8",
    )
    codex_file = home / ".codex" / "sessions" / "2026" / "12" / "02" / "rollout-2026-12-02T10-00-00-0198f2aa.jsonl"
    codex_file.parent.mkdir(parents=True)
    codex_file.write_text(
        (fixtures / "codex-rollout.jsonl").read_text(encoding="utf-8").replace("@PROJECT_DIR@", str(cwd)),
        encoding="utf-8",
    )
    shutil.copyfile(fixtures / "codex-session-index.jsonl", home / ".codex" / "session_index.jsonl")
    return claude_file, codex_file


def scenario_e(ctx: Ctx, sc: Scenario) -> None:
    home = ctx.home("e")
    cwd = project(home, "invoice-app")
    claude_file, _ = install_fixtures(ctx, home, cwd)
    env = clean_env(home, [ctx.bin])
    workspace = "invoice-app"

    hook_event = json.dumps({"transcript_path": str(claude_file), "session_id": claude_file.stem, "cwd": str(cwd)})
    hooked = run(["liaison", "capture"], env, cwd=cwd, stdin=hook_event)
    sc.check("the Stop hook path (`liaison capture` with the event on stdin) exits 0", hooked.code == 0, hooked.text)
    rows = entries_of(home, workspace)
    turns = [r for r in rows if r.get("kind") == "transcript"]
    stored = json.dumps(turns)
    sc.check(
        "five visible turns were captured from the Claude Code transcript",
        len(turns) == 5,
        f"{len(turns)} transcript entries",
    )
    sc.check(
        "scaffolding, hidden reasoning, tool results and side chains were not stored",
        not any(word in stored for word in ("system-reminder", "Hidden reasoning", "Tool output", "Sidechain", "Read")),
    )
    conversations = [r for r in rows if r.get("kind") == "conversation"]
    sc.check(
        "the conversation is recorded under the title the client gave it",
        any(r.get("title") == "Plan the invoice export" for r in conversations),
        str([r.get("title") for r in conversations]),
    )
    sc.check(
        "the capture landed in the project the conversation ran in",
        workspace in [p.name for p in (home / ".liaison").iterdir()],
        str(sorted(p.name for p in (home / ".liaison").iterdir())),
    )

    swept = run(["liaison", "capture", "--all"], env, cwd=cwd)
    rows = entries_of(home, workspace)
    codex_turns = [
        r for r in rows if r.get("kind") == "transcript" and (r.get("provenance") or {}).get("agent") == "codex"
    ]
    sc.check(
        "`liaison capture --all` picks up the Codex rollout too", swept.code == 0 and len(codex_turns) == 2, swept.text
    )
    total = len([r for r in rows if r.get("kind") == "transcript"])
    run(["liaison", "capture", "--all"], env, cwd=cwd)
    run(["liaison", "capture"], env, cwd=cwd, stdin=hook_event)
    sc.check(
        "capturing again is idempotent: nothing is written twice",
        len([r for r in entries_of(home, workspace) if r.get("kind") == "transcript"]) == total == 7,
        f"{total} turns",
    )

    asyncio.run(asyncio.wait_for(second_client(ctx, sc, home, cwd, workspace), TIMEOUT_SECONDS))
    guarded(sc, killed_sessions, ctx, home)


async def second_client(ctx: Ctx, sc: Scenario, home: Path, cwd: Path, workspace: str) -> None:
    """A fresh server process, a different client (codex), and nothing in memory from the first."""
    async with mcp_session(ctx, home, cwd, {"LIAISON_AGENT": "codex"}) as s:
        brief, err = await tool(s, "liaison_resume", agent="codex")
        sc.check(
            "the second client resumes in the right project without being told which",
            not err and f"`{workspace}`" in brief,
            brief,
        )
        sc.check("the brief lists the captured conversation by its title", "Plan the invoice export" in brief, brief)
        match = (
            re.search(
                r"([0-9a-f]{8})",
                brief[brief.find("Plan the invoice export") - 200 : brief.find("Plan the invoice export") + 50],
            )
            if "Plan the invoice export" in brief
            else None
        )
        resumed, err = await tool(s, "liaison_resume", agent="codex", conversation="Plan the invoice export")
        sc.check(
            "resuming that conversation carries its decisions",
            not err and "stream the export row by row" in resumed and "chunked response" in resumed,
            resumed,
        )
        sc.check(
            "resuming that conversation carries its open question and what was said about it",
            "credit notes" in resumed and "do not touch the legacy report module" in resumed,
            resumed,
        )
        sc.info("conversation id in the brief", match.group(1) if match else "not found")
        sc.info(
            "observation",
            "The unfocused brief of a project whose only history is a captured conversation lists that conversation "
            "and points at it; the decisions themselves arrive through `conversation=`, a `focus`, or a search, "
            "not in the brief's Decisions section (that section holds notes written on purpose).",
        )
        handed, err = await tool(
            s, "liaison_handoff", reason="end_of_session", agent="codex", focus="credit notes streaming export"
        )
        sc.check(
            "a handoff with a focus brings in the transcript's decision and open question",
            not err
            and "Open question: should credit notes" in handed
            and "Decision: we will stream the export" in handed,
            handed,
        )
        found, _ = await tool(s, "liaison_search", query="comma delimiter retry policy")
        sc.check("search also reaches the Codex conversation", "retry policy" in found, found)
    sc.info("brief excerpt", clip(brief, 700))


def killed_sessions(sc: Scenario, ctx: Ctx, home: Path) -> None:
    for signum, label in ((signal.SIGKILL, "SIGKILL"), (signal.SIGTERM, "SIGTERM")):
        asyncio.run(asyncio.wait_for(kill_one(ctx, sc, home, signum, label), TIMEOUT_SECONDS))


async def kill_one(ctx: Ctx, sc: Scenario, home: Path, signum: signal.Signals, label: str) -> None:
    name = f"kill-{label.lower()}"
    cwd = project(home, name)
    store_dir = home / ".liaison" / name
    session_id = f"crash-{label.lower()}"
    env = {
        "LIAISON_AGENT": "claude-code",
        "LIAISON_SESSION": session_id,
        "LIAISON_AUTOSAVE_INTERVAL": "5",
    }
    note_title = f"Chose the {label} fixture approach"
    checkpoint = store_dir / "sessions" / f"{session_id}.json"
    pid = 0
    try:
        async with mcp_session(ctx, home, cwd, env) as s:
            text, err = await tool(
                s, "liaison_note", kind="decision", title=note_title, body="Written just before the process is killed."
            )
            sc.check(f"{label}: the note was written before the kill", not err and text.startswith("Recorded"), text)
            for _ in range(100):
                if checkpoint.exists():
                    break
                await asyncio.sleep(0.1)
            sc.check(f"{label}: a checkpoint exists as soon as the session did something", checkpoint.exists())
            data = json.loads(checkpoint.read_text(encoding="utf-8"))
            pid = int(data["pid"])
            if signum == signal.SIGKILL:
                await asyncio.sleep(6.5)
                later = json.loads(checkpoint.read_text(encoding="utf-8"))
                sc.check(
                    "SIGKILL: the 5 second interval refreshed the checkpoint while the session was idle",
                    later["last_seen"] > data["last_seen"],
                    f"{data['last_seen']} -> {later['last_seen']}",
                )
            os.kill(pid, signum)
            await asyncio.sleep(1.0)
    except Exception as exc:
        sc.info(f"{label}: client side after the kill", f"{type(exc).__name__} (expected, the server went away)")
    gone = False
    for _ in range(50):
        if not Path(f"/proc/{pid}").exists():
            gone = True
            break
        await asyncio.sleep(0.1)
    sc.check(f"{label}: the server process is gone", gone, f"pid {pid}")
    rows = entries_of(home, name)
    sc.check(f"{label}: the note is in the store", any(r.get("title") == note_title for r in rows))
    ended = [r for r in rows if r.get("kind") == "boundary" and str(r.get("title", "")).startswith("Session ended")]
    if signum == signal.SIGKILL:
        sc.check("SIGKILL: no end-of-session entry was written (the process could not)", not ended)
        sc.check("SIGKILL: the autosave checkpoint is left on disk for the next session", checkpoint.exists())
        env_cli = clean_env(home, [ctx.bin])
        doctor = run(["liaison", "doctor"], env_cli, cwd=cwd)
        sc.check(
            "SIGKILL: `liaison doctor` reports the orphaned checkpoint",
            "ended without a handoff" in doctor.text,
            doctor.text,
        )
    else:
        sc.check(
            "SIGTERM: the server wrote its own end-of-session entry before dying",
            len(ended) == 1 and "SIGTERM" in ended[0].get("title", ""),
            str([r.get("title") for r in ended]),
        )
        sc.check("SIGTERM: the checkpoint was removed", not checkpoint.exists())

    async with mcp_session(ctx, home, cwd, {"LIAISON_AGENT": "codex"}) as s:
        brief, err = await tool(s, "liaison_resume", agent="codex")
    sc.check(
        f"{label}: the next session's resume shows the work of the killed one", not err and note_title in brief, brief
    )
    if signum == signal.SIGKILL:
        sc.check(
            "SIGKILL: resume adopted the orphaned session and said so",
            "Recovered 1 session" in brief and "Autosaved" in brief,
            brief,
        )
        sc.check(
            "SIGKILL: the recovered record is in the log and the checkpoint is gone",
            any("autosave: recovered" in str(r.get("title")) for r in entries_of(home, name))
            and not checkpoint.exists(),
        )
    else:
        sc.check(
            "SIGTERM: the brief names how the last session ended",
            "Session ended (client disconnected (SIGTERM))" in brief,
            brief,
        )


# --------------------------------------------------------------------------------------
# Scenario f: the test suite from the sdist
# --------------------------------------------------------------------------------------


def fetch_sdist(ctx: Ctx, sc: Scenario) -> Path | None:
    if ctx.mode == "wheel":
        return Path(ctx.sdist) if ctx.sdist else None
    target = (
        f"https://pypi.org/pypi/liaison-sync/{ctx.version}/json"
        if ctx.version
        else "https://pypi.org/pypi/liaison-sync/json"
    )
    try:
        with urllib.request.urlopen(target, timeout=60) as response:
            files = json.load(response)["urls"]
        url = next(f["url"] for f in files if f["packagetype"] == "sdist")
        destination = Path(ctx.work) / "pypi-sdist" / url.rsplit("/", 1)[-1]
        destination.parent.mkdir(exist_ok=True)
        with urllib.request.urlopen(url, timeout=120) as response:
            destination.write_bytes(response.read())
        return destination
    except Exception as exc:
        sc.skip("sdist from PyPI", f"could not fetch it: {type(exc).__name__}: {exc}")
        return None


def scenario_f(ctx: Ctx, sc: Scenario) -> None:
    sdist = fetch_sdist(ctx, sc)
    if not sdist or not sdist.exists():
        if not sc.checks:
            sc.skip("pytest from the sdist", "no sdist was built or supplied")
        return
    base = Path(ctx.work) / "sdist"
    base.mkdir(exist_ok=True)
    with tarfile.open(sdist) as archive:
        if hasattr(tarfile, "data_filter"):
            archive.extractall(base, filter="data")
        else:
            archive.extractall(base)
    roots = [p for p in base.iterdir() if p.is_dir()]
    sc.check(
        "the sdist unpacks to one source directory with tests",
        len(roots) == 1 and (roots[0] / "tests").is_dir(),
        str(roots),
    )
    if len(roots) != 1:
        return
    source = roots[0]
    home = ctx.home("f")
    venv = Path(ctx.work) / "sdist-env"
    env = clean_env(home, [venv / "bin"])
    made = run([ctx.base_python, "-m", "venv", venv], env)
    sc.check("a fresh venv for the test run", made.code == 0, made.text)
    installed = run(
        [venv / "bin" / "python", "-m", "pip", "install", "--disable-pip-version-check", ".[dev]"],
        env,
        cwd=source,
        timeout=900,
    )
    sc.check("`pip install .[dev]` from the unpacked sdist builds and installs", installed.code == 0, installed.text)
    if installed.code != 0:
        return
    versions = installed_versions(venv / "bin" / "python", env)
    sc.info(
        "test environment",
        f"liaison-sync {versions.get('liaison-sync')}, mcp {versions.get('mcp')}, pydantic {versions.get('pydantic')}",
    )
    empty_home = home / "empty"
    empty_home.mkdir()
    env["HOME"] = str(empty_home)
    tested = run(["pytest", "-q", "-p", "no:cacheprovider"], env, cwd=source, timeout=TIMEOUT_SECONDS)
    summary = re.findall(
        r"(\d+) (passed|failed|skipped|error|errors|xfailed|warnings?)",
        tested.text.splitlines()[-1] if tested.text else "",
    )
    counts = {word.rstrip("s"): int(number) for number, word in summary}
    sc.check("pytest exits 0 on the whole suite", tested.code == 0, tested.text[-1500:])
    sc.check("the suite actually ran tests", counts.get("passed", 0) > 100, str(counts))
    sc.info("pytest summary", tested.text.splitlines()[-1] if tested.text else "no output")
    reasons = sorted(set(re.findall(r"^SKIPPED \[\d+\] \S+: (.+)$", tested.text, re.M)))
    if counts.get("skipped"):
        sc.skip(
            f"{counts['skipped']} tests that pytest skips on its own",
            "; ".join(reasons) or "see the pytest output",
        )
    sc.check(
        "pytest left nothing in the empty HOME except what it was given",
        not any(empty_home.glob(".liaison*")),
        str(list(empty_home.iterdir())),
    )


# --------------------------------------------------------------------------------------
# Scenario g: negative cases
# --------------------------------------------------------------------------------------

WRITER = """
import sys
from liaison.schema import Entry, Provenance
from liaison.store import Store

writer, count, size = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
store = Store("race")
for i in range(count):
    body = ("x" * (size if i % 3 == 0 else 20)) + f" end {writer}-{i}"
    title = f"writer {writer} note {i}"
    who = Provenance(agent=f"w{writer}")
    store.append(Entry(workspace="race", kind="fact", title=title, body=body, provenance=who))
"""


def clean(text: str) -> bool:
    return "Traceback" not in text


def scenario_g(ctx: Ctx, sc: Scenario) -> None:
    for part in (
        usage_errors,
        read_only_storage,
        corrupt_log,
        concurrent_writers,
        empty_store,
        long_and_odd_text,
        capture_without_clients,
    ):
        guarded(sc, part, ctx)


def usage_errors(sc: Scenario, ctx: Ctx) -> None:
    home = ctx.home("g-usage")
    cwd = project(home)
    env = clean_env(home, [ctx.bin])
    for command, needle in (
        (["liaison", "frobnicate"], "invalid choice"),
        (["liaison", "note", "rumour", "title"], "invalid choice"),
        (["liaison", "note"], "required"),
        (["liaison", "search"], "required"),
        (["liaison", "capture", "--since-hours", "soon"], "invalid float"),
    ):
        got = run(command, env, cwd=cwd)
        sc.check(
            f"`{' '.join(command[1:])}` exits 2 with a usage message and no traceback",
            got.code == 2 and needle in got.text and clean(got.text),
            got.text,
        )
    unknown = run(
        ["liaison", "capture", "--transcript", str(home / "no-such-file.jsonl"), "--agent", "nosuchclient"],
        env,
        cwd=cwd,
    )
    sc.check(
        "capture of a transcript that does not exist is a calm no-op",
        unknown.code == 0 and "captured 0 new turn(s)" in unknown.text and clean(unknown.text),
        unknown.text,
    )
    sc.check("none of that created a store", not (home / ".liaison").exists())


def read_only_storage(sc: Scenario, ctx: Ctx) -> None:
    home = ctx.home("g-readonly")
    cwd = project(home)
    locked = home / "locked-store"
    locked.mkdir()
    locked.chmod(0o555)
    env = clean_env(home, [ctx.bin], {"LIAISON_HOME": str(locked)})
    try:
        wrote = run(["liaison", "note", "fact", "cannot be saved"], env, cwd=cwd)
        sc.check(
            "a read-only LIAISON_HOME makes `liaison note` fail with a one line error and exit 1",
            wrote.code == 1 and clean(wrote.text) and "liaison:" in wrote.text and len(wrote.text.splitlines()) <= 3,
            wrote.text,
        )
        for command in (["liaison", "status"], ["liaison", "brief"], ["liaison", "search", "x"], ["liaison", "doctor"]):
            got = run(command, env, cwd=cwd, show=False)
            sc.check(
                f"`{command[1]}` still works against a read-only store",
                got.code in (0, 1) and clean(got.text),
                got.text,
            )
        sc.check("nothing was written into the read-only directory", not list(locked.iterdir()))
    finally:
        locked.chmod(0o755)

    ro_home = ctx.home("g-readonly-home")
    work = project(ro_home)
    ro_home.chmod(0o555)
    try:
        env_home = clean_env(ro_home, [ctx.bin])
        wrote = run(["liaison", "note", "fact", "cannot be saved either"], env_home, cwd=work)
        sc.check(
            "a read-only HOME fails the same way, once, clearly",
            wrote.code == 1 and clean(wrote.text) and "liaison:" in wrote.text,
            wrote.text,
        )
        status = run(["liaison", "status"], env_home, cwd=work)
        sc.check("`liaison status` works with a read-only HOME", status.code == 0 and clean(status.text), status.text)
    finally:
        ro_home.chmod(0o755)

    afile = home / "a-file"
    afile.write_text("not a directory", encoding="utf-8")
    env_file = clean_env(home, [ctx.bin], {"LIAISON_HOME": str(afile)})
    wrote = run(["liaison", "note", "fact", "into a file"], env_file, cwd=cwd)
    sc.check(
        "a LIAISON_HOME that is a file fails clearly with exit 1",
        wrote.code == 1 and clean(wrote.text) and "liaison:" in wrote.text,
        wrote.text,
    )

    asyncio.run(asyncio.wait_for(read_only_mcp(ctx, sc, home, cwd, locked), 300))


async def read_only_mcp(ctx: Ctx, sc: Scenario, home: Path, cwd: Path, locked: Path) -> None:
    locked.chmod(0o555)
    try:
        async with mcp_session(ctx, home, cwd, {"LIAISON_HOME": str(locked), "LIAISON_AGENT": "claude-code"}) as s:
            try:
                text, err = await tool(s, "liaison_note", kind="fact", title="cannot be saved")
                sc.check(
                    "over MCP a write to a read-only store is reported to the client as an error",
                    err or "rror" in text or "ermission" in text,
                    text,
                )
            except Exception as exc:
                sc.check(
                    "over MCP a write to a read-only store is reported to the client as an error", False, repr(exc)
                )
            status, err = await tool(s, "liaison_status")
            sc.check("the server stays up and answers the next call", not err and "Workspace" in status, status)
    finally:
        locked.chmod(0o755)


def corrupt_log(sc: Scenario, ctx: Ctx) -> None:
    home = ctx.home("g-log")
    cwd = project(home)
    env = clean_env(home, [ctx.bin])
    for n in range(3):
        run(["liaison", "note", "fact", f"good note {n}", "--body", f"body {n}"], env, cwd=cwd, show=False)
    log_file = home / ".liaison" / "demo-app" / "entries.jsonl"
    good = log_file.read_text(encoding="utf-8")
    with log_file.open("ab") as fh:
        fh.write(b'{"id": "deadbeef0000", "kind": "fact", "title": "cut off in the mid\n')
        fh.write(b"this is not json at all\n")
        fh.write(b'{"unrelated": true}\n')
        fh.write(b"[1, 2, 3]\n")
        fh.write(b"\n   \n")
        fh.write(b"\xff\xfe\x80 invalid utf-8 bytes \xc3\n")
    status = run(["liaison", "status"], env, cwd=cwd)
    sc.check(
        "the store skips damaged lines and still reports its 3 good entries",
        status.code == 0 and "entries: 3 " in status.text and clean(status.text),
        status.text,
    )
    for command in (
        ["liaison", "brief"],
        ["liaison", "search", "good"],
        ["liaison", "export"],
        ["liaison", "report"],
        ["liaison", "doctor"],
    ):
        got = run(command, env, cwd=cwd, show=False)
        sc.check(f"`{command[1]}` works around damaged lines", got.code in (0, 1) and clean(got.text), got.text)
    doctor = run(["liaison", "doctor"], env, cwd=cwd, show=False)
    report = run(["liaison", "report"], env, cwd=cwd, show=False)
    mentions = [
        name
        for name, got in (("doctor", doctor), ("report", report))
        if re.search(r"corrupt|damaged|malformed|unreadable|skipped line", got.text, re.I)
    ]
    sc.info(
        "does the install check mention damaged lines?",
        f"Damaged lines in the log are reported by: {', '.join(mentions)}."
        if mentions
        else "Damaged lines in the log are skipped silently: neither `liaison doctor` nor `liaison report` says so.",
    )
    wrote = run(["liaison", "note", "fact", "written after the damage"], env, cwd=cwd, show=False)
    sc.check("new notes can still be written after the damage", wrote.code == 0, wrote.text)
    after = run(["liaison", "search", "damage"], env, cwd=cwd, show=False)
    sc.check("and the new note is found", "written after the damage" in after.text, after.text)
    sc.check(
        "the good lines before the damage were not rewritten", log_file.read_bytes().startswith(good.encode("utf-8"))
    )

    # A write cut short by a kill leaves a last line with no newline. The next note must not be glued onto it.
    log_file.write_bytes(good.encode("utf-8") + b'{"id": "cafe00000000", "kind": "fact", "title": "cut off by a kill')
    before = run(["liaison", "status"], env, cwd=cwd, show=False)
    wrote = run(["liaison", "note", "fact", "written after a cut off line"], env, cwd=cwd, show=False)
    after = run(["liaison", "search", "cut off line"], env, cwd=cwd, show=False)
    sc.check(
        "a note written right after a half-written last line is not lost",
        "written after a cut off line" in after.text,
        f"{before.text}\n{wrote.text}\n{after.text}",
    )


def concurrent_writers(sc: Scenario, ctx: Ctx) -> None:
    home = ctx.home("g-race")
    cwd = project(home, "race")
    env = clean_env(home, [ctx.bin], {"LIAISON_NO_PLUGINS": "1"})
    writers, count = 6, 50
    procs = [
        subprocess.Popen(
            [str(ctx.bin / "python"), "-c", WRITER, str(w), str(count), str(9000)],
            env=env,
            cwd=cwd,
            stderr=subprocess.PIPE,
            text=True,
        )
        for w in range(writers)
    ]
    errors = []
    for proc in procs:
        _, err = proc.communicate(timeout=600)
        if proc.returncode != 0:
            errors.append(err[-300:])
    sc.check(
        f"{writers} writer processes (50 notes each, bodies up to 9000 characters) all finished",
        not errors,
        "\n".join(errors),
    )
    log_file = home / ".liaison" / "race" / "entries.jsonl"
    raw = log_file.read_bytes()
    lines = raw.decode("utf-8").splitlines()
    parsed, broken = [], 0
    blank = sum(1 for line in lines if not line.strip())
    for line in lines:
        if not line.strip():
            continue
        try:
            parsed.append(json.loads(line))
        except ValueError:
            broken += 1
    titles = [row.get("title") for row in parsed]
    expected = {f"writer {w} note {i}" for w in range(writers) for i in range(count)}
    sc.check(
        "every line of the log is valid JSON, and the log ends with a newline",
        broken == 0 and raw.endswith(b"\n"),
        f"{broken} damaged of {len(lines) - blank}",
    )
    if blank:
        sc.info(
            "blank lines in the busy log",
            f"{blank}: a writer that finds another one part way through a long line may add a line break. "
            "Every reader skips blank lines.",
        )
    sc.check(
        f"all {writers * count} notes are present exactly once",
        len(titles) == len(set(titles)) == len(expected) and set(titles) == expected,
        f"{len(titles)} lines, {len(set(titles))} distinct",
    )
    sc.check("the ids are all distinct", len({row.get("id") for row in parsed}) == len(parsed))
    mirror = list((home / ".liaison" / "race" / "context").glob("*.md"))
    sc.check("every note has its Markdown copy", len(mirror) == len(expected), f"{len(mirror)} files")
    status = run(["liaison", "status"], env, cwd=cwd, show=False)
    sc.check("the CLI reads the busy log without trouble", f"entries: {writers * count} " in status.text, status.text)


def empty_store(sc: Scenario, ctx: Ctx) -> None:
    home = ctx.home("g-empty")
    cwd = project(home, "empty-app")
    env = clean_env(home, [ctx.bin])
    brief = run(["liaison", "brief"], env, cwd=cwd)
    sc.check(
        "`liaison brief` on an empty store explains itself and exits 0",
        brief.code == 0 and "No current-state entry" in brief.text and clean(brief.text),
        brief.text,
    )
    found = run(["liaison", "search", "anything"], env, cwd=cwd)
    sc.check(
        "`liaison search` on an empty store says `no results` and exits 1",
        found.code == 1 and "no results" in found.text,
        found.text,
    )
    review = run(["liaison", "review"], env, cwd=cwd, show=False)
    exported = run(["liaison", "export"], env, cwd=cwd, show=False)
    sc.check(
        "`review` and `export` on an empty store do not fail",
        review.code == 0 and exported.code == 0 and clean(review.text + exported.text),
    )
    asyncio.run(asyncio.wait_for(empty_resume(ctx, sc, home, cwd), 300))


async def empty_resume(ctx: Ctx, sc: Scenario, home: Path, cwd: Path) -> None:
    async with mcp_session(ctx, home, cwd, {"LIAISON_AGENT": "codex"}) as s:
        text, err = await tool(s, "liaison_resume", agent="codex")
        sc.check(
            "liaison_resume on an empty store says it is empty and how to start",
            not err and "store is empty" in text and "liaison_note" in text,
            text,
        )
        ref, err = await tool(s, "liaison_resume", ref="no-such-project")
        sc.check(
            "resuming a project that does not exist is a message, not an error",
            not err and "Nothing here matches" in ref,
            ref,
        )
        found, err = await tool(s, "liaison_search", query="anything")
        sc.check("liaison_search on an empty store does not fail", not err and clean(found), found)
    kinds = {row.get("kind") for row in entries_of(home, "empty-app")}
    sc.check(
        "a session that only resumed an empty store wrote session markers and no notes",
        kinds <= {"boundary"},
        str(sorted(kinds)),
    )


def long_and_odd_text(sc: Scenario, ctx: Ctx) -> None:
    asyncio.run(asyncio.wait_for(odd_text_async(ctx, sc), 600))


async def odd_text_async(ctx: Ctx, sc: Scenario) -> None:
    from liaison.handoff import BRIEF_MAX_CHARS

    home = ctx.home("g-text")
    cwd = project(home, "text-app")
    env = clean_env(home, [ctx.bin])
    async with mcp_session(ctx, home, cwd, {"LIAISON_AGENT": "claude-code"}) as s:
        huge_title = "Very long title " + "t" * 3000
        huge_body = "long body line with some words\n" * 70_000 + "needle-at-the-very-end"
        started = time.monotonic()
        text, err = await tool(s, "liaison_note", kind="decision", title=huge_title, body=huge_body)
        sc.check(
            f"a note of {len(huge_body):,} characters is accepted", not err and text.startswith("Recorded"), text[:300]
        )
        sc.info("time to store the long note", f"{time.monotonic() - started:.1f}s")
        brief, err = await tool(s, "liaison_resume", agent="claude-code")
        sc.check(
            f"the brief stays bounded ({len(brief):,} characters, ceiling {BRIEF_MAX_CHARS:,})",
            not err and len(brief) <= BRIEF_MAX_CHARS + 2000,
            str(len(brief)),
        )
        found, err = await tool(s, "liaison_search", query="needle-at-the-very-end")
        sc.check(
            "search still answers, and its result is bounded",
            not err and len(found) < 60_000,
            f"{len(found)} characters",
        )
        sc.check(
            "the whole body is on disk in the log",
            "needle-at-the-very-end" in (home / ".liaison" / "text-app" / "entries.jsonl").read_text(encoding="utf-8"),
        )

        odd_title = (
            "D\u00e9cision: caf\u00e9 \u2615 \u65e5\u672c\u8a9e \u0627\u0644\u0639\u0631\u0628\u064a\u0629 "
            "\u05e2\u05d1\u05e8\u05d9\u05ea \U0001f680 \U0001f469\U0001f3fd\u200d\U0001f4bb e\u0301"
        )
        odd_body = (
            "combining e\u0301, zero width\u200bjoiner, right to left \u202eabc\u202c, tab\there, "
            'escape \x1b[31mred\x1b[0m, quote " backslash \\ and a null \x00 byte'
        )
        text, err = await tool(s, "liaison_note", kind="fact", title=odd_title, body=odd_body)
        sc.check(
            "a note with unicode, control characters and a NUL byte is stored",
            not err and text.startswith("Recorded"),
            text,
        )
        found, err = await tool(s, "liaison_search", query="caf\u00e9 \u65e5\u672c\u8a9e")
        intact = "\u65e5\u672c\u8a9e" in found and "\U0001f680" in found
        sc.check("and it can be found again, intact", not err and intact, found)
        status, err = await tool(s, "liaison_status")
        sc.check("the server is still answering after the odd text", not err and "Workspace" in status, status)

    guarded(sc, lone_surrogate_over_mcp, ctx, home, cwd)

    # The command line, with argument bytes that are not valid UTF-8, and a body of 100,000 characters.
    cmd = [
        b"liaison",
        b"note",
        b"fact",
        b"bad bytes \xff here \xed\xa0\x80 end",
        b"--body",
        b"lone surrogate bytes \xed\xb0\x80 and \xff",
    ]
    got = run(cmd, env, cwd=cwd)
    sc.check(
        "argument bytes that are not UTF-8 are stored as replacement characters, exit 0",
        got.code == 0 and clean(got.text),
        got.text,
    )
    raw = (home / ".liaison" / "text-app" / "entries.jsonl").read_bytes()
    try:
        raw.decode("utf-8")
        sc.check("the log is still valid UTF-8 after that", True)
    except UnicodeDecodeError as exc:
        sc.check("the log is still valid UTF-8 after that", False, str(exc))
    sc.check(
        "no lone surrogate was written (it became U+FFFD)",
        b"\\ud800" not in raw and b"\\udc00" not in raw and b"bad bytes" in raw,
    )
    big = run(["liaison", "note", "fact", "cli long body", "--body", "y" * 100_000], env, cwd=cwd, show=False)
    sc.check("a 100,000 character body through the command line is stored", big.code == 0, big.text)
    printed = run(["liaison", "brief"], clean_env(home, [ctx.bin], {"PYTHONIOENCODING": "ascii"}), cwd=cwd, show=False)
    sc.check(
        "printing unicode to an ASCII-only stream degrades instead of crashing",
        printed.code == 0 and clean(printed.text),
        printed.text[-300:],
    )

    # A lone surrogate inside a transcript, which is valid JSON that a client can really write.
    cap_home = ctx.home("g-surrogate")
    cap_cwd = project(cap_home, "surrogate-app")
    slug = str(cap_cwd.resolve()).replace("/", "-")
    transcript = cap_home / ".claude" / "projects" / slug / "s.jsonl"
    transcript.parent.mkdir(parents=True)
    row = {
        "type": "user",
        "uuid": "u1",
        "timestamp": "2026-12-01T09:00:00Z",
        "sessionId": "s",
        "cwd": str(cap_cwd),
        "message": {"role": "user", "content": "PLACEHOLDER"},
    }
    transcript.write_text(
        json.dumps(row).replace("PLACEHOLDER", "half an emoji \\ud83d cut, then more words"), encoding="utf-8"
    )
    captured = run(["liaison", "capture", "--all"], clean_env(cap_home, [ctx.bin]), cwd=cap_cwd)
    stored = entries_of(cap_home, "surrogate-app")
    sc.check(
        "a transcript turn containing a lone surrogate is captured with U+FFFD",
        captured.code == 0
        and any("half an emoji" in str(r.get("body")) and "\ufffd" in str(r.get("body")) for r in stored),
        captured.text,
    )


def lone_surrogate_over_mcp(sc: Scenario, ctx: Ctx, home: Path, cwd: Path) -> None:
    """The SDK client cannot send a lone surrogate, but another client can: write the JSON by hand."""
    import select

    env = clean_env(home, [ctx.bin], {"LIAISON_AGENT": "claude-code"})
    proc = subprocess.Popen(
        [str(ctx.bin / "liaison-mcp")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        cwd=cwd,
    )

    def send(text: str) -> None:
        proc.stdin.write(text.encode("ascii") + b"\n")
        proc.stdin.flush()

    def answer(wanted: int, wait: float) -> dict | None:
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            ready, _, _ = select.select([proc.stdout], [], [], 0.5)
            if ready:
                line = proc.stdout.readline()
                if not line:
                    return None
                message = json.loads(line)
                if message.get("id") == wanted:
                    return message
        return None

    try:
        send(
            '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},'
            '"clientInfo":{"name":"hand-written","version":"0"}}}'
        )
        sc.check("a hand-written client can initialize", answer(1, 60) is not None)
        send('{"jsonrpc":"2.0","method":"notifications/initialized"}')
        send(
            '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"liaison_note","arguments":'
            '{"kind":"fact","title":"half \\ud83d emoji","body":"low \\ude00 alone"}}}'
        )
        reply = answer(2, 10)
        if reply is None:
            sc.info(
                "observation",
                "A tool call whose JSON holds a lone surrogate escape (\\ud83d) gets no reply: the mcp SDK cannot "
                "parse the message and drops it, so that client waits until its own timeout. Nothing is written.",
            )
        else:
            sc.info("lone surrogate over MCP", json.dumps(reply)[:300])
        send('{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"liaison_status","arguments":{}}}')
        after = answer(3, 30)
        sc.check("the server stays up and answers the next call", bool(after) and "result" in after, str(after)[:300])
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
    raw = (home / ".liaison" / "text-app" / "entries.jsonl").read_bytes()
    try:
        raw.decode("utf-8")
        sc.check("the log is still valid UTF-8 after that", True)
    except UnicodeDecodeError as exc:
        sc.check("the log is still valid UTF-8 after that", False, str(exc))


def capture_without_clients(sc: Scenario, ctx: Ctx) -> None:
    home = ctx.home("g-noclients")
    cwd = project(home)
    env = clean_env(home, [ctx.bin])
    swept = run(["liaison", "capture", "--all"], env, cwd=cwd)
    sc.check(
        "`liaison capture --all` with no client installed exits 0 and prints nothing",
        swept.code == 0 and not swept.text,
        swept.text,
    )
    quiet = run(["liaison", "capture", "--quiet"], env, cwd=cwd)
    sc.check(
        "`liaison capture --quiet` with nothing to read exits 0 and prints nothing",
        quiet.code == 0 and not quiet.text,
        quiet.text,
    )
    loud = run(["liaison", "capture"], env, cwd=cwd)
    sc.check(
        "`liaison capture` with nothing to read says so on stderr and exits 1",
        loud.code == 1 and "no transcript path" in loud.text and clean(loud.text),
        loud.text,
    )
    listed = run(["liaison", "capture", "--excluded"], env, cwd=cwd, show=False)
    sc.check(
        "the capture settings commands work on a bare machine",
        listed.code == 0 and "nothing" in listed.text,
        listed.text,
    )


# --------------------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------------------

CHILD_SCENARIOS = {"b": scenario_b, "c": scenario_c, "d": scenario_d, "e": scenario_e, "g": scenario_g}


def run_child(ctx: Ctx, sid: str, results: dict) -> dict:
    """Start a scenario with the interpreter of the installed environment."""
    out_file = Path(ctx.work) / f"result-{sid}.json"
    ctx_file = Path(ctx.work) / "ctx.json"
    ctx_file.write_text(json.dumps(ctx.dump()), encoding="utf-8")
    env = clean_env(ctx.home(f"child-{sid}"), [ctx.bin])
    started = time.monotonic()
    proc = subprocess.run(
        [
            str(ctx.bin / "python"),
            str(Path(__file__).resolve()),
            "scenario",
            sid,
            "--ctx",
            str(ctx_file),
            "--out",
            str(out_file),
        ],
        env=env,
        timeout=TIMEOUT_SECONDS * 2,
        stdin=subprocess.DEVNULL,
    )
    if out_file.exists():
        return json.loads(out_file.read_text(encoding="utf-8"))
    return {
        "id": sid,
        "title": SCENARIOS[sid],
        "status": "fail",
        "duration_seconds": round(time.monotonic() - started, 1),
        "passed": 0,
        "failed": 1,
        "skipped": 0,
        "checks": [
            {
                "name": "scenario ran to the end",
                "status": "fail",
                "detail": f"the scenario process exited {proc.returncode} without a result",
            }
        ],
    }


def command_run(args) -> int:
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    work = Path(tempfile.mkdtemp(prefix="fresh-install-"))
    dist = Path(args.dist) if args.dist else None
    wheels = sorted(dist.glob("*.whl")) if dist and dist.exists() else []
    sdists = sorted(dist.glob("*.tar.gz")) if dist and dist.exists() else []
    ctx = Ctx(
        image=args.image,
        work=str(work),
        dist=str(dist) if dist else None,
        mode=args.mode,
        version=args.version or None,
        fixtures=args.fixtures,
        base_python=sys.executable,
        wheel=str(wheels[0]) if wheels else None,
        sdist=str(sdists[0]) if sdists else None,
    )
    log(
        f"fresh install driver: image {args.image}, mode {args.mode}, "
        f"python {platform.python_version()} ({sys.executable})"
    )
    log(f"os: {os_name()}; user uid {os.getuid()}; work dir {work}")
    results: dict = {}
    scenarios: list[dict] = []
    wanted = [sid for sid in ORDER if sid in args.only]
    if args.mode == "wheel" and not ctx.wheel:
        log("no wheel found in the distribution directory")
        return 2

    for sid in wanted:
        if sid in ("b", "c", "d", "e", "g") and not (ctx.bin / "liaison").exists():
            sc = Scenario(sid)
            sc.check(
                "the install from scenario a is available", False, "scenario a did not produce a working environment"
            )
            scenarios.append(sc.finish())
            continue
        if sid == "a":
            sc = Scenario(sid)
            guarded(sc, lambda s: scenario_a(ctx, s, results), label="scenario a")
            scenarios.append(sc.finish())
        elif sid == "f":
            sc = Scenario(sid)
            guarded(sc, lambda s: scenario_f(ctx, s), label="scenario f")
            scenarios.append(sc.finish())
        else:
            scenarios.append(run_child(ctx, sid, results))

    failed = [s for s in scenarios if s["status"] == "fail"]
    result = {
        "image": args.image,
        "mode": args.mode,
        "started": started,
        "finished": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "python": {"version": platform.python_version(), "implementation": platform.python_implementation()},
        "os": os_name(),
        "user": f"uid {os.getuid()} (not root)" if os.getuid() else "root",
        "versions": results.get("versions", {}),
        "tools": results.get("tools", {}),
        "scenarios": scenarios,
        "ok": not failed,
    }
    log("\n== summary")
    for item in scenarios:
        log(f"  ({item['id']}) {item['status'].upper():7} {item['duration_seconds']:>7}s  {item['title']}")
    log(BEGIN)
    log(json.dumps(result, indent=1))
    log(END)
    shutil.rmtree(work, ignore_errors=True)
    return 1 if failed else 0


def command_scenario(args) -> int:
    ctx = Ctx(**json.loads(Path(args.ctx).read_text(encoding="utf-8")))
    sc = Scenario(args.sid)
    guarded(sc, lambda s: CHILD_SCENARIOS[args.sid](ctx, s), label=f"scenario {args.sid}")
    result = sc.finish()
    Path(args.out).write_text(json.dumps(result), encoding="utf-8")
    return 0


# --------------------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------------------

CELL = {"pass": "PASS", "fail": "FAIL", "skipped": "SKIPPED"}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def package_version(files: list[dict], spec: str) -> str | None:
    """The version of the package that was tested, read from the wheel or sdist file name."""
    for item in files:
        found = re.match(r"liaison[_-]sync-(\d[^-]*?)(?:-py|\.tar\.gz$)", item["name"])
        if found:
            return found.group(1)
    return spec or None


def load_images(work: Path) -> list[dict]:
    images = []
    for folder in sorted(p for p in work.iterdir() if p.is_dir() and (p / "meta.json").exists()):
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        result = {}
        if (folder / "result.json").exists():
            result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        images.append({"slug": folder.name, "meta": meta, "result": result})
    return images


def build_report(args) -> dict:
    work = Path(args.work)
    dist = Path(args.dist) if args.dist and Path(args.dist).exists() else None
    files = []
    if dist:
        for path in sorted(dist.iterdir()):
            if path.is_file():
                files.append({"name": path.name, "digest": f"sha256:{sha256(path)}", "bytes": path.stat().st_size})
    images = load_images(work)
    overall = all(i["result"].get("ok") and i["meta"].get("exit_code") == 0 for i in images) and bool(images)
    return {
        "generated": args.finished,
        "started": args.started,
        "ok": overall,
        "mode": args.mode,
        "source": {
            "version_spec": args.version or None,
            "package_version": package_version(files, args.version),
        },
        "artifacts": files,
        "readme_commands_found": [c for c in args.readme_commands.split("|") if c],
        "images": images,
    }


def render_markdown(report: dict) -> str:
    lines: list[str] = []
    add = lines.append
    images = report["images"]
    add("# Fresh install test report")
    add("")
    verdict = "PASS" if report["ok"] else "FAIL"
    add(f"**Result: {verdict}.** Started {report['started']}, finished {report['generated']}.")
    add("")
    add(
        "Liaison was installed and exercised on clean containers that hold nothing of the developer's machine: "
        "no mounted home directory, no `LIAISON_*` variables, no prior configuration, and an ordinary non-root user. "
        "The only read-only mounts are the built packages and the test driver."
    )
    add("")
    if report["mode"] == "pypi":
        pinned = report["source"]["version_spec"]
        source = f"`liaison-sync{'==' + pinned if pinned else ''}` from PyPI"
    else:
        source = "the wheel and sdist built from this checkout"
    version = report["source"]["package_version"]
    add(f"Tested artifact: {source}{f', version {version}' if version else ''}.")
    add("")
    for artifact in report["artifacts"]:
        add(f"* `{artifact['name']}`, {artifact['bytes']:,} bytes, `{artifact['digest']}`")
    add("")

    add("## Scenario matrix")
    add("")
    header = "| Scenario | " + " | ".join(f"`{i['meta']['image']}`" for i in images) + " |"
    add(header)
    add("|---|" + "---|" * len(images))
    for sid in ORDER:
        cells = []
        for item in images:
            found = next((s for s in item["result"].get("scenarios", []) if s["id"] == sid), None)
            if not found:
                cells.append("not run")
                continue
            cell = CELL[found["status"]]
            if found["status"] == "pass" and found["skipped"]:
                cell += f" ({found['skipped']} skipped)"
            cells.append(cell)
        add(f"| ({sid}) {SCENARIOS[sid]} | " + " | ".join(cells) + " |")
    add("")

    add("## What was tested")
    add("")
    for sid in ORDER:
        add(f"* **({sid})** {SCENARIOS[sid]}.")
    add("")
    if report["readme_commands_found"]:
        commands = ", ".join(f"`{c}`" for c in report["readme_commands_found"])
        add(f"README commands exercised as written (the wheel's path stands in for the package name): {commands}.")
        add("")

    add("## Environments")
    add("")
    add("| Image | Digest | Python | OS | liaison-sync | mcp | pydantic | pipx | uv |")
    add("|---|---|---|---|---|---|---|---|---|")
    for item in images:
        r, m = item["result"], item["meta"]
        v, t = r.get("versions", {}), r.get("tools", {})
        digest = (m.get("digest") or "unknown").split("@")[-1]
        add(
            f"| `{m['image']}` | `{digest[:19]}...` | {r.get('python', {}).get('version', '?')} | {r.get('os', '?')} "
            f"| {v.get('liaison-sync', '?')} | {v.get('mcp', '?')} | {v.get('pydantic', '?')} "
            f"| {t.get('pipx', 'skipped')} | {t.get('uv', 'skipped')} |"
        )
    add("")
    add("Full digests:")
    add("")
    for item in images:
        add(f"* `{item['meta']['image']}`: `{item['meta'].get('digest') or 'unknown'}`")
    add("")

    add("## Skipped")
    add("")
    skipped = [
        (i["meta"]["image"], s["id"], c)
        for i in images
        for s in i["result"].get("scenarios", [])
        for c in s["checks"]
        if c["status"] == "skipped"
    ]
    if skipped:
        for image, sid, check in skipped:
            add(f"* `{image}`, scenario ({sid}), {check['name']}: {check['detail']}")
    else:
        add("Nothing was skipped.")
    add("")

    add("## Failures")
    add("")
    failures = [
        (i["meta"]["image"], s["id"], c)
        for i in images
        for s in i["result"].get("scenarios", [])
        for c in s["checks"]
        if c["status"] == "fail"
    ]
    for item in images:
        if item["meta"].get("exit_code") != 0 and not item["result"]:
            failures.append(
                (
                    item["meta"]["image"],
                    "-",
                    {
                        "name": "the container did not produce a result",
                        "detail": f"exit code {item['meta'].get('exit_code')}",
                    },
                )
            )
    if failures:
        for image, sid, check in failures:
            add(f"* `{image}`, scenario ({sid}), {check['name']}")
            add("")
            add("  ```")
            add("  " + clip(check["detail"], 700).replace("\n", "\n  "))
            add("  ```")
    else:
        add("None.")
    add("")

    add("## Observations")
    add("")
    seen: dict[tuple[str, str, str], list[str]] = {}
    for item in images:
        for s in item["result"].get("scenarios", []):
            for c in s["checks"]:
                if c["status"] == "info" and c["name"] in (
                    "observation",
                    "does the install check mention damaged lines?",
                ):
                    seen.setdefault((s["id"], c["name"], c["detail"]), []).append(item["meta"]["image"])
    for (sid, _, detail), where in seen.items():
        everywhere = len(where) == len(images)
        add(f"* ({sid}) {detail} Seen on {'every image' if everywhere else ', '.join(f'`{w}`' for w in where)}.")
    if not seen:
        add("None.")
    add("")

    add("## What this report does not cover")
    add("")
    add(
        "Windows and macOS cannot be run on this machine, because containers always run on the Linux kernel "
        "of their host. "
        "Those platforms are covered by the CI matrix only (the test and smoke jobs in "
        "`.github/workflows/ci.yml` run on `windows-latest` and `macos-latest`). "
        "Real Claude Code, Codex, Cursor and OpenCode installations were not used: "
        "their configuration directories and transcripts are fixtures, and the `claude` and `opencode` commands in "
        "scenario (c) are stubs that record their arguments."
    )
    add("")

    add("## Details per image")
    add("")
    for item in images:
        r, m = item["result"], item["meta"]
        add(f"### `{m['image']}`")
        add("")
        add(
            f"Container exit code {m.get('exit_code')}, {m.get('seconds')} s wall clock. "
            f"Raw log: `logs/{item['slug']}.txt`."
        )
        add("")
        add("| Scenario | Result | Checks passed | Failed | Skipped | Duration |")
        add("|---|---|---|---|---|---|")
        for s in r.get("scenarios", []):
            add(
                f"| ({s['id']}) | {CELL[s['status']]} | {s['passed']} | {s['failed']} | {s['skipped']} "
                f"| {s['duration_seconds']} s |"
            )
        add("")
        for s in r.get("scenarios", []):
            add(f"<details><summary>({s['id']}) {s['title']}: {len(s['checks'])} checks</summary>")
            add("")
            for c in s["checks"]:
                mark = {"pass": "ok", "fail": "FAIL", "skipped": "SKIPPED", "info": "info"}[c["status"]]
                detail = f": {one_line(c['detail'], 160)}" if c["detail"] and c["status"] != "pass" else ""
                add(f"* {mark}, {c['name']}{detail}")
            add("")
            add("</details>")
            add("")
    return "\n".join(lines).replace("\r", "") + "\n"


def command_report(args) -> int:
    report = build_report(args)
    if args.format == "json":
        print(json.dumps(report, indent=2))
    else:
        print(render_markdown(report), end="")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("run")
    p.add_argument("--image", required=True)
    p.add_argument("--mode", choices=["wheel", "pypi"], default="wheel")
    p.add_argument("--version", default="")
    p.add_argument("--dist", default="")
    p.add_argument("--fixtures", required=True)
    p.add_argument("--only", default="".join(ORDER), help="scenario letters to run, for debugging")
    p.set_defaults(func=command_run)

    p = sub.add_parser("scenario")
    p.add_argument("sid", choices=sorted(CHILD_SCENARIOS))
    p.add_argument("--ctx", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=command_scenario)

    p = sub.add_parser("report")
    p.add_argument("--work", required=True)
    p.add_argument("--dist", default="")
    p.add_argument("--format", choices=["md", "json"], required=True)
    p.add_argument("--mode", default="wheel")
    p.add_argument("--version", default="")
    p.add_argument("--started", default="")
    p.add_argument("--finished", default="")
    p.add_argument("--readme-commands", default="")
    p.set_defaults(func=command_report)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
