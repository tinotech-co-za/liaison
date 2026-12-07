"""The project registry: the names a person actually uses.

A store is a directory. A project is not. A worktree, a scratch folder
and a canonical checkout all serve the same project under three different
directory names, so recording by directory name alone scatters one project's
context across dozens of stores that no next session opens.

This file is the small, plain-JSON place that says which names mean the same
project. It lives beside the stores (``~/.liaison/projects.json``) so every
client, script and migration can read it without a database or a service.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path


def default_root(root: str | os.PathLike | None = None) -> Path:
    return Path(root or os.environ.get("LIAISON_HOME", Path.home() / ".liaison"))


def registry_path(root: str | os.PathLike | None = None) -> Path:
    return default_root(root) / "projects.json"


def _clean(data: object) -> dict:
    """A damaged or hand-edited file must never take the resolver down."""
    if not isinstance(data, dict):
        data = {}
    aliases = data.get("aliases")
    paths = data.get("paths")
    return {
        "aliases": {str(k).lower(): str(v) for k, v in aliases.items()} if isinstance(aliases, dict) else {},
        "paths": {str(k): str(v) for k, v in paths.items()} if isinstance(paths, dict) else {},
    }


def load(root: str | os.PathLike | None = None) -> dict:
    try:
        return _clean(json.loads(registry_path(root).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {"aliases": {}, "paths": {}}


def save(data: dict, root: str | os.PathLike | None = None) -> dict:
    clean = _clean(data)
    path = registry_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(clean, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return clean


def _fold(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def canonical(name: str, root: str | os.PathLike | None = None) -> str:
    """The canonical workspace name for an alias, or the name itself.

    Matching ignores case, spaces and punctuation, so an alias typed the way a
    person says it ("Site Quality Hill-Climb") finds a name written another way.
    """
    name = (name or "").strip()
    if not name:
        return ""
    aliases = load(root)["aliases"]
    if name.lower() in aliases:
        return aliases[name.lower()]
    wanted = _fold(name)
    for alias, workspace in aliases.items():
        if _fold(alias) == wanted:
            return workspace
    return name


def register_alias(alias: str, workspace: str, root: str | os.PathLike | None = None) -> dict:
    alias, workspace = (alias or "").strip(), (workspace or "").strip()
    if not alias or not workspace:
        raise ValueError("alias and workspace are both required")
    data = load(root)
    data["aliases"][alias.lower()] = workspace
    return save(data, root)


def unregister_alias(alias: str, root: str | os.PathLike | None = None) -> dict:
    data = load(root)
    data["aliases"].pop((alias or "").strip().lower(), None)
    return save(data, root)


def link_path(path: str | os.PathLike, workspace: str, root: str | os.PathLike | None = None) -> dict:
    """Pin a directory to a workspace, for the cases no marker can cover."""
    path, workspace = str(Path(path).expanduser()), (workspace or "").strip()
    if not workspace:
        raise ValueError("workspace is required")
    data = load(root)
    data["paths"][path] = workspace
    return save(data, root)


def unlink_path(path: str | os.PathLike, root: str | os.PathLike | None = None) -> dict:
    data = load(root)
    data["paths"].pop(str(Path(path).expanduser()), None)
    return save(data, root)


def path_workspace(path: str | os.PathLike, root: str | os.PathLike | None = None) -> str:
    """The workspace whose registered path is the longest prefix of `path`."""
    target = Path(path).expanduser().resolve()
    best, best_len = "", -1
    for raw, name in load(root)["paths"].items():
        try:
            base = Path(raw).expanduser().resolve()
        except OSError:
            continue
        try:
            target.relative_to(base)
        except ValueError:
            continue
        length = len(str(base))
        if length > best_len:
            best, best_len = name, length
    return best
