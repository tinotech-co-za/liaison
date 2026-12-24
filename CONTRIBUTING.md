# Contributing to Liaison

Thanks for helping. Bug reports, fixes, documentation and new ideas are all welcome. This file covers how to get a
working checkout and what a good pull request looks like.

By taking part you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md). To report a security problem, use the
private route in [SECURITY.md](SECURITY.md) instead of opening an issue.

## Development setup

You need Python and git. Supported Python: 3.10 or newer; we test the oldest and the newest stable on every change, and every stable version in between.
A Python version past its upstream end of life may be dropped from the minimum in a minor release, with a changelog note.

```bash
git clone https://github.com/tinotech-co-za/liaison.git
cd liaison
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

The `dev` extra installs pytest, ruff, build and twine.

Run the checks the same way CI does:

```bash
ruff check .
ruff format --check .
pytest
```

`ruff format .` rewrites files to the project style. Line length is 120.

The tests never touch your real `~/.liaison`: they point `LIAISON_HOME` at a temporary directory. If you run Liaison by
hand while developing, set `LIAISON_HOME` to a scratch folder too, so experiments do not end up in your own context:

```bash
export LIAISON_HOME="$(mktemp -d)"
liaison status
```

### Two more scripts

* `scripts/leak-check.sh` scans the tree for text that must not be committed (credentials, personal paths and similar). CI runs it on every pull request; run it yourself before you push.
* `scripts/fresh-install-test.sh` builds the package and installs it on clean containers, which catches problems that
  an editable install hides (missing files, wrong entry points). See [Fresh install test](#fresh-install-test).

```bash
bash scripts/leak-check.sh
bash scripts/fresh-install-test.sh
```

`scripts/fresh-install-smoke.py` is the MCP handshake part of the install check. CI runs it against the built wheel on
Linux and Windows. The on-demand **macOS verification** workflow runs the same smoke test on macOS.

### Run CI locally

`scripts/ci-local.sh` runs the CI jobs on your machine, one line of output per job. It needs Docker, git, bash and
Python 3.10 or newer; the tests for each Python version run in `python:3.X-slim` containers.

```bash
bash scripts/ci-local.sh            # everything
bash scripts/ci-local.sh --fast     # everything except the fresh install test
bash scripts/ci-local.sh --jobs lint,test --python 3.12
bash scripts/ci-local.sh --prerelease  # also try the next Python pre-release
```

* `--jobs LIST` picks stages from `lint,test,build,leak,smoke,fresh`.
* `--python VERSION` limits the tests to that version; repeat it for more than one. Without it, every stable version
  from 3.10 to the newest is tested.
* `--prerelease` also runs the tests on the next Python pre-release. A failure there is printed as `WARN` and does not
  change the exit status. CI does the same in a non-blocking job.
* `--fast` skips the fresh install test, which takes a few minutes.
* `--repeat N` runs the selected stages N times and reports how many passed.
* `--load` keeps the CPU busy during the run, to flush out timing flakes.

Full logs go to a run directory under `$TMPDIR` or `/tmp`, and its path is printed first. The Windows and macOS jobs
only run on GitHub.

### Fresh install test

`scripts/fresh-install-test.sh` proves the package works on a machine that holds nothing of yours. It needs Docker, git
and bash on the host, and no Python. It builds the sdist and wheel from the files git tracks, starts one container per
base image, installs the wheel there as an ordinary user and runs the scenarios in `scripts/fresh_install_driver.py`.

```bash
bash scripts/fresh-install-test.sh                      # build from this checkout, four images, about ten minutes
bash scripts/fresh-install-test.sh --images python:3.12-slim
bash scripts/fresh-install-test.sh --dist dist/         # test packages you already built
bash scripts/fresh-install-test.sh --pypi 0.3.0         # test what is on PyPI (after a release)
```

The default images are `python:3.10-slim`, `python:3.12-slim`, `python:3.13-slim` and `ubuntu:24.04` (Python from
`apt`). The containers have no mounted home directory, no `LIAISON_*` variables and no prior configuration; their only
mounts are read-only (the built packages, the driver and the fixtures in `tests/fixtures/fresh-install/`). Each one
runs these scenarios:

* (a) install with `pip` in a venv, with `pipx` and with `uv tool`;
* (b) `liaison --help`, `doctor`, `plugins` and `status`;
* (c) `liaison setup` as a dry run and with `--apply` against fake client directories, twice, then `--remove`;
* (d) `liaison-mcp` over stdio, driven by the real `mcp` client: all six tools, with assertions on what they return;
* (e) a fake Claude Code transcript captured, then read back by a second client, and sessions killed with `SIGKILL` and
  `SIGTERM` to check that autosave leaves something to recover;
* (f) the whole pytest suite, run from the unpacked sdist with an empty `HOME`;
* (g) negative cases: bad arguments, read-only storage, a damaged log, concurrent writers, very long and unusual text,
  and capture with no client installed.

It writes `report.md`, `report.json` and one raw log per image to `evidence/fresh-install/` (or `--report-dir`), and
exits non-zero if anything failed. Containers, images built by the script and the scratch directory carry the label
`liaison-fresh-install` and are removed on exit; `--keep` leaves them for debugging. The base images are left in the
Docker cache. Host names, addresses and paths are scrubbed from the logs before they are written.

These containers run Linux. The Windows CI jobs and the on-demand macOS workflow provide coverage on those platforms.
CI runs this script in the `fresh-install` job and uploads the report as a build artifact.

### Leak check

`scripts/leak-check.sh` is the gate that keeps credentials, private addresses and personal details out of the
repository and the published packages. It needs Python 3.10 or newer and git, and takes a few seconds.

```bash
bash scripts/leak-check.sh                                  # working tree and git metadata
bash scripts/leak-check.sh --history                        # also every file in every commit
python -m build && bash scripts/leak-check.sh --dist dist/  # also the built sdist and wheel
```

It looks at:

* every tracked file and every untracked file that git does not ignore, plus file names (binary files are scanned for
  readable text, and only a short list of image and font types is allowed);
* git metadata: commit author and committer, commit messages, branch and tag names, remote URLs and the repository's
  `user.*` settings. Normal Git attribution addresses and the local `user.email` value are accepted;
* with `--dist`, every member of each sdist and wheel, including the metadata, and any member that does not belong
  (environment files, caches, build output, tests in a wheel, files git does not track);
* with `--history`, every file in every reachable commit, so a leak that a later commit removed is still found.

The rules are in `scripts/leak-denylist.txt`: private address ranges, internal host names, personal home directory
paths, email addresses other than documented placeholders, the lowercase spelling of the organisation name, and the
shapes of common credentials. The denylist is the only file exempt from its own rules.

Output is one line per finding, `path:line: [rule-id] snippet`. Secret-looking values are cut to their first four
characters. The exit status is 0 when clean, 1 when there are findings and 2 for a usage error. `--json FILE` writes the
same report in machine readable form.

**Exceptions.** A line can carry a trailing comment, `leak-check: allow <rule-id> <reason>`; the reason is required and
every use is listed in the report. Lines that cannot carry a comment go in `scripts/leak-allow.txt` (path, rule id,
reason), which is printed in full on every run. Keep both to a minimum and say why.

**Extra patterns for maintainers.** Terms that must not appear, but that should not be written in a public file, live in
a local file that is never committed. Put one pattern per line in it (`#` starts a comment; a plain line is a
case-insensitive literal, a line starting with `re:` is a regular expression, also case-insensitive), keep it outside
the repository or in an ignored path, and point the checker at it:

```bash
bash scripts/leak-check.sh --extra ~/leak-extra.txt --history --dist dist/
LEAK_CHECK_EXTRA=~/leak-extra.txt bash scripts/leak-check.sh
bash scripts/leak-check.sh --require-extra   # fail if the file is missing
```

A hit on an extra pattern is reported as `extra:N` (its position in your file) and the matching text is never printed,
so the CI log cannot reveal it. CI runs the generic rules only. Without extras the run says so and still succeeds.
Commit identities must pass the same email rule: use a no-reply address such as the one GitHub offers.

## Making a change

1. Open an issue first for anything larger than a small fix, so we can agree on the approach before you write it.
2. Branch from `main`.
3. Keep the change focused. One pull request should do one thing. Unrelated cleanups belong in their own pull request.
4. Add or update tests. A bug fix should come with a test that fails without the fix.
5. Update the docs the change touches (`README.md`, `SETUP.md`, `docs/`), and add a line under "Unreleased" in
   `CHANGELOG.md` for anything a user would notice.
6. Run the checks above, then open the pull request and fill in the template.

A maintainer will review it. Pull requests and pushes to `main` run required checks on Linux and Windows.
For macOS-specific changes, run the tests on a Mac or dispatch **macOS verification** from the Actions tab.
That workflow tests Python 3.10 through 3.13 and smoke-tests the wheel on Python 3.12.

Use your usual Git email address for commits. GitHub's noreply address is optional if you prefer to keep that
address private.

### Commit messages

A short imperative subject, 72 characters or fewer: "Fix duplicate transcript lines", not "Fixed" or "Fixes". Add a body
when the why is not obvious from the diff. Conventional Commits (`fix:`, `feat:`, `docs:`) are welcome but optional.
A Developer Certificate of Origin sign-off is not required.

## Design rules worth knowing

* **The log is append-only.** Nothing is deleted or rewritten. A correction is a new entry that supersedes the old one.
* **Capture never writes to a client's data.** The Cursor and OpenCode readers open their databases read-only and the
  tests check the files are unchanged.
* **Captured conversation turns are the text of what was said**, never hidden reasoning or tool calls.
* **Dependencies stay small.** The package depends on the MCP SDK and pydantic. Search is BM25 on purpose; please do not
  add an embedding model or a network service.
* **The MCP server writes protocol messages to standard output.** Never print to standard output from code that runs
  inside `liaison-mcp`.
* **Six tools is a ceiling.** Every extra tool is one more choice a client model has to get right. Open an issue before
  proposing a seventh.

## Plugins

Features that not everyone needs belong in a plugin: a separate Python package that registers commands, MCP tools and
event handlers through the `liaison.plugins` entry point group. Plugins live in their own repositories and are released on
their own schedule. The names a plugin may rely on are listed in [docs/plugins.md](docs/plugins.md); anything else in the
`liaison` package is internal and may change in any release. If a plugin needs a hook that does not exist, open an issue
describing the use case.

## Releases

Maintainers release by tagging. The steps are in [docs/publishing.md](docs/publishing.md).
