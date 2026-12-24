#!/usr/bin/env bash
# Run the jobs of .github/workflows/ci.yml on this machine, one stage per job.
#
#   scripts/ci-local.sh [--jobs LIST] [--python VERSION]... [--prerelease] [--fast] [--repeat N] [--load]
#
#   --jobs LIST        comma separated stages: lint,test,build,leak,smoke,fresh (default: all)
#   --python VERSION   test only this Python version; repeat for more (default: every stable version)
#   --prerelease       also test the next Python pre-release; a failure is a WARN and never fails the run
#   --fast             skip the Fresh install stage, which takes a few minutes
#   --repeat N         run the selected stages N times and report how many passed
#   --load             keep one CPU burner per two cores running, to flush out timing flakes
#
# The host needs Docker, git, bash, tar and Python 3.10 or newer. Tests run in python:3.X-slim
# containers (or with uv, if it is installed). Stage logs, built packages and the fresh install
# report go to a new run directory under ${TMPDIR:-/tmp}; nothing is written to the checkout.
# All stages except the leak check and fresh install work on a copy of the tracked files and the
# untracked files that git does not ignore.
#
# Not mirrored: the Windows jobs (tests and smoke) and the on-demand macOS workflow run only on
# GitHub. The leak check also sees local branches and git settings that a CI checkout lacks, and it
# reports a new file that ships in the sdist until that file is added to git.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
label="liaison-ci-local"
all_jobs="lint,test,build,leak,smoke,fresh"
# Keep in step with the test jobs in .github/workflows/ci.yml.
stable_versions=(3.10 3.11 3.12 3.13 3.14 3.15)
next_version="3.16"

usage() {
  sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d;s/^# \{0,1\}//'
}

die() {
  echo "ci-local: $*" >&2
  exit 2
}

jobs_list="$all_jobs"
versions=()
fast=0
prerelease=0
repeat=1
load=0
while [ $# -gt 0 ]; do
  case "$1" in
    --jobs) jobs_list="${2:?--jobs needs a list}"; shift 2 ;;
    --python) versions+=("${2:?--python needs a version}"); shift 2 ;;
    --prerelease) prerelease=1; shift ;;
    --fast) fast=1; shift ;;
    --repeat) repeat="${2:?--repeat needs a number}"; shift 2 ;;
    --load) load=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown argument: $1 (see --help)" ;;
  esac
done
[ "${#versions[@]}" -gt 0 ] || versions=("${stable_versions[@]}")
[[ "$repeat" =~ ^[1-9][0-9]*$ ]] || die "--repeat needs a positive number"
for version in "${versions[@]}"; do
  [[ "$version" =~ ^3\.[0-9]+$ ]] || die "not a Python version: $version"
done
IFS=',' read -r -a requested <<<"$jobs_list"
for job in "${requested[@]}"; do
  case ",$all_jobs," in *",$job,"*) ;; *) die "unknown job: $job (choose from $all_jobs)" ;; esac
done
selected() { case ",$jobs_list," in *",$1,"*) return 0 ;; *) return 1 ;; esac; }

# A CI runner has none of these, and they would change what the tests and the smoke test see.
for name in $(compgen -e | grep '^LIAISON_' || true); do unset "$name"; done
export PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1

run_dir="$(mktemp -d "${TMPDIR:-/tmp}/liaison-ci-local.XXXXXX")"
burners=()
stage_pid=""

# A process and everything it started, one id per line.
process_tree() {
  local child
  echo "$1"
  for child in $(pgrep -P "$1" 2>/dev/null || true); do process_tree "$child"; done
}

cleanup() {
  local status=$?
  # An interrupted stage must not carry on without us. Signalling the whole tree also lets the
  # fresh install script run its own cleanup.
  if [ -n "$stage_pid" ]; then
    # shellcheck disable=SC2046 # one argument per process id is intended
    kill $(process_tree "$stage_pid") 2>/dev/null || true
    wait "$stage_pid" 2>/dev/null || true
  fi
  if [ "${#burners[@]}" -gt 0 ]; then kill "${burners[@]}" 2>/dev/null || true; fi
  if command -v docker >/dev/null 2>&1; then
    docker ps -aq --filter "label=$label=$$" 2>/dev/null | xargs -r docker rm -f >/dev/null 2>&1 || true
  fi
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# --- helpers ----------------------------------------------------------------------------------

copy_source() {
  mkdir -p "$1"
  (
    cd "$repo"
    git ls-files -z --cached --others --exclude-standard | while IFS= read -r -d '' file; do
      case "$file" in evidence/*) continue ;; esac
      if [ -e "$file" ]; then printf '%s\0' "$file"; fi
    done | tar --null --files-from=- -cf - | tar -xf - -C "$1"
  )
}

make_venv() {
  python3 -m venv "$1"
  "$1/bin/python" -m pip install -q --upgrade pip
}

# Build the sdist and wheel from a fresh copy of the source: build_dist WORK_DIR OUT_DIR
build_dist() {
  copy_source "$1/src"
  make_venv "$1/venv"
  "$1/venv/bin/python" -m pip install build twine
  "$1/venv/bin/python" -m build --outdir "$2" "$1/src"
}

# --- one function per CI job; each runs in a subshell with errexit on --------------------------

job_lint() {
  copy_source "$work/src"
  make_venv "$work/venv"
  cd "$work/src"
  "$work/venv/bin/python" -m pip install -e ".[dev]"
  "$work/venv/bin/ruff" check .
  "$work/venv/bin/ruff" format --check .
}

# job_test VERSION [IMAGE_TAG]
job_test() {
  local version="$1" tag="${2:-$1-slim}"
  copy_source "$work/src"
  if command -v uv >/dev/null 2>&1; then
    cd "$work/src"
    uv venv --python "$version" "$work/venv"
    VIRTUAL_ENV="$work/venv" uv pip install -e ".[dev]"
    "$work/venv/bin/python" -m pytest
    return
  fi
  # A pre-release tag moves with every new pre-release, so it is always pulled again.
  case "$tag" in
    *-rc-*) docker pull -q "python:$tag" ;;
    *) docker image inspect "python:$tag" >/dev/null 2>&1 || docker pull -q "python:$tag" ;;
  esac
  # git is added because CI runners have it and some tests are skipped without it. Root only
  # prepares the container; the install and the tests run as an ordinary user.
  docker run --rm --init --name "$label-$$-$version" --label "$label=$$" -v "$work/src":/src:ro \
    "python:$tag" sh -c '
      set -eu
      apt-get update -qq
      apt-get install -y -qq --no-install-recommends git >/dev/null
      useradd --create-home --home-dir /tmp/ci ci
      cp -R /src /tmp/ci/src
      chown -R ci: /tmp/ci/src
      exec runuser -u ci -- env HOME=/tmp/ci USER=ci LOGNAME=ci sh -c "
        set -eu
        cd /tmp/ci/src
        python -m venv /tmp/ci/venv
        . /tmp/ci/venv/bin/activate
        python -m pip install -q --disable-pip-version-check -e \".[dev]\"
        python -m pytest
      "
    '
}

job_build() {
  build_dist "$work" "$iteration_dir/dist"
  "$work/venv/bin/python" -m twine check --strict "$iteration_dir"/dist/*
}

job_leak() {
  build_dist "$work" "$work/dist"
  cd "$repo"
  bash scripts/leak-check.sh --history --dist "$work/dist/"
}

job_smoke() {
  local dist="$iteration_dir/dist" bin="$work/venv/bin"
  if ! selected build; then
    dist="$work/dist"
    build_dist "$work/build" "$dist"
  fi
  make_venv "$work/venv"
  "$bin/python" -m pip install "$dist"/*.whl
  # An empty HOME, as on a CI runner, so doctor does not read this user's client settings.
  mkdir -p "$work/home"
  export HOME="$work/home" LIAISON_HOME="$work/liaison-home" PATH="$bin:$PATH"
  cd "$repo"
  liaison --help
  liaison doctor
  liaison plugins
  "$bin/python" scripts/fresh-install-smoke.py
}

job_fresh() {
  bash "$repo/scripts/fresh-install-test.sh" --report-dir "$iteration_dir/fresh-install"
}

# --- runner -----------------------------------------------------------------------------------

# run_job CI_NAME SLUG FUNCTION [ARG...]
run_job() {
  local name="$1" slug="$2" log status began=$SECONDS
  shift 2
  log="$iteration_dir/$slug.log"
  work="$iteration_dir/work/$slug"
  mkdir -p "$work"
  # Not inside an `if`, which would switch errexit off in the stage. It runs in the background
  # because a signal interrupts `wait` at once, but not a foreground command.
  set +e
  (set -e; "$@") >"$log" 2>&1 &
  stage_pid=$!
  wait "$stage_pid"
  status=$?
  stage_pid=""
  set -e
  printf '%s\t%ss\n' "$name" "$((SECONDS - began))" >>"$iteration_dir/timings.tsv"
  total=$((total + 1))
  if [ "$status" = 0 ]; then
    printf 'PASS  %s\n' "$name"
  else
    if [ "${non_blocking:-0}" = 1 ]; then
      printf 'WARN  %s\n' "$name"
    else
      failed=$((failed + 1))
      printf 'FAIL  %s\n' "$name"
    fi
    echo "----- last 40 lines of $log (exit $status) -----"
    tail -n 40 "$log"
    echo "-----"
  fi
}

run_selected() {
  if selected lint; then run_job "Lint" lint job_lint; fi
  if selected test; then
    for version in "${versions[@]}"; do
      run_job "Test (Python $version, linux)" "test-$version" job_test "$version"
    done
  fi
  if [ "$prerelease" = 1 ]; then
    non_blocking=1 run_job "Test (next Python pre-release, non-blocking)" test-prerelease \
      job_test "$next_version" "$next_version-rc-slim"
  fi
  if selected build; then run_job "Build" build job_build; fi
  if selected leak; then run_job "Leak check" leak job_leak; fi
  if selected smoke; then run_job "Smoke (linux)" smoke job_smoke; fi
  if selected fresh && [ "$fast" = 0 ]; then run_job "Fresh install" fresh job_fresh; fi
}

echo "ci-local: logs in $run_dir"
if [ "$load" = 1 ]; then
  for ((i = 0; i < ($(nproc 2>/dev/null || echo 2) + 1) / 2; i++)); do
    python3 -c 'while True: pass' &
    burners+=($!)
  done
fi

passed=0
for ((iteration = 1; iteration <= repeat; iteration++)); do
  iteration_dir="$run_dir"
  if [ "$repeat" -gt 1 ]; then
    iteration_dir="$run_dir/iteration-$iteration"
    mkdir -p "$iteration_dir"
    echo "ci-local: iteration $iteration of $repeat"
  fi
  total=0
  failed=0
  run_selected
  [ "$total" -gt 0 ] || die "nothing to run"
  if [ "$failed" = 0 ]; then
    passed=$((passed + 1))
    echo "ci-local: PASS ($total jobs)"
  else
    echo "ci-local: FAIL ($failed of $total jobs)"
  fi
done

if [ "$repeat" -gt 1 ]; then echo "ci-local: $passed of $repeat iterations passed"; fi
[ "$passed" = "$repeat" ]
