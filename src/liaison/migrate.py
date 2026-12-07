"""Bring stranded stores home.

Worktree checkouts, scratch folders and automation runs each created a store of
their own before project identity was resolved. The entries are not lost; they
are in a drawer nobody opens. This module plans and performs the copy into the
project's canonical store, leaving the originals untouched so a migration is
safe to stop, inspect and repeat.

It is deliberately conservative: it only moves a store when the mapping is
stated by an alias someone registered (`liaison projects link`). It never
guesses from a title, and it never deletes the source.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from . import registry
from .schema import Entry
from .store import Store, default_root


def _roots(root: str | os.PathLike | None = None) -> Path:
    return Path(root) if root else Path(default_root())


def _read_entries(root: Path, workspace: str) -> list[Entry]:
    path = root / workspace / "entries.jsonl"
    if not path.is_file():
        return []
    out: list[Entry] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            out.append(Entry(**json.loads(line)))
        except Exception:
            continue
    return out


def store_names(root: str | os.PathLike | None = None) -> list[str]:
    base = _roots(root)
    if not base.is_dir():
        return []
    return sorted(d.name for d in base.iterdir() if (d / "entries.jsonl").is_file())


# --- mappings ------------------------------------------------------------------


def _alias_mapping(names: list[str], root: str | os.PathLike | None = None) -> dict[str, str]:
    aliases = registry.load(root)["aliases"]
    return {name: aliases[name.lower()] for name in names if name.lower() in aliases and aliases[name.lower()] != name}


# --- planning and applying ----------------------------------------------------


def plan(root: str | os.PathLike | None = None) -> list[dict]:
    """What would move, where to, and how many entries are not there yet."""
    base = _roots(root)
    names = store_names(root)
    mappings: dict[str, tuple[str, str]] = {}
    for source, target in _alias_mapping(names, root).items():
        mappings[source] = (target, "project alias")

    target_entries: dict[str, set[str]] = {}
    rows: list[dict] = []
    for source, (target, reason) in sorted(mappings.items()):
        if source == target or source not in names:
            continue
        # Scratch stores are disposable by definition. Copying one into a real
        # project's memory trades one kind of clutter for a worse one.
        if target == "scratch":
            continue
        entries = _read_entries(base, source)
        if not entries:
            continue
        if target not in target_entries:
            target_entries[target] = {e.id for e in _read_entries(base, target)}
        already = sum(1 for e in entries if e.id in target_entries[target])
        row = {
            "source": source,
            "target": target,
            "reason": reason,
            "entries": len(entries),
            "new": len(entries) - already,
            "already": already,
        }
        rows.append(row)
    return rows


def apply(rows: list[dict], root: str | os.PathLike | None = None) -> dict:
    """Copy every not-yet-present entry into its target. Sources stay intact."""
    base = _roots(root)
    result = {"sources": 0, "copied": 0, "skipped": 0}
    for row in rows:
        source, target = row["source"], row["target"]
        target_store = Store(target, base)
        existing = {e.id for e in target_store.all()}
        for entry in _read_entries(base, source):
            if entry.id in existing:
                result["skipped"] += 1
                continue
            target_store.append(entry.model_copy(update={"workspace": target}))
            existing.add(entry.id)
            result["copied"] += 1
        result["sources"] += 1
    report = base / "migration-report.json"
    if rows:
        report.write_text(json.dumps({"rows": rows, "result": result}, indent=2) + "\n", encoding="utf-8")
        result["report"] = str(report)
    return result
