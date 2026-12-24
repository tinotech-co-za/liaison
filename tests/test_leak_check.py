"""Self-test for scripts/leak_check.py.

Runs the checker on tiny temporary trees: a clean tree passes and every category
of planted leak fails. It needs nothing beyond the standard library (and git for
the repository and history cases), so it also runs as ``python tests/test_leak_check.py``.

Every leak below is assembled from pieces at run time. This file is itself scanned
by the leak check, so it must not contain a complete leak as literal text.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "leak_check.py"
DENYLIST = ROOT / "scripts" / "leak-denylist.txt"
HAVE_GIT = shutil.which("git") is not None


def _load():
    if not SCRIPT.is_file():
        raise unittest.SkipTest("scripts/leak_check.py is not part of this checkout")
    spec = importlib.util.spec_from_file_location("leak_check_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


leak_check = _load()

# Leaks, built from pieces so that this file stays clean.
PRIVATE_IP = "192." + "168.1.20"
HOSTNAME = "printer" + ".lo" + "cal"
PERSONAL_PATH = "/ho" + "me/alice/project"
EMAIL = "alice" + "@" + "corp" + ".test"
BAD_CASE = "Tino" + "tech"
PEM = "-----BEGIN " + "RSA PRIVATE KEY-----"
AWS = "AK" + "IA" + "ABCDEFGHIJKLMNOP"
GITHUB = "gh" + "p_" + "A1b2C3d4E5" * 4
PYPI = "pypi-" + "AgE" + "ncGlwaS5vcmc" + "A" * 60
SK_KEY = "sk-" + "ab12" * 10
SLACK = "xo" + "xb-" + "1234567890-abcdefghij"
JWT = "eyJ" + "hbGciOiJIUzI1NiJ9" + "." + "eyJ" + "zdWIiOiIxMjM0NTY" + "." + "abcdefghij12345"
URL_CREDENTIALS = "https://bob:" + "hunter2hunter2" + "@git.example.org/x.git"
GENERIC_SECRET = 'password = "' + "hunter2" * 3 + '"'
HEX_BLOB = 'checksum = "' + "9f8e7d6c5b4a" * 3 + '"'
BASE64_BLOB = 'blob = "' + "Qw3rTy9uIoP5aSdFg7HjKl1zXcVb4NmA" + '"'

TEXT_LEAKS = {
    "private-ipv4": f"host = {PRIVATE_IP}",
    "internal-hostname": f"connect to {HOSTNAME} first",
    "personal-path": f"cd {PERSONAL_PATH}",
    "email-address": f"contact {EMAIL}",
    "tinotech-capitalisation": f"by {BAD_CASE} Ltd",
    "pem-private-key": PEM,
    "aws-access-key": f"key {AWS}",
    "github-token": f"token {GITHUB}",
    "pypi-token": f"upload {PYPI}",
    "api-key-sk": f"key {SK_KEY}",
    "slack-token": f"hook {SLACK}",
    "jwt": f"bearer {JWT}",
    "url-credentials": f"remote {URL_CREDENTIALS}",
    "generic-secret-assignment": GENERIC_SECRET,
    "high-entropy-hex": HEX_BLOB,
    "high-entropy-base64": BASE64_BLOB,
}

CLEAN_TEXT = "\n".join(
    [
        "# Project",
        "Contact noreply" + "@" + "tinotech.co.za or someone" + "@" + "example.com.",
        "The organisation is tinotech. Clone git" + "@" + "github.com:tinotech-co-za/liaison.git.",
        "Use /ho" + "me/<user>/work or /Us" + "ers/you/work or C:\\Us" + "ers\\username\\work.",
        "A short canary like sk-test or xyz" + "@" + "users.noreply.github.com is fine.",
        "Version 1.2.3.4 and 10.0 are not addresses. Use threading" + ".lo" + "cal for thread state.",
        "RECORD: pkg/mod.py,sha256=" + "CzGvQw3rTy9uIoP5aSdFg7HjKl1zXcVb4NmAbCdEfGh" + ",107",
        'api_key = os.environ["API_KEY"]  and  password = "<your password here>"',
    ]
)


def _force_remove(function, path, _info):
    os.chmod(path, stat.S_IWRITE)
    function(path)


class Base(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="leakcheck-"))
        self.addCleanup(shutil.rmtree, self.root, onerror=_force_remove)
        env = mock.patch.dict(
            os.environ,
            {
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_NAME": "tinotech",
                "GIT_AUTHOR_EMAIL": "noreply" + "@" + "tinotech.co.za",
                "GIT_COMMITTER_NAME": "tinotech",
                "GIT_COMMITTER_EMAIL": "noreply" + "@" + "tinotech.co.za",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("LEAK_CHECK_EXTRA", None)

    # -- helpers -------------------------------------------------------

    def write(self, rel: str, content: str | bytes) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8", newline="\n")
        return path

    def check(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = leak_check.main(["--root", str(self.root), "--denylist", str(DENYLIST), *args])
            except SystemExit as exc:  # argparse
                code = int(exc.code)
        return code, out.getvalue(), err.getvalue()

    def git(self, *args: str) -> str:
        proc = subprocess.run(
            ["git", "-C", str(self.root), *args], capture_output=True, text=True, check=True, timeout=120
        )
        return proc.stdout

    def init_repo(self) -> None:
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "tinotech")
        self.git("config", "user.email", "noreply" + "@" + "tinotech.co.za")

    def commit(self, message: str = "Add files") -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)


class TreeTests(Base):
    def test_a_clean_tree_passes(self):
        self.write("README.md", CLEAN_TEXT)
        self.write("src/mod.py", "VALUE = 1\n")
        code, out, _ = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("leak-check: clean", out)
        self.assertIn("extra denylist not provided (generic checks only)", out)

    def test_each_planted_leak_fails_with_its_rule(self):
        for rule, text in TEXT_LEAKS.items():
            with self.subTest(rule=rule):
                tree = Path(tempfile.mkdtemp(prefix="leakcheck-case-"))
                self.addCleanup(shutil.rmtree, tree, onerror=_force_remove)
                (tree / "notes.txt").write_text("fine\n" + text + "\nfine\n", encoding="utf-8")
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = leak_check.main(["--root", str(tree), "--denylist", str(DENYLIST)])
                self.assertEqual(code, 1, out.getvalue())
                self.assertIn(f"notes.txt:2: [{rule}]", out.getvalue())

    def test_a_secret_is_never_printed_in_full(self):
        self.write("a.txt", f"key {AWS}\ntoken {GITHUB}\n{GENERIC_SECRET}\n{HEX_BLOB}\n")
        report = self.root.parent / (self.root.name + ".json")
        self.addCleanup(lambda: report.unlink(missing_ok=True))
        code, out, _ = self.check("--json", str(report))
        self.assertEqual(code, 1)
        raw = out + report.read_text(encoding="utf-8")
        for secret in (AWS, GITHUB, "hunter2" * 3, "9f8e7d6c5b4a" * 3):
            self.assertNotIn(secret, raw)
        self.assertIn(AWS[:4] + "...", out)

    def test_short_canaries_and_placeholders_pass(self):
        self.write("a.txt", 'key sk-short\npassword = "<your password here>"\ntoken = "${TOKEN}"\n')
        code, out, _ = self.check()
        self.assertEqual(code, 0, out)

    def test_forbidden_file_names_fail(self):
        self.write(".env", "A=1\n")
        self.write("pkg/__pycache__/x.cpython-312.pyc", "x")
        self.write(".env.example", "A=\n")
        code, out, _ = self.check()
        self.assertEqual(code, 1)
        self.assertIn(".env: [forbidden-file]", out)
        self.assertIn("__pycache__/x.cpython-312.pyc: [forbidden-file]", out)
        self.assertNotIn(".env.example:", out)

    def test_binary_files(self):
        self.write("logo.png", b"\x89PNG\r\n\x1a\n\x00\x00IHDR")
        code, out, _ = self.check()
        self.assertEqual(code, 0, out)
        self.write("blob.bin", b"\x00\x01\x02data")
        code, out, _ = self.check()
        self.assertEqual(code, 1)
        self.assertIn("blob.bin: [unexpected-binary]", out)

    def test_text_inside_an_allowed_binary_is_scanned(self):
        self.write("logo.png", b"\x89PNG\r\n\x1a\n\x00\x00" + AWS.encode("ascii") + b"\x00")
        code, out, _ = self.check()
        self.assertEqual(code, 1)
        self.assertIn("logo.png:@", out)
        self.assertIn("[aws-access-key]", out)

    def test_the_denylist_file_is_the_only_exempt_path(self):
        self.write("scripts/leak-denylist.txt", f"pattern = {PRIVATE_IP}\n")
        self.write("scripts/other.txt", f"pattern = {PRIVATE_IP}\n")
        code, out, _ = self.check()
        self.assertEqual(code, 1)
        self.assertIn("scripts/other.txt:1: [private-ipv4]", out)
        self.assertNotIn("scripts/leak-denylist.txt:1:", out)
        self.assertIn("generic rules skipped for scripts/leak-denylist.txt", out)


class SuppressionTests(Base):
    def test_an_inline_suppression_with_a_reason_is_reported_and_passes(self):
        self.write("a.py", f'HOST = "{PRIVATE_IP}"  # leak-check: allow private-ipv4 documentation example\n')
        code, out, _ = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("suppressed: a.py:1 [private-ipv4] documentation example", out)

    def test_a_suppression_without_a_reason_fails(self):
        self.write("a.py", f'HOST = "{PRIVATE_IP}"  # leak-check: allow private-ipv4\n')
        code, out, _ = self.check()
        self.assertEqual(code, 1)
        self.assertIn("[bad-suppression]", out)
        self.assertIn("[private-ipv4]", out)

    def test_a_suppression_names_one_rule_only(self):
        self.write("a.py", f"{PRIVATE_IP} {EMAIL}  # leak-check: allow private-ipv4 example\n")
        code, out, _ = self.check()
        self.assertEqual(code, 1)
        self.assertIn("[email-address]", out)
        self.assertNotIn("a.py:1: [private-ipv4]", out)

    def test_the_allowlist_file_is_applied_and_listed(self):
        self.write("docs/a.md", f"host {PRIVATE_IP}\n")
        self.write(
            "scripts/leak-allow.txt", "# why\ndocs/*.md  private-ipv4  documentation range\nx.txt  jwt  unused\n"
        )
        code, out, _ = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("allowlist: docs/*.md [private-ipv4] used 1x: documentation range", out)
        self.assertIn("matched nothing", out)

    def test_a_malformed_allowlist_is_a_usage_error(self):
        self.write("scripts/leak-allow.txt", "docs/*.md private-ipv4\n")
        code, _, err = self.check()
        self.assertEqual(code, 2)
        self.assertIn("expected 'path-glob rule-id reason'", err)


class ExtraTests(Base):
    TERM = "quokka" + "-protocol"

    def extra_file(self, *lines: str) -> Path:
        path = self.root.parent / (self.root.name + ".extra")
        path.write_text("# comment\n\n" + "\n".join(lines) + "\n", encoding="utf-8")
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        return path

    def test_extra_patterns_match_but_are_never_printed(self):
        self.write("a.txt", f"some text\nthe {self.TERM.upper()} here and wombat9\n")
        extra = self.extra_file(self.TERM, r"re:\bwombat\d\b")
        report = self.root.parent / (self.root.name + ".json")
        self.addCleanup(lambda: report.unlink(missing_ok=True))
        code, out, _ = self.check("--extra", str(extra), "--json", str(report))
        self.assertEqual(code, 1)
        self.assertIn("a.txt:2: [extra:1] (hidden)", out)
        self.assertIn("a.txt:2: [extra:2] (hidden)", out)
        raw = out + report.read_text(encoding="utf-8")
        self.assertNotIn("quokka", raw.lower())
        self.assertNotIn("wombat", raw.lower())
        self.assertIn("2 extra pattern(s) loaded", out)

    def test_extras_apply_to_names_and_to_generic_snippets_without_leaking(self):
        self.write(f"{self.TERM}.txt", f"{PRIVATE_IP} {self.TERM}\n")
        extra = self.extra_file(self.TERM)
        code, out, _ = self.check("--extra", str(extra))
        self.assertEqual(code, 1)
        self.assertIn("[extra:1]", out)
        self.assertIn("[private-ipv4] " + PRIVATE_IP + " [extra]", out)

    def test_environment_variable_provides_the_extras(self):
        self.write("a.txt", self.TERM + "\n")
        extra = self.extra_file(self.TERM)
        with mock.patch.dict(os.environ, {"LEAK_CHECK_EXTRA": str(extra)}):
            code, out, _ = self.check()
        self.assertEqual(code, 1)
        self.assertIn("[extra:1]", out)

    def test_extras_can_be_suppressed_by_number(self):
        self.write("a.txt", f"{self.TERM}  # leak-check: allow extra:1 reviewed\n")
        code, out, _ = self.check("--extra", str(self.extra_file(self.TERM)))
        self.assertEqual(code, 0, out)

    def test_the_extra_file_inside_the_tree_is_excluded_from_the_scan(self):
        extra = self.write("local-extra.txt", self.TERM + "\n")
        code, out, _ = self.check("--extra", str(extra))
        self.assertEqual(code, 0, out)
        self.assertIn("excluded from the scan", out)

    def test_missing_extras_note_and_require_extra(self):
        self.write("a.txt", "fine\n")
        code, out, _ = self.check("--extra", str(self.root / "absent.txt"))
        self.assertEqual(code, 0, out)
        self.assertIn("generic checks only", out)
        code, _, err = self.check("--require-extra")
        self.assertEqual(code, 2, err)
        code, _, err = self.check("--require-extra", "--extra", str(self.root / "absent.txt"))
        self.assertEqual(code, 2, err)

    def test_an_invalid_extra_regex_names_only_its_number(self):
        extra = self.extra_file("fine", "re:(" + "unclosed-secret-term")
        code, _, err = self.check("--extra", str(extra))
        self.assertEqual(code, 2)
        self.assertIn("extra pattern 2", err)
        self.assertNotIn("unclosed", err)


@unittest.skipUnless(HAVE_GIT, "git is not available")
class GitTests(Base):
    def setUp(self):
        super().setUp()
        self.init_repo()
        self.write("README.md", "clean\n")
        self.commit()

    def test_a_clean_repository_passes(self):
        code, out, _ = self.check("--history")
        self.assertEqual(code, 0, out)
        self.assertIn("1 commits", out)

    def test_an_untracked_file_is_scanned_and_an_ignored_one_is_not(self):
        self.write(".gitignore", "ignored.txt\n")
        self.write("ignored.txt", f"{PRIVATE_IP}\n")
        self.write("new.txt", f"{PRIVATE_IP}\n")
        code, out, _ = self.check()
        self.assertEqual(code, 1)
        self.assertIn("new.txt:1: [private-ipv4]", out)
        self.assertNotIn("ignored.txt", out)

    def test_usual_git_attribution_passes(self):
        self.write("a.txt", "x\n")
        self.git("add", "-A")
        self.git("config", "user.email", EMAIL)
        self.git("commit", "-q", "-m", "More", "-m", f"Co-authored-by: Alice <{EMAIL}>", "--signoff")
        code, out, _ = self.check("--history")
        self.assertEqual(code, 0, out)

    def test_personal_email_in_a_commit_message_is_still_redacted_and_flagged(self):
        self.write("a.txt", "x\n")
        self.commit(f"Contact Alice at {EMAIL}")
        code, out, _ = self.check()
        self.assertEqual(code, 1)
        self.assertIn("git:commit:", out)
        self.assertIn("[email-address]", out)
        self.assertNotIn(EMAIL, out)

    def test_a_commit_message_branch_tag_and_remote_are_checked(self):
        self.write("a.txt", "x\n")
        self.commit(f"Fix thing on {PRIVATE_IP}")
        self.git("branch", f"feature-{PRIVATE_IP}")
        self.git("tag", "-a", "v1", "-m", f"release by {EMAIL}")
        self.git("remote", "add", "origin", URL_CREDENTIALS)
        self.git("config", "user.email", EMAIL)
        code, out, _ = self.check()
        self.assertEqual(code, 1)
        for expected in (
            "git:commit:",
            "git:ref:refs/heads/feature-",
            "git:tag:refs/tags/v1",
            "git:remote:remote.origin.url",
        ):
            self.assertIn(expected, out)

    def test_history_finds_a_secret_that_was_later_removed(self):
        self.write("config.txt", f"key {AWS}\n")
        self.commit("Add config")
        (self.root / "config.txt").unlink()
        self.write("README.md", "clean\n")
        self.commit("Remove config")
        code, out, _ = self.check()
        self.assertEqual(code, 0, out)
        code, out, _ = self.check("--history")
        self.assertEqual(code, 1)
        self.assertIn("config.txt:1: [aws-access-key]", out)
        self.assertIn("history blob", out)

    def test_history_finds_a_deleted_env_file(self):
        self.write(".env", "A=1\n")
        self.git("add", "-f", ".env")
        self.git("commit", "-q", "-m", "oops")
        self.git("rm", "-q", ".env")
        self.git("commit", "-q", "-m", "undo")
        code, out, _ = self.check("--history")
        self.assertEqual(code, 1)
        self.assertIn(".env: [forbidden-file]", out)

    def test_history_without_a_repository_is_a_usage_error(self):
        plain = Path(tempfile.mkdtemp(prefix="leakcheck-plain-"))
        self.addCleanup(shutil.rmtree, plain, onerror=_force_remove)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = leak_check.main(["--root", str(plain), "--denylist", str(DENYLIST), "--history"])
        self.assertEqual(code, 2)


def _wheel(path: Path, members: dict[str, str]) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in members.items():
            zf.writestr(name, content)


def _sdist(path: Path, top: str, members: dict[str, str]) -> None:
    with tarfile.open(path, "w:gz") as tf:
        for name, content in {"": None, **members}.items():
            info = tarfile.TarInfo(f"{top}/{name}".rstrip("/"))
            if content is None:
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                tf.addfile(info)
                continue
            data = content.encode("utf-8")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))


METADATA = (
    "Metadata-Version: 2.4\nName: pkg\nVersion: 1.0\nProject-URL: Source, https://github.com/tinotech-co-za/x\n\nBody\n"
)
GOOD_WHEEL = {
    "pkg/__init__.py": "VALUE = 1\n",
    "pkg-1.0.dist-info/METADATA": METADATA,
    "pkg-1.0.dist-info/top_level.txt": "pkg\n",
    "pkg-1.0.dist-info/RECORD": "pkg/__init__.py,sha256=" + "CzGvQw3rTy9uIoP5aSdFg7HjKl1zXcVb4NmAbCdEfGh" + ",10\n",
}
GOOD_SDIST = {
    "PKG-INFO": METADATA,
    "pyproject.toml": "[project]\nname = 'pkg'\n",
    "src/pkg/__init__.py": "VALUE = 1\n",
    "src/pkg.egg-info/PKG-INFO": METADATA,
}


@unittest.skipUnless(HAVE_GIT, "git is not available")
class DistTests(Base):
    def setUp(self):
        super().setUp()
        self.init_repo()
        self.write("pyproject.toml", "[project]\nname = 'pkg'\n")
        self.write("src/pkg/__init__.py", "VALUE = 1\n")
        self.commit()
        self.dist = self.root.parent / (self.root.name + "-dist")
        self.dist.mkdir()
        self.addCleanup(shutil.rmtree, self.dist, onerror=_force_remove)

    def run_dist(self) -> tuple[int, str]:
        code, out, err = self.check("--dist", str(self.dist))
        return code, out + err

    def test_clean_distributions_pass_and_metadata_is_listed(self):
        _wheel(self.dist / "pkg-1.0-py3-none-any.whl", GOOD_WHEEL)
        _sdist(self.dist / "pkg-1.0.tar.gz", "pkg-1.0", GOOD_SDIST)
        code, out = self.run_dist()
        self.assertEqual(code, 0, out)
        self.assertIn("2 archives", out)
        self.assertIn("Author-email=(none)", out)

    def test_stray_members_in_a_wheel_fail(self):
        members = dict(GOOD_WHEEL)
        members.update(
            {
                "tests/test_x.py": "x = 1\n",
                "pkg/__pycache__/x.cpython-312.pyc": "x",
                "pkg.egg-info/PKG-INFO": METADATA,
                "pkg/.env": "A=1\n",
                "pkg/untracked.py": "y = 2\n",
            }
        )
        _wheel(self.dist / "pkg-1.0-py3-none-any.whl", members)
        code, out = self.run_dist()
        self.assertEqual(code, 1)
        self.assertIn("tests/test_x.py: [dist-stray-member] top-level 'tests'", out)
        self.assertIn("[dist-stray-member] egg-info directory inside a wheel", out)
        self.assertIn("pkg/__pycache__/x.cpython-312.pyc: [forbidden-file]", out)
        self.assertIn("pkg/.env: [forbidden-file]", out)
        self.assertIn("pkg/untracked.py: [dist-untracked-member]", out)

    def test_stray_members_in_an_sdist_fail(self):
        members = dict(GOOD_SDIST)
        members.update({".env": "A=1\n", ".git/config": "x", "build/lib/x.py": "x", "src/pkg/new.py": "z = 1\n"})
        _sdist(self.dist / "pkg-1.0.tar.gz", "pkg-1.0", members)
        code, out = self.run_dist()
        self.assertEqual(code, 1)
        self.assertIn(".env: [forbidden-file]", out)
        self.assertIn(".git/config: [forbidden-file]", out)
        self.assertIn("build/lib/x.py: [dist-stray-member] build output directory", out)
        self.assertIn("src/pkg/new.py: [dist-untracked-member]", out)

    def test_every_member_is_scanned_including_metadata(self):
        leaky = METADATA.replace("Body", f"Author-email: {EMAIL}\n\nBody").replace(
            "Name: pkg", f"Name: pkg\nHome-page: http://{HOSTNAME}"
        )
        members = dict(GOOD_WHEEL)
        members["pkg-1.0.dist-info/METADATA"] = leaky
        members["pkg-1.0.dist-info/entry_points.txt"] = f"[console_scripts]\nrun = {PERSONAL_PATH}:main\n"
        members["pkg/__init__.py"] = f"KEY = '{AWS}'\n"
        _wheel(self.dist / "pkg-1.0-py3-none-any.whl", members)
        code, out = self.run_dist()
        self.assertEqual(code, 1)
        for rule in ("email-address", "internal-hostname", "personal-path", "aws-access-key"):
            self.assertIn(f"[{rule}]", out)
        self.assertNotIn(AWS, out)

    def test_an_empty_dist_directory_is_a_usage_error(self):
        code, out = self.run_dist()
        self.assertEqual(code, 2)
        self.assertIn("no .tar.gz or .whl files", out)


class ReportTests(Base):
    def test_json_report_shape_and_exit_codes(self):
        self.write("a.txt", f"{PRIVATE_IP}\n")
        report = self.root.parent / (self.root.name + ".json")
        self.addCleanup(lambda: report.unlink(missing_ok=True))
        code, _, _ = self.check("--json", str(report))
        self.assertEqual(code, 1)
        data = json.loads(report.read_text(encoding="utf-8"))
        self.assertFalse(data["clean"])
        finding = data["findings"][0]
        self.assertEqual((finding["rule"], finding["path"], finding["line"]), ("private-ipv4", "a.txt", 1))
        for key in ("snippet", "surface", "description"):
            self.assertIn(key, finding)

    def test_a_missing_root_is_a_usage_error(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = leak_check.main(["--root", str(self.root / "absent"), "--denylist", str(DENYLIST)])
        self.assertEqual(code, 2)

    def test_the_denylist_parses_and_has_unique_ids(self):
        rules = leak_check.parse_denylist(DENYLIST.read_text(encoding="utf-8"), "denylist")
        ids = [r.id for r in rules]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertGreaterEqual(len(ids), 15)

    def test_entropy(self):
        self.assertEqual(leak_check.entropy(""), 0.0)
        self.assertEqual(leak_check.entropy("aaaa"), 0.0)
        self.assertAlmostEqual(leak_check.entropy("abcd"), 2.0)


if __name__ == "__main__":
    unittest.main()
