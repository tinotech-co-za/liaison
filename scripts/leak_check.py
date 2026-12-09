#!/usr/bin/env python3
"""Leak and secret gate for a public repository.

Scans the working tree, the git metadata and, on request, the full history and
the built distributions, for text that must not be published: credentials,
private addresses, personal paths, stray email addresses, the wrong spelling of
the organisation name and files that never belong in a package.

Run it through ``scripts/leak-check.sh``. See the "Leak check" section in
CONTRIBUTING.md for the options. Python 3.10 or newer, standard library only.

Exit status: 0 clean, 1 findings, 2 usage or internal error.

The generic rules live in ``scripts/leak-denylist.txt``. Project specific terms
are never committed: a maintainer passes them in an untracked file with
``--extra FILE`` or the ``LEAK_CHECK_EXTRA`` environment variable. Matches of an
extra pattern are reported by number only, never by their text.
"""

from __future__ import annotations

import argparse
import dataclasses
import fnmatch
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tarfile
import traceback
import zipfile
from collections import Counter
from email.parser import Parser
from pathlib import Path, PurePosixPath

DENYLIST_REL = "scripts/leak-denylist.txt"
ALLOW_REL = "scripts/leak-allow.txt"

# Binary files that may be committed. Their embedded text is still scanned.
BINARY_OK = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".woff", ".woff2", ".ttf", ".otf", ".eot", ".pdf"}
)
MAX_MEMBER_BYTES = 64 * 1024 * 1024

BUILTIN_RULES = {
    "unexpected-binary": "Binary file whose type is not on the allowed list",
    "dist-stray-member": "Archive member that does not belong in a distribution",
    "dist-untracked-member": "Archive member that does not correspond to a file tracked by git",
    "dist-oversized-member": "Archive member too large to scan",
    "bad-suppression": "Suppression comment without a reason",
}

SUPPRESS_RE = re.compile(r"leak-check:\s*allow\s+([A-Za-z0-9_.:-]+(?:,[A-Za-z0-9_.:-]+)*)(.*)$")
STRING_RUN_RE = re.compile(rb"[\x20-\x7e]{6,}")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
COMMIT_IDENTITY_RE = re.compile(r"(?:author|committer) [^<>]* <([^<>\s]+)> \d+ [+-]\d{4}")
ATTRIBUTION_TRAILER_RE = re.compile(r"(?:Co-authored-by|Signed-off-by): [^<>]* <([^<>\s]+)>", re.IGNORECASE)


class UsageError(Exception):
    """A problem with the command line, the rule files or the environment."""


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Rule:
    id: str
    description: str
    regex: re.Pattern[str]
    allow: list[re.Pattern[str]] = dataclasses.field(default_factory=list)
    scope: str = "all"  # content, name or all
    redact: bool = False
    min_entropy: float | None = None
    extra: bool = False

    def applies(self, scope: str) -> bool:
        return self.scope in ("all", scope)

    def find(self, text: str):
        """Yield (start, end, value_start, value_end) for each live match."""
        has_value = "v" in self.regex.groupindex
        for m in self.regex.finditer(text):
            if m.end() == m.start():
                continue
            whole = m.group(0)
            if any(a.search(whole) for a in self.allow):
                continue
            if has_value and m.group("v") is not None:
                vs, ve = m.span("v")
            else:
                vs, ve = m.span()
            if self.min_entropy is not None and entropy(text[vs:ve]) < self.min_entropy:
                continue
            yield m.start(), m.end(), vs, ve


def entropy(value: str) -> float:
    """Shannon entropy of the value in bits per character."""
    if not value:
        return 0.0
    total = len(value)
    return -sum(n / total * math.log2(n / total) for n in Counter(value).values())


def parse_denylist(text: str, source: str) -> list[Rule]:
    blocks: list[tuple[str, dict[str, list[str]], int]] = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        header = re.fullmatch(r"\[([A-Za-z0-9_.-]+)\]", line)
        if header:
            blocks.append((header.group(1), {}, number))
            continue
        pair = re.match(r"([A-Za-z][A-Za-z-]*)\s*=\s*(.*)$", raw.strip())
        if not pair or not blocks:
            raise UsageError(f"{source}:{number}: expected [rule-id] or key = value")
        blocks[-1][1].setdefault(pair.group(1).lower(), []).append(pair.group(2).rstrip())
    rules: list[Rule] = []
    seen: set[str] = set()
    for rule_id, fields, number in blocks:
        if rule_id in seen or rule_id in BUILTIN_RULES:
            raise UsageError(f"{source}:{number}: duplicate or reserved rule id {rule_id}")
        seen.add(rule_id)
        unknown = set(fields) - {"description", "pattern", "allow", "scope", "redact", "min-entropy"}
        if unknown or "pattern" not in fields:
            raise UsageError(f"{source}:{number}: rule {rule_id} has unknown keys or no pattern")
        scope = fields.get("scope", ["all"])[0]
        if scope not in ("all", "content", "name"):
            raise UsageError(f"{source}:{number}: rule {rule_id} has an invalid scope")
        try:
            regex = re.compile(fields["pattern"][0])
            allow = [re.compile(a) for a in fields.get("allow", [])]
            min_entropy = float(fields["min-entropy"][0]) if "min-entropy" in fields else None
        except (re.error, ValueError) as exc:
            raise UsageError(f"{source}:{number}: rule {rule_id} is not valid: {exc}") from exc
        rules.append(
            Rule(
                id=rule_id,
                description=fields.get("description", [rule_id])[0],
                regex=regex,
                allow=allow,
                scope=scope,
                redact=fields.get("redact", ["no"])[0].lower() in ("yes", "true", "1"),
                min_entropy=min_entropy,
            )
        )
    return rules


def parse_extras(text: str) -> list[Rule]:
    """One pattern per line: a case-insensitive literal, or ``re:`` and a regex."""
    rules: list[Rule] = []
    for raw in text.lstrip("﻿").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        index = len(rules) + 1
        try:
            if line.startswith("re:"):
                regex = re.compile(line[3:], re.IGNORECASE)
            else:
                regex = re.compile(re.escape(line), re.IGNORECASE)
        except re.error as exc:
            # The message of a regex error can quote the pattern; say only which one.
            raise UsageError(f"extra pattern {index} is not a valid regular expression") from exc
        rules.append(Rule(id=f"extra:{index}", description="extra pattern", regex=regex, redact=True, extra=True))
    return rules


@dataclasses.dataclass
class AllowEntry:
    glob: str
    rule: str
    reason: str
    line: int
    used: int = 0


def parse_allow(text: str, source: str) -> list[AllowEntry]:
    entries = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 2)
        if len(parts) < 3:
            raise UsageError(f"{source}:{number}: expected 'path-glob rule-id reason'")
        entries.append(AllowEntry(parts[0], parts[1], parts[2], number))
    return entries


# ---------------------------------------------------------------------------
# Findings and the scanner
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Finding:
    rule: str
    path: str
    line: int  # 0 when the finding is not on a line
    loc: str  # printable position: "12", "@4096" or ""
    snippet: str
    surface: str  # tree, git, history or dist
    origin: str = ""
    description: str = ""


class Scanner:
    def __init__(self, rules: list[Rule], extras: list[Rule], allow: list[AllowEntry]):
        self.rules = rules
        self.extras = extras
        self.allow = allow
        self.findings: list[Finding] = []
        self.suppressed: list[dict] = []
        self.allowed: list[dict] = []
        self.notes: list[str] = []
        self.counts: Counter[str] = Counter()
        self._seen: set[tuple] = set()
        self._tree_keys: set[tuple] = set()
        self._history_keys: set[tuple] = set()
        self._descriptions = {r.id: r.description for r in rules}
        self._descriptions.update(BUILTIN_RULES)
        self._redactors = [r for r in rules if r.redact] + extras

    # -- recording -----------------------------------------------------

    def _describe(self, rule_id: str) -> str:
        return self._descriptions.get(rule_id, "extra pattern" if rule_id.startswith("extra:") else rule_id)

    def _snippet(self, rule: Rule, text: str, start: int, end: int, vs: int, ve: int) -> str:
        if rule.extra:
            return "(hidden)"
        lo, hi = max(0, start - 24), min(len(text), end + 24)
        shown = text[lo:vs] + redact(text[vs:ve]) + text[ve:hi] if rule.redact else text[lo:hi]
        # Redact anything else secret-looking inside the same window, and hide extra patterns.
        for other in self._redactors:
            if other.extra:
                shown = other.regex.sub("[extra]", shown)
            elif other is not rule:
                shown = other.regex.sub(lambda m: redact(m.group(0)), shown)
        shown = CONTROL_RE.sub(" ", shown).strip()
        prefix = "..." if lo > 0 else ""
        suffix = "..." if hi < len(text) else ""
        return f"{prefix}{shown}{suffix}"

    def _record(
        self, rule_id: str, path: str, line: int, loc: str, snippet: str, surface: str, origin: str, key: tuple
    ) -> None:
        if surface == "history":
            if key in self._tree_keys or key in self._history_keys:
                return
            self._history_keys.add(key)
        elif surface == "tree":
            self._tree_keys.add(key)
        dedupe = (rule_id, path, loc, snippet, surface, origin)
        if dedupe in self._seen:
            return
        self._seen.add(dedupe)
        for entry in self.allow:
            if entry.rule == rule_id and fnmatch.fnmatchcase(path, entry.glob):
                entry.used += 1
                self.allowed.append({"path": path, "line": line, "rule": rule_id, "reason": entry.reason})
                return
        self.findings.append(
            Finding(rule_id, path, line, loc, snippet, surface, origin, self._describe(rule_id)),
        )

    def _scan_string(
        self,
        path: str,
        text: str,
        scope: str,
        surface: str,
        origin: str,
        line: int,
        loc: str,
        use_generic: bool,
        attribution: tuple[int, int] | None = None,
    ) -> None:
        marker = SUPPRESS_RE.search(text) if scope == "content" else None
        suppress_ids: set[str] = set()
        reason = ""
        if marker:
            suppress_ids = set(marker.group(1).split(","))
            reason = re.sub(r"\s*(?:-->|\*/|\"\"\"|''')\s*$", "", marker.group(2)).strip()
        for rule in (self.rules if use_generic else []) + self.extras:
            if not rule.applies(scope):
                continue
            for start, end, vs, ve in rule.find(text):
                if rule.id == "email-address" and attribution == (vs, ve):
                    continue
                if rule.id in suppress_ids:
                    if reason:
                        self.suppressed.append({"path": path, "line": line, "rule": rule.id, "reason": reason})
                        continue
                    self._record(
                        "bad-suppression",
                        path,
                        line,
                        loc,
                        f"allow {rule.id} needs a reason",
                        surface,
                        origin,
                        ("bad-suppression", path, line),
                    )
                key = (rule.id, path, hashlib.sha256(text[vs:ve].encode("utf-8", "replace")).hexdigest())
                self._record(
                    rule.id, path, line, loc, self._snippet(rule, text, start, end, vs, ve), surface, origin, key
                )

    # -- public scanning helpers ----------------------------------------

    def scan_name(self, path: str, name: str, surface: str, origin: str = "", use_generic: bool = True) -> None:
        self._scan_string(path, name, "name", surface, origin, 0, "", use_generic)

    def scan_text(self, path: str, text: str, surface: str, origin: str = "", use_generic: bool = True) -> None:
        is_commit = surface == "git" and path.startswith("git:commit:")
        header_lines = text.partition("\n\n")[0].count("\n") + 1 if is_commit else 0
        for number, line in enumerate(text.split("\n"), 1):
            if line:
                line = line.rstrip("\r")
                attribution = None
                if is_commit:
                    pattern = COMMIT_IDENTITY_RE if number <= header_lines else ATTRIBUTION_TRAILER_RE
                    match = pattern.fullmatch(line)
                    if match:
                        attribution = match.span(1)
                elif surface == "git" and path == "git:config:user.email":
                    attribution = (0, len(line))
                self._scan_string(path, line, "content", surface, origin, number, str(number), use_generic, attribution)

    def scan_bytes(self, path: str, data: bytes, surface: str, origin: str = "", use_generic: bool = True) -> None:
        """Scan a file's bytes: text by line, binary by its printable string runs."""
        if is_binary(data):
            if PurePosixPath(path).suffix.lower() not in BINARY_OK:
                self._record(
                    "unexpected-binary", path, 0, "", "binary file", surface, origin, ("unexpected-binary", path, "")
                )
            for m in STRING_RUN_RE.finditer(data):
                self._scan_string(
                    path, m.group(0).decode("ascii"), "content", surface, origin, 0, f"@{m.start()}", use_generic
                )
        else:
            self.scan_text(path, data.decode("utf-8", errors="replace"), surface, origin, use_generic)


def redact(value: str) -> str:
    return value[:4] + "..."


def is_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


# ---------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------


class Git:
    def __init__(self, root: Path):
        self.root = root
        self.available = False
        exe = shutil.which("git")
        if not exe:
            return
        self.exe = exe
        top = self.run("rev-parse", "--show-toplevel", check=False)
        if top[0] == 0:
            try:
                self.available = Path(top[1].decode("utf-8", "replace").strip()).resolve() == root.resolve()
            except OSError:
                self.available = False

    def run(self, *args: str, input: bytes | None = None, check: bool = True) -> tuple[int, bytes]:
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
        proc = subprocess.run(
            [self.exe, "-c", "core.quotepath=off", "-C", str(self.root), *args],
            input=input,
            capture_output=True,
            env=env,
        )
        if check and proc.returncode != 0:
            raise UsageError(f"git {args[0]} failed: {proc.stderr.decode('utf-8', 'replace').strip()}")
        return proc.returncode, proc.stdout

    def lines(self, *args: str) -> list[str]:
        return self.run(*args)[1].decode("utf-8", "replace").splitlines()

    def tracked(self) -> list[str]:
        out = self.run("ls-files", "-z", "--cached")[1].decode("utf-8", "replace")
        return [p for p in out.split("\0") if p]

    def tree_paths(self) -> list[str]:
        out = self.run("ls-files", "-z", "--cached", "--others", "--exclude-standard")[1].decode("utf-8", "replace")
        return sorted({p for p in out.split("\0") if p})

    def batch(self, shas: list[str]) -> list[tuple[str, str, bytes]]:
        """Return (sha, type, content) for each object, in order. Missing objects are skipped."""
        if not shas:
            return []
        out = self.run("cat-file", "--batch", input=("\n".join(shas) + "\n").encode("ascii"))[1]
        results = []
        pos = 0
        while pos < len(out):
            eol = out.index(b"\n", pos)
            header = out[pos:eol].decode("ascii", "replace").split()
            pos = eol + 1
            if len(header) == 3 and header[1] != "missing":
                size = int(header[2])
                results.append((header[0], header[1], out[pos : pos + size]))
                pos += size + 1
        return results


def read_tree(root: Path, git: Git) -> list[str]:
    if git.available:
        return git.tree_paths()
    found = []
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d != ".git")
        for name in sorted(files):
            found.append((Path(base) / name).relative_to(root).as_posix())
    return sorted(found)


# ---------------------------------------------------------------------------
# Scan phases
# ---------------------------------------------------------------------------


def scan_tree(scanner: Scanner, root: Path, git: Git, skip: Path | None) -> None:
    for rel in read_tree(root, git):
        full = root / rel
        scanner.scan_name(rel, rel, "tree")
        try:
            if full.is_symlink():
                scanner.scan_text(rel, os.readlink(full), "tree")
                continue
            if not full.is_file():
                continue
            if skip is not None and full.resolve() == skip:
                continue
            data = full.read_bytes()
        except OSError as exc:
            scanner.notes.append(f"could not read {rel}: {exc.__class__.__name__}")
            continue
        scanner.counts["files"] += 1
        generic = rel != DENYLIST_REL
        if not generic:
            scanner.notes.append(
                f"generic rules skipped for {rel} (it holds the pattern definitions); extras still apply"
            )
        scanner.scan_bytes(rel, data, "tree", use_generic=generic)


def scan_git_metadata(scanner: Scanner, git: Git) -> None:
    has_head = git.run("rev-parse", "--verify", "-q", "HEAD", check=False)[0] == 0
    commits = list(
        dict.fromkeys(git.lines("rev-list", "--branches", "--tags", "--remotes", *(["HEAD"] if has_head else [])))
    )
    for sha, _kind, content in git.batch(commits):
        scanner.scan_text(f"git:commit:{sha}", content.decode("utf-8", "replace"), "git")
    scanner.counts["commits"] = len(commits)

    refs = git.lines(
        "for-each-ref",
        "--format=%(refname)%00%(objecttype)%00%(objectname)",
        "refs/heads",
        "refs/tags",
        "refs/remotes",
    )
    tag_objects = []
    for row in refs:
        name, kind, sha = row.split("\0")
        scanner.scan_name(f"git:ref:{name}", name, "git")
        if kind == "tag":
            tag_objects.append((name, sha))
    scanner.counts["refs"] = len(refs)
    for (name, _sha), (_s, _k, content) in zip(tag_objects, git.batch([s for _n, s in tag_objects]), strict=False):
        scanner.scan_text(f"git:tag:{name}", content.decode("utf-8", "replace"), "git")

    for pattern, label in ((r"^remote\..*\.(url|pushurl)$", "remote"), (r"^user\.", "config")):
        rc, out = git.run("config", "--local", "-z", "--get-regexp", pattern, check=False)
        if rc not in (0, 1):
            raise UsageError("git config failed")
        for item in out.decode("utf-8", "replace").split("\0"):
            if not item:
                continue
            key, _, value = item.partition("\n")
            scanner.scan_name(f"git:{label}:{key}", key, "git")
            scanner.scan_text(f"git:{label}:{key}", value, "git")


def scan_history(scanner: Scanner, git: Git) -> None:
    rows = git.lines("rev-list", "--objects", "--branches", "--tags", "--remotes", "HEAD")
    paths: dict[str, str] = {}
    for row in rows:
        sha, _, path = row.partition(" ")
        if path and sha not in paths:
            paths[sha] = path
    batch = git.run("cat-file", "--batch-check", input=("\n".join(paths) + "\n").encode("ascii"))[1] if paths else b""
    blobs = []
    for row in batch.decode("ascii", "replace").splitlines():
        parts = row.split()
        if len(parts) == 3 and parts[1] == "blob":
            blobs.append(parts[0])
    for sha, _kind, content in git.batch(blobs):
        path = paths[sha]
        origin = f"history blob {sha[:7]}"
        scanner.scan_name(path, path, "history", origin)
        generic = path != DENYLIST_REL
        scanner.scan_bytes(path, content, "history", origin, use_generic=generic)
    scanner.counts["blobs"] = len(blobs)


def suffix_index(paths: list[str]) -> dict[str, str]:
    """Map every trailing sub-path of a tracked file to the full path (for wheel members)."""
    index: dict[str, str] = {}
    for path in paths:
        parts = path.split("/")
        for i in range(len(parts)):
            index.setdefault("/".join(parts[i:]), path)
    return index


def iter_members(archive: Path):
    """Yield (name, kind, data) where kind is file, dir or link."""
    if archive.name.endswith(".whl"):
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    yield info.filename.rstrip("/"), "dir", b""
                elif info.file_size > MAX_MEMBER_BYTES:
                    yield info.filename, "oversized", b""
                else:
                    yield info.filename, "file", zf.read(info)
    else:
        with tarfile.open(archive, "r:gz") as tf:
            for info in tf:
                if info.isdir():
                    yield info.name.rstrip("/"), "dir", b""
                elif info.isfile():
                    if info.size > MAX_MEMBER_BYTES:
                        yield info.name, "oversized", b""
                    else:
                        handle = tf.extractfile(info)
                        yield info.name, "file", handle.read() if handle else b""
                elif info.issym() or info.islnk():
                    yield info.name, "link", b""
                else:
                    yield info.name, "other", b""


def stray_reason(kind: str, parts: list[str], expected_top: set[str]) -> str | None:
    if any(part in ("..", "") for part in parts) or parts[0].startswith(("/", "\\")):
        return "path escapes the archive"
    if kind == "whl":
        if any(part.endswith(".egg-info") for part in parts):
            return "egg-info directory inside a wheel"
        top = parts[0]
        if not (top in expected_top or top.endswith((".dist-info", ".data"))):
            return f"top-level '{top}' is not a package of this distribution"
    if any(part in ("build", "dist") for part in parts[:-1]):
        return "build output directory"
    return None


def scan_dist(scanner: Scanner, dist_dir: Path, git: Git) -> None:
    archives = sorted(p for p in dist_dir.iterdir() if p.name.endswith((".tar.gz", ".whl")))
    if not archives:
        raise UsageError(f"no .tar.gz or .whl files found in {dist_dir}")
    tracked = git.tracked() if git.available else []
    tracked_set = set(tracked)
    index = suffix_index(tracked)
    if not git.available:
        scanner.notes.append("dist: not a git repository, so members are not checked against tracked files")
    for archive in archives:
        kind = "whl" if archive.name.endswith(".whl") else "sdist"
        origin = f"archive {archive.name}"
        scanner.counts["archives"] += 1
        members = []
        try:
            members = list(iter_members(archive))
        except (tarfile.TarError, zipfile.BadZipFile, OSError, EOFError) as exc:
            raise UsageError(f"cannot read {archive.name}: {exc.__class__.__name__}") from exc
        names = [m[0] for m in members]

        top_dir = ""
        expected_top: set[str] = set()
        if kind == "sdist":
            tops = Counter(n.split("/")[0] for n in names if n)
            top_dir = tops.most_common(1)[0][0] if tops else ""
        else:
            for name, mkind, data in members:
                if mkind == "file" and name.endswith(".dist-info/top_level.txt"):
                    expected_top.update(
                        line.strip() for line in data.decode("utf-8", "replace").splitlines() if line.strip()
                    )
            if not expected_top:
                expected_top = {n.split("/")[0] for n in names if n.endswith("/__init__.py") and n.count("/") == 1}

        for name, mkind, data in members:
            scanner.counts["members"] += 1
            if kind == "sdist":
                if name == top_dir and mkind == "dir":
                    continue
                if not name.startswith(top_dir + "/"):
                    scanner._record(
                        "dist-stray-member",
                        name,
                        0,
                        "",
                        "outside the top-level directory",
                        "dist",
                        origin,
                        ("stray", archive.name, name),
                    )
                    rel = name
                else:
                    rel = name[len(top_dir) + 1 :]
            else:
                rel = name
            parts = rel.split("/")
            logical = rel
            if kind == "whl" and rel in index:
                logical = index[rel]

            scanner.scan_name(logical, rel, "dist", origin)
            reason = stray_reason(kind, parts, expected_top)
            if mkind in ("link", "other"):
                reason = f"{mkind} entry in an archive"
            if reason:
                scanner._record(
                    "dist-stray-member", logical, 0, "", reason, "dist", origin, ("stray", archive.name, rel)
                )
            if mkind == "dir":
                continue
            if mkind == "oversized":
                scanner._record(
                    "dist-oversized-member", logical, 0, "", "not scanned", "dist", origin, ("big", archive.name, rel)
                )
                continue
            if mkind != "file":
                continue

            generated = False
            if kind == "sdist":
                generated = rel in ("PKG-INFO", "setup.cfg") or any(p.endswith(".egg-info") for p in parts)
            else:
                generated = parts[0].endswith((".dist-info", ".data"))
            if git.available and not generated:
                known = rel in tracked_set if kind == "sdist" else rel in index
                if not known:
                    scanner._record(
                        "dist-untracked-member",
                        logical,
                        0,
                        "",
                        "not tracked by git",
                        "dist",
                        origin,
                        ("untracked", archive.name, rel),
                    )

            generic = logical != DENYLIST_REL and rel != DENYLIST_REL
            scanner.scan_bytes(logical, data, "dist", origin, use_generic=generic)

            if (kind == "sdist" and rel == "PKG-INFO") or (kind == "whl" and name.endswith(".dist-info/METADATA")):
                scanner.notes.append(f"dist {archive.name}: {describe_metadata(data)}")


def describe_metadata(data: bytes) -> str:
    message = Parser().parsestr(data.decode("utf-8", "replace"), headersonly=True)
    fields = []
    for key in ("Name", "Version", "Author", "Author-email", "Maintainer", "Maintainer-email", "Home-page"):
        values = message.get_all(key) or []
        fields.append(f"{key}={'; '.join(values) if values else '(none)'}")
    urls = message.get_all("Project-URL") or []
    fields.append(f"Project-URL={'; '.join(urls) if urls else '(none)'}")
    return ", ".join(fields)


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def read_text(path: Path, what: str) -> str:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as exc:
        raise UsageError(f"cannot read {what} {path}: {exc.__class__.__name__}") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="leak-check", description="Scan a repository for leaks and secrets.")
    parser.add_argument("--root", help="repository to scan (default: the repository holding this script)")
    parser.add_argument("--denylist", help=f"rule file (default: {DENYLIST_REL} next to this script)")
    parser.add_argument("--allow", help=f"allowlist file (default: <root>/{ALLOW_REL})")
    parser.add_argument("--extra", help="file of extra patterns, one per line (default: $LEAK_CHECK_EXTRA)")
    parser.add_argument("--require-extra", action="store_true", help="fail when the extra patterns are not available")
    parser.add_argument("--history", action="store_true", help="also scan every blob in every reachable commit")
    parser.add_argument("--dist", metavar="DIR", help="also scan the sdist and wheel files in DIR")
    parser.add_argument("--json", metavar="FILE", help="write a machine readable report to FILE")
    return parser


def run(args: argparse.Namespace, out) -> int:
    script_dir = Path(__file__).resolve().parent
    root = Path(args.root).resolve() if args.root else script_dir.parent
    if not root.is_dir():
        raise UsageError(f"root {root} is not a directory")

    denylist = Path(args.denylist) if args.denylist else script_dir / "leak-denylist.txt"
    rules = parse_denylist(read_text(denylist, "denylist"), denylist.name)

    extra_value = args.extra or os.environ.get("LEAK_CHECK_EXTRA") or ""
    extras: list[Rule] = []
    extra_path: Path | None = None
    notes: list[str] = []
    if extra_value:
        extra_path = Path(extra_value)
        if extra_path.is_file():
            extras = parse_extras(read_text(extra_path, "extra file"))
            extra_path = extra_path.resolve()
        elif args.require_extra:
            raise UsageError("the extra denylist file does not exist")
        else:
            extra_path = None
            notes.append("extra denylist file not found (generic checks only)")
    elif not args.require_extra:
        notes.append("extra denylist not provided (generic checks only)")
    if args.require_extra and not extras:
        raise UsageError("--require-extra was given but no extra patterns were loaded")

    allow_path = Path(args.allow) if args.allow else root / ALLOW_REL
    allow = parse_allow(read_text(allow_path, "allowlist"), allow_path.name) if allow_path.is_file() else []

    git = Git(root)
    if args.history and not git.available:
        raise UsageError("--history needs a git repository")

    scanner = Scanner(rules, extras, allow)
    scanner.notes.extend(notes)
    if extras:
        scanner.notes.append(f"{len(extras)} extra pattern(s) loaded (reported as extra:N, never printed)")
    if extra_path is not None and extra_path.is_relative_to(root):
        rel = extra_path.relative_to(root).as_posix()
        if git.available and rel in set(git.tracked()):
            raise UsageError("the extra denylist file is tracked by git; keep it untracked and ignored")
        scanner.notes.append("the extra denylist file lives inside the repository; it is excluded from the scan")

    scan_tree(scanner, root, git, extra_path)
    if git.available:
        scan_git_metadata(scanner, git)
    else:
        scanner.notes.append("not a git repository: git metadata, history and tracked-file checks skipped")
    if args.history:
        scan_history(scanner, git)
    if args.dist:
        dist_dir = Path(args.dist)
        if not dist_dir.is_dir():
            raise UsageError(f"dist directory {dist_dir} does not exist")
        scan_dist(scanner, dist_dir, git)

    report(scanner, args, root, out)
    return 1 if scanner.findings else 0


def report(scanner: Scanner, args: argparse.Namespace, root: Path, out) -> None:
    findings = sorted(scanner.findings, key=lambda f: (f.path, f.line, f.loc, f.rule, f.origin))
    for f in findings:
        where = f"{f.path}:{f.loc}:" if f.loc else f"{f.path}:"
        origin = f" ({f.origin})" if f.origin else ""
        print(f"{where} [{f.rule}] {f.snippet}{origin}", file=out)
    if findings:
        print("", file=out)

    scope = ", ".join(f"{n} {label}" for label, n in scanner.counts.items() if n)
    print(f"scanned: {scope or 'nothing'}", file=out)
    for note in scanner.notes:
        print(f"note: {note}", file=out)
    for item in scanner.suppressed:
        print(f"suppressed: {item['path']}:{item['line']} [{item['rule']}] {item['reason']}", file=out)
    for entry in scanner.allow:
        print(f"allowlist: {entry.glob} [{entry.rule}] used {entry.used}x: {entry.reason}", file=out)
        if not entry.used:
            print("note: that allowlist entry matched nothing and can be removed", file=out)
    by_rule = Counter(f.rule for f in findings)
    if findings:
        detail = ", ".join(f"{rule}: {n}" for rule, n in sorted(by_rule.items()))
        print(f"leak-check: FAILED with {len(findings)} finding(s) ({detail})", file=out)
    else:
        print("leak-check: clean", file=out)

    if args.json:
        payload = {
            "tool": "leak-check",
            "root": str(root),
            "clean": not findings,
            "scanned": dict(scanner.counts),
            "notes": scanner.notes,
            "findings": [
                {
                    "rule": f.rule,
                    "description": f.description,
                    "path": f.path,
                    "line": f.line or None,
                    "location": f.loc or None,
                    "snippet": f.snippet,
                    "surface": f.surface,
                    "origin": f.origin or None,
                }
                for f in findings
            ],
            "suppressed": scanner.suppressed,
            "allowlisted": scanner.allowed,
            "allowlist": [dataclasses.asdict(e) for e in scanner.allow],
        }
        target = Path(args.json)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return run(args, sys.stdout)
    except UsageError as exc:
        print(f"leak-check: error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - the gate must report, not crash with a trace of matched text
        if os.environ.get("LEAK_CHECK_DEBUG"):
            traceback.print_exc()
        print(f"leak-check: internal error: {exc.__class__.__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
