"""Finding the right store when the client has no idea where it is.

Workspace resolution assumes the client was launched inside a project, which
is true of coding clients and false of chat apps -- ChatGPT and the Claude
desktop app have no project directory, so they land in `default`, find it
empty, and report that there is nothing to resume. The context was never lost.
It was looked for in the wrong drawer, and the tool said "empty" instead of
"not here, but I can see it over there".

So every lookup that comes up empty must end in a signpost, and any client
must be able to name a conversation directly -- by the short code a handoff
prints, or by the project name in whatever capitalisation a human types it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import registry
from .store import Store, default_root


def _norm(text: str) -> str:
    """Fold a name to its comparable core: 'My App' == 'my-app'."""
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def list_workspaces(root: Path | None = None) -> list[dict]:
    """Every store on this machine, busiest-recent first, empty ones dropped."""
    base = Path(root or default_root())
    if not base.is_dir():
        return []

    found: list[dict] = []
    for directory in sorted(base.iterdir()):
        log = directory / "entries.jsonl"
        if not log.is_file():
            continue
        entries, last, agent = 0, "", ""
        try:
            for line in log.read_text(encoding="utf-8", errors="replace").split("\n"):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                entries += 1
                if row.get("created_at", "") > last:
                    last = row.get("created_at", "")
                    agent = (row.get("provenance") or {}).get("agent") or ""
        except OSError:
            continue
        if entries:
            found.append(
                {
                    "name": directory.name,
                    "path": str(directory),
                    "entries": entries,
                    "last_written": last,
                    "last_agent": agent,
                }
            )
    return sorted(found, key=lambda w: w["last_written"], reverse=True)


def resolve(ref: str, root: Path | None = None) -> list[dict]:
    """Find what a human or a model meant by `ref`.

    Tried in order of confidence, and the first tier that matches anything
    wins -- so an exact workspace name is never diluted by fuzzy matches that
    happen to share a substring. Returns a list because the honest response to
    an ambiguous reference is to offer the options, not to pick one.
    """
    ref = (ref or "").strip()
    if not ref:
        return []

    spaces = list_workspaces(root)
    wanted = _norm(ref)

    exact = [w for w in spaces if w["name"] == ref]
    if exact:
        return exact

    folded = [w for w in spaces if _norm(w["name"]) == wanted]
    if folded:
        return folded

    # An alias the person registered (a product name for a repo, a nickname
    # for a scratch folder) is as explicit as an exact store name.
    alias = registry.canonical(ref)
    if alias and alias != ref:
        by_alias = [w for w in spaces if w["name"] == alias]
        if by_alias:
            return by_alias

    # A short code printed by a handoff: the id of the boundary entry it wrote.
    if re.fullmatch(r"[0-9a-f]{4,12}", ref.lower()):
        by_id = [w for w in spaces if _entry_ids(w).intersection(_prefixes(ref.lower(), w))]
        if by_id:
            return by_id

    partial = [w for w in spaces if wanted and wanted in _norm(w["name"])]
    return partial


def _entry_ids(workspace: dict) -> set[str]:
    ids: set[str] = set()
    log = Path(workspace["path"]) / "entries.jsonl"
    try:
        for line in log.read_text(encoding="utf-8", errors="replace").split("\n"):
            if line.strip():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    ids.add(row.get("id", ""))
    except OSError:
        pass
    return ids


def _prefixes(ref: str, workspace: dict) -> set[str]:
    return {i for i in _entry_ids(workspace) if i.startswith(ref)}


def describe(workspaces: list[dict]) -> str:
    """Render options for a model that has to ask which one was meant."""
    lines = []
    for w in workspaces:
        when = w["last_written"][:16].replace("T", " ") or "unknown"
        who = w["last_agent"] or "unknown client"
        lines.append(f"- `{w['name']}`: {w['entries']} entries, last written {when} by {who}")
    return "\n".join(lines)


def store_for(workspace_name: str, root: Path | None = None) -> Store:
    return Store(workspace_name, Path(root) if root else None)
