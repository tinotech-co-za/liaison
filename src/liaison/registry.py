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


def _key(name: str) -> str:
    """How two spellings are compared. A name with no letters or digits to fold stays as it is."""
    return _fold(name) or name.lower()


def _alias_for(name: str, aliases: dict[str, str]) -> str | None:
    """The registered alias that `name` is a spelling of, if any."""
    if name.lower() in aliases:
        return name.lower()
    wanted = _key(name)
    return next((alias for alias in aliases if _key(alias) == wanted), None)


def canonical(name: str, root: str | os.PathLike | None = None) -> str:
    """The canonical workspace name for an alias, or the name itself.

    Matching ignores case, spaces and punctuation, so an alias typed the way a
    person says it ("Site Quality Hill-Climb") finds a name written another way.
    Links are followed to their end. Links that go round in a circle, which only
    a hand-edited file can hold, name no canonical store, so the name is kept.
    """
    name = (name or "").strip()
    if not name:
        return ""
    aliases = load(root)["aliases"]
    current, seen = name, {_key(name)}
    while (alias := _alias_for(current, aliases)) is not None:
        target = aliases[alias]
        if not target:
            break
        if _key(target) == _key(current):  # only the spelling differs
            return target
        if _key(target) in seen:
            return name
        seen.add(_key(target))
        current = target
    return current


def register_alias(alias: str, workspace: str, root: str | os.PathLike | None = None) -> dict:
    alias, workspace = (alias or "").strip(), (workspace or "").strip()
    if not alias or not workspace:
        raise ValueError("alias and workspace are both required")
    data = load(root)
    aliases = data["aliases"]
    # The newest link wins. If the target already leads back to this alias, the target stops being
    # an alias itself, so that it is where every name in the old loop now ends up.
    first = _alias_for(workspace, aliases)
    current, seen = workspace, set()
    while (older := _alias_for(current, aliases)) is not None and older not in seen:
        seen.add(older)
        current = aliases[older]
        if _key(current) == _key(alias):
            del aliases[first]
            break
    for older in [a for a in aliases if _key(a) == _key(alias)]:
        del aliases[older]
    aliases[alias.lower()] = workspace
    return save(data, root)


def unregister_alias(alias: str, root: str | os.PathLike | None = None) -> dict:
    data = load(root)
    data["aliases"].pop((alias or "").strip().lower(), None)
    return save(data, root)


def resolve_path(path: str | os.PathLike) -> str:
    """The absolute form of a folder, which is what the registry stores."""
    return str(Path(path).expanduser().resolve())


def _drop_path(paths: dict[str, str], path: str | os.PathLike) -> None:
    """Remove every pin for `path`: as typed, and any absolute spelling of the same folder."""
    typed, resolved = str(Path(path).expanduser()), resolve_path(path)
    for raw in list(paths):
        if raw in (typed, resolved) or (Path(raw).expanduser().is_absolute() and resolve_path(raw) == resolved):
            del paths[raw]


def link_path(path: str | os.PathLike, workspace: str, root: str | os.PathLike | None = None) -> dict:
    """Pin a directory to a workspace, for the cases no marker can cover."""
    workspace = (workspace or "").strip()
    if not workspace:
        raise ValueError("workspace is required")
    data = load(root)
    _drop_path(data["paths"], path)
    data["paths"][resolve_path(path)] = workspace
    return save(data, root)


def unlink_path(path: str | os.PathLike, root: str | os.PathLike | None = None) -> dict:
    data = load(root)
    _drop_path(data["paths"], path)
    return save(data, root)


def path_workspace(path: str | os.PathLike, root: str | os.PathLike | None = None) -> str:
    """The workspace whose registered path is the longest prefix of `path`."""
    target = Path(path).expanduser().resolve()
    best, best_len = "", -1
    for raw, name in load(root)["paths"].items():
        # A relative entry would mean a different folder wherever it is read from.
        if not Path(raw).expanduser().is_absolute():
            continue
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
