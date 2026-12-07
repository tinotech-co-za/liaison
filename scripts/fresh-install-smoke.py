#!/usr/bin/env python3
"""Smoke test for an installed Liaison: start the MCP server and talk to it.

Run it with the interpreter of the environment Liaison was installed into. It starts
`liaison-mcp` as a subprocess against a throwaway LIAISON_HOME, performs the MCP
handshake, checks the six tools are listed, and calls liaison_note, liaison_status and
liaison_search. It exits 0 when everything passes and 1 on the first failure.

Only the standard library and the `mcp` SDK are used, and it runs on Linux, macOS and
Windows.

    python scripts/fresh-install-smoke.py
"""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path

EXPECTED_TOOLS = {
    "liaison_note",
    "liaison_resume",
    "liaison_search",
    "liaison_supersede",
    "liaison_handoff",
    "liaison_status",
}
TIMEOUT_SECONDS = 60
MARKER = "smoke-test-marker-7f3a"


class SmokeFailure(Exception):
    pass


def check(condition: bool, message: str) -> None:
    if not condition:
        raise SmokeFailure(message)
    print(f"ok   {message}")


def server_command() -> tuple[str, list[str]]:
    """The installed `liaison-mcp` next to this interpreter, else `python -m liaison.server`."""
    bin_dir = Path(sys.executable).parent
    for name in ("liaison-mcp", "liaison-mcp.exe"):
        candidate = bin_dir / name
        if candidate.exists():
            return str(candidate), []
    found = shutil.which("liaison-mcp")
    if found:
        return found, []
    return sys.executable, ["-m", "liaison.server"]


def text_of(result) -> str:
    parts = [getattr(item, "text", "") for item in (getattr(result, "content", None) or [])]
    return "\n".join(part for part in parts if part)


async def run(home: str) -> None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    command, args = server_command()
    env = {key: value for key, value in os.environ.items() if not key.startswith("LIAISON_")}
    env.update(
        {
            "LIAISON_HOME": home,
            "LIAISON_WORKSPACE": "smoke-test",
            "LIAISON_AGENT": "smoke-test",
            "LIAISON_NO_PLUGINS": "1",
        }
    )
    params = StdioServerParameters(command=command, args=args, env=env)
    print(f"server: {command} {' '.join(args)}".rstrip())

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            check(True, "MCP handshake completed")

            listed = await session.list_tools()
            names = {tool.name for tool in listed.tools}
            check(names == EXPECTED_TOOLS, f"exactly the six tools are listed ({', '.join(sorted(names))})")

            note = await session.call_tool(
                "liaison_note",
                {"kind": "decision", "title": f"Smoke test decision {MARKER}", "body": "Written by the smoke test."},
            )
            check(not getattr(note, "isError", False), "liaison_note succeeded")

            status = await session.call_tool("liaison_status", {})
            check(not getattr(status, "isError", False), "liaison_status succeeded")
            check("smoke-test" in text_of(status), "liaison_status reports the smoke-test workspace")

            found = await session.call_tool("liaison_search", {"query": MARKER})
            check(not getattr(found, "isError", False), "liaison_search succeeded")
            check(MARKER in text_of(found), "liaison_search returns the note that was just written")

    log = Path(home) / "smoke-test" / "entries.jsonl"
    check(log.is_file() and MARKER in log.read_text(encoding="utf-8"), "the entry is in the store on disk")


def main() -> int:
    home = tempfile.mkdtemp(prefix="liaison-smoke-")
    try:
        asyncio.run(asyncio.wait_for(run(home), timeout=TIMEOUT_SECONDS))
    except SmokeFailure as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # any other error is also a failure, with its type for diagnosis
        print(f"FAIL {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(home, ignore_errors=True)
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
