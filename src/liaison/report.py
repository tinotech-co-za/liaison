"""A usage report, because the failures are silent.

An empty resume looks exactly like a project with no history. A note written
into a worktree store looks exactly like a note written into the project. The
first honest signal most people get is re-explaining something they already
explained, weeks later. This module turns the store into the numbers that make
those failures visible: how much is raw capture, how much is stranded, how many
notes are reachable by project name, how often a resume landed somewhere else.
"""

from __future__ import annotations

import collections
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from .store import default_root

_CURATED = ("decision", "fact", "question", "state", "artifact")
_RAW = ("transcript", "conversation")
_NOISE = ("boundary", "heartbeat")


def _classify(name: str) -> str:
    if name.startswith(("t3-", "codex-", "mcp:")):
        return "worktree/thread"
    return "named project"


def _age_days(created_at: str, now: datetime) -> float:
    try:
        then = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        if then.tzinfo is None:
            then = then.replace(tzinfo=timezone.utc)
        return max(0.0, (now - then).total_seconds() / 86400)
    except ValueError:
        return 0.0


def _stores(base: Path) -> list[tuple[str, list[dict]]]:
    out = []
    if not base.is_dir():
        return out
    for directory in sorted(base.iterdir()):
        log = directory / "entries.jsonl"
        if not log.is_file():
            continue
        rows = []
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):  # a line that is valid JSON but not an entry is damage too
                    rows.append(row)
        if rows:
            out.append((directory.name, rows))
    return out


def store_report(root: str | os.PathLike | None = None) -> dict:
    base = Path(root) if root else Path(default_root())
    now = datetime.now(timezone.utc)
    stores = _stores(base)
    by_class: dict[str, int] = collections.Counter()
    kinds: collections.Counter = collections.Counter()
    curated_by_class: dict[str, int] = collections.Counter()
    total = 0
    duplicates = 0
    duplicate_examples: list[dict] = []
    current_states = 0
    stale_states = 0
    last_write = ""

    for name, rows in stores:
        cls = _classify(name)
        by_class[cls] += 1
        total += len(rows)
        seen: set[tuple[str, str]] = set()
        for row in rows:
            kind = row.get("kind") or ""
            kinds[kind] += 1
            if kind in _CURATED:
                curated_by_class[cls] += 1
            if kind not in _RAW and kind not in _NOISE:
                key = (kind, (row.get("title") or "").strip())
                if key in seen:
                    duplicates += 1
                    if len(duplicate_examples) < 5:
                        duplicate_examples.append({"store": name, "kind": kind, "title": key[1][:80]})
                seen.add(key)
            if kind == "state" and (row.get("status") or "current") == "current":
                current_states += 1
                if _age_days(row.get("created_at") or "", now) > 7:
                    stale_states += 1
            stamp = row.get("created_at") or ""
            if stamp > last_write:
                last_write = stamp

    curated = sum(curated_by_class.values())
    raw = sum(kinds[k] for k in _RAW)
    return {
        "generated_at": now.isoformat(timespec="seconds"),
        "stores": len(stores),
        "stores_by_class": dict(by_class),
        "entries": total,
        "kinds": dict(kinds),
        "curated": curated,
        "curated_by_class": dict(curated_by_class),
        "raw": raw,
        "raw_share": round(raw / total, 3) if total else 0.0,
        "reachable_by_name": curated_by_class.get("named project", 0),
        "reachable_share": round(curated_by_class.get("named project", 0) / curated, 3) if curated else 0.0,
        "duplicate_kind_title": duplicates,
        "duplicate_examples": duplicate_examples,
        "current_states": current_states,
        "stale_current_states": stale_states,
        "last_write": last_write,
    }


def render(report: dict) -> str:
    lines = [
        f"Liaison usage report - {report['generated_at'][:10]}",
        "",
        f"stores            {report['stores']}  {report['stores_by_class']}",
        f"entries           {report['entries']}",
        f"curated notes     {report['curated']}  (reachable by project name: "
        f"{report['reachable_by_name']}, {report['reachable_share']:.0%})",
        f"raw capture       {report['raw']}  ({report['raw_share']:.0%} of all entries)",
        f"duplicates        {report['duplicate_kind_title']} repeated kind+title entries",
        f"current states    {report['current_states']}  ({report['stale_current_states']} older than 7 days)",
        f"last write        {report['last_write'][:16].replace('T', ' ')}",
    ]
    return "\n".join(lines)
