#!/usr/bin/env bash
# Prove that Liaison installs and works on machines that hold nothing of ours.
#
#   scripts/fresh-install-test.sh [--dist DIR | --pypi [VERSION]] [--images LIST]
#                                 [--report-dir DIR] [--keep]
#
# By default the sdist and wheel are built from the files git tracks (plus untracked files
# git does not ignore) inside a container, then installed into clean containers, one per
# image, and exercised end to end by scripts/fresh_install_driver.py. The host needs Docker,
# git, bash and tar; no Python.
#
#   --dist DIR         test the wheel and sdist already in DIR instead of building them
#   --pypi [VERSION]   install liaison-sync from PyPI instead (use it after a release)
#   --images LIST      comma separated image names (default below)
#   --report-dir DIR   where report.md, report.json and logs/ go (default evidence/fresh-install)
#   --keep             keep the containers and the scratch directory for debugging
#
# Each test container starts from the bare image with no mounts of the home directory, no
# LIAISON_* variables and no network configuration of ours. Its only mounts are read-only: the
# built packages, the driver and the fixtures. Everything this script creates carries the label
# liaison-fresh-install and is removed on exit. The base images it pulls are left in place;
# they are only a download cache.
#
# Windows and macOS cannot be run here. The CI matrix covers them.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/.." && pwd)"

default_images="python:3.10-slim,python:3.12-slim,python:3.13-slim,ubuntu:24.04"
builder_image="python:3.12-slim"
label="liaison-fresh-install"
run_id="$(date +%s)-$$"

dist_dir=""
pypi=0
pypi_version=""
images="$default_images"
report_dir="$repo/evidence/fresh-install"
keep=0

usage() {
  sed -n '2,24p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [ $# -gt 0 ]; do
  case "$1" in
    --dist) dist_dir="${2:?--dist needs a directory}"; shift 2 ;;
    --pypi)
      pypi=1
      shift
      if [ $# -gt 0 ] && [[ "$1" != -* ]]; then pypi_version="$1"; shift; fi
      ;;
    --images) images="${2:?--images needs a list}"; shift 2 ;;
    --report-dir) report_dir="${2:?--report-dir needs a directory}"; shift 2 ;;
    --keep) keep=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "fresh-install-test: unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [ "$pypi" = 1 ] && [ -n "$dist_dir" ]; then
  echo "fresh-install-test: --dist and --pypi cannot be combined" >&2
  exit 2
fi
for tool in docker git tar; do
  command -v "$tool" >/dev/null 2>&1 || { echo "fresh-install-test: $tool is required" >&2; exit 2; }
done
docker info >/dev/null 2>&1 || { echo "fresh-install-test: cannot reach the Docker daemon" >&2; exit 2; }

# `retry CMD...` for steps that reach the network: three attempts, output hidden unless all fail,
# the last exit status kept. POSIX sh, because the containers run the same text.
retry_sh='
retry() {
  attempt=1
  retry_log="$(mktemp)"
  while :; do
    if "$@" >"$retry_log" 2>&1; then rm -f "$retry_log"; return 0; else status=$?; fi
    if [ "$attempt" -ge 3 ]; then break; fi
    echo "fresh-install-test: attempt $attempt failed (exit $status), retrying: $*" >&2
    sleep $((attempt * 5))
    attempt=$((attempt + 1))
  done
  echo "fresh-install-test: failed after $attempt attempts (exit $status): $*" >&2
  cat "$retry_log" >&2
  rm -f "$retry_log"
  return "$status"
}
'
eval "$retry_sh"

mkdir -p "$report_dir/logs"
report_dir="$(cd "$report_dir" && pwd)"
work="$(mktemp -d "${TMPDIR:-/tmp}/liaison-fresh-install.XXXXXX")"
mkdir -p "$work/dist" "$work/driver"
docker image inspect "$builder_image" >/dev/null 2>&1 || retry docker pull -q "$builder_image"

cleanup() {
  local status=$?
  if [ "$keep" = 1 ]; then
    echo "fresh-install-test: kept the scratch directory $work and the containers labelled $label=$run_id"
  else
    docker ps -aq --filter "label=$label=$run_id" | xargs -r docker rm -f >/dev/null 2>&1 || true
    docker images -q --filter "label=$label=$run_id" | xargs -r docker rmi -f >/dev/null 2>&1 || true
    docker volume ls -q --filter "label=$label=$run_id" | xargs -r docker volume rm -f >/dev/null 2>&1 || true
    docker network ls -q --filter "label=$label=$run_id" | xargs -r docker network rm >/dev/null 2>&1 || true
    rm -rf "$work"
  fi
  exit "$status"
}
trap cleanup EXIT

say() { printf '%s\n' "fresh-install-test: $*"; }
started="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
began=$SECONDS

# --- the driver and its fixtures --------------------------------------------------------------
cp "$here/fresh_install_driver.py" "$work/driver/"
cp -R "$repo/tests/fixtures/fresh-install" "$work/driver/fixtures"

# --- the packages -----------------------------------------------------------------------------
if [ "$pypi" = 1 ]; then
  say "testing liaison-sync${pypi_version:+==$pypi_version} from PyPI"
  mode="pypi"
elif [ -n "$dist_dir" ]; then
  say "testing the packages in $dist_dir"
  mode="wheel"
  cp "$dist_dir"/*.whl "$work/dist/"
  cp "$dist_dir"/*.tar.gz "$work/dist/" 2>/dev/null || true
else
  mode="wheel"
  say "building the sdist and wheel from the working tree in a container"
  mkdir -p "$work/src"
  (
    cd "$repo"
    git ls-files -z --cached --others --exclude-standard | while IFS= read -r -d '' file; do
      case "$file" in evidence/*) continue ;; esac
      [ -e "$file" ] && printf '%s\0' "$file"
    done | tar --null --files-from=- -cf - | tar -xf - -C "$work/src"
  )
  builder="liaison-fresh-install-build-$run_id"
  docker run --name "$builder" --label "$label=$run_id" -v "$work/src":/src:ro "$builder_image" sh -c "$retry_sh"'
    set -eu
    cp -R /src /tmp/build-src
    cd /tmp/build-src
    retry python -m pip install -q --disable-pip-version-check --root-user-action=ignore build
    # The isolated build downloads the build backend, so it is retried too.
    retry python -m build --outdir /tmp/out .
    ls /tmp/out
  '
  docker cp "$builder:/tmp/out/." "$work/dist/"
  docker rm -f "$builder" >/dev/null
fi
if [ "$mode" = wheel ]; then
  ls "$work/dist"/*.whl >/dev/null 2>&1 || { say "no wheel to test" >&2; exit 2; }
fi

# --- README commands --------------------------------------------------------------------------
readme_found=""
for command in "pipx install liaison-sync" "uv tool install liaison-sync" "pip install liaison-sync" \
  "liaison setup --apply" "liaison doctor"; do
  if grep -qF -- "$command" "$repo/README.md"; then readme_found="$readme_found|$command"; fi
done
readme_found="${readme_found#|}"

# --- one container per image ------------------------------------------------------------------
# Runs as root only long enough to install Python on images that lack it and to create an
# ordinary user; the driver itself runs as that user.
prep="$retry_sh"'
set -eu
# Update and install are retried together: a failed update only shows up as a failed install.
apt_python() {
  apt-get -o Acquire::Retries=3 update -qq &&
    apt-get -o Acquire::Retries=3 install -y -qq --no-install-recommends python3 python3-venv python3-pip
}
if ! command -v python3 >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  retry apt_python
fi
useradd --create-home --shell /bin/bash user
exec runuser -u user -- env HOME=/home/user USER=user LOGNAME=user python3 /driver/fresh_install_driver.py run "$@"
'

# The host name is scrubbed from the evidence and then checked for. A short or generic name (a
# host called `ubuntu`, say) that is also part of an image name or a path is not specific to this
# machine, and scrubbing it would damage the logs, so such a name is left alone.
host_name="$(hostname 2>/dev/null || true)"
if [ "${#host_name}" -lt 4 ]; then host_name=""; fi
case ",$images," in *"$host_name"*) host_name="" ;; esac

slug_of() { printf '%s' "$1" | tr '/:' '--'; }

scrub() {
  # Container host names and Docker's private addresses carry no meaning outside the run, and the
  # host's own names must never appear in evidence.
  local file="$1" container_host="$2"
  sed -E -i \
    -e 's/\b(10\.[0-9]+|172\.(1[6-9]|2[0-9]|3[01])|192\.168)\.[0-9]+\.[0-9]+\b/<ip>/g' \
    -e "s#$repo#<repo>#g" \
    -e "s#$work#<scratch>#g" \
    "$file"
  if [ -n "$container_host" ]; then sed -E -i -e "s/\\b$container_host\\b/<container>/g" "$file"; fi
  if [ -n "$host_name" ]; then sed -E -i -e "s/\\b$host_name\\b/<host>/g" "$file"; fi
  if [ -n "${HOME:-}" ]; then sed -E -i -e "s#$HOME#<home>#g" "$file"; fi
}

run_image() {
  local image="$1" slug folder name started_at code host
  slug="$(slug_of "$image")"
  folder="$work/images/$slug"
  mkdir -p "$folder"
  name="liaison-fresh-install-$slug-$run_id"
  started_at=$SECONDS
  docker image inspect "$image" >/dev/null 2>&1 || retry docker pull -q "$image"
  local digest
  digest="$(docker image inspect --format '{{if .RepoDigests}}{{index .RepoDigests 0}}{{end}}' "$image")"
  local args=(--image "$image" --mode "$mode" --dist /dist --fixtures /driver/fixtures)
  if [ "$mode" = pypi ] && [ -n "$pypi_version" ]; then args+=(--version "$pypi_version"); fi
  set +e
  timeout --kill-after=30 2400 docker run --name "$name" --label "$label=$run_id" \
    -v "$work/dist":/dist:ro -v "$work/driver":/driver:ro \
    "$image" sh -c "$prep" sh "${args[@]}" >"$folder/raw.txt" 2>&1
  code=$?
  set -e
  host="$(docker inspect --format '{{.Config.Hostname}}' "$name" 2>/dev/null || true)"
  scrub "$folder/raw.txt" "$host"
  # Everything between the markers is the machine readable result.
  sed -n '/^@@FRESH-INSTALL-RESULT-BEGIN@@$/,/^@@FRESH-INSTALL-RESULT-END@@$/p' "$folder/raw.txt" \
    | sed '1d;$d' >"$folder/result.json"
  [ -s "$folder/result.json" ] || rm -f "$folder/result.json"
  printf '{"image": "%s", "digest": "%s", "exit_code": %s, "seconds": %s}\n' \
    "$image" "$digest" "$code" "$((SECONDS - started_at))" >"$folder/meta.json"
  if [ "$code" = 0 ]; then
    say "$image: PASS in $((SECONDS - started_at))s"
  else
    say "$image: FAILED (exit $code), last lines of its log:"
    tail -n 40 "$folder/raw.txt"
  fi
}

mkdir -p "$work/images"
IFS=',' read -r -a image_list <<<"$images"
pids=()
for image in "${image_list[@]}"; do
  run_image "$image" &
  pids+=($!)
done
for pid in "${pids[@]}"; do wait "$pid" || true; done

# --- the report -------------------------------------------------------------------------------
finished="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
report_args=(--work /work --dist /dist --mode "$mode" --version "$pypi_version" \
  --started "$started" --finished "$finished" --readme-commands "$readme_found")
for format in md json; do
  reporter="liaison-fresh-install-report-$format-$run_id"
  docker run --name "$reporter" --label "$label=$run_id" \
    -v "$work/images":/work:ro -v "$work/dist":/dist:ro -v "$work/driver":/driver:ro \
    "$builder_image" python /driver/fresh_install_driver.py report --format "$format" "${report_args[@]}" \
    >"$work/report.$format"
  docker rm -f "$reporter" >/dev/null
done
cp "$work/report.md" "$report_dir/report.md"
cp "$work/report.json" "$report_dir/report.json"
for folder in "$work"/images/*/; do
  slug="$(basename "$folder")"
  cp "$folder/raw.txt" "$report_dir/logs/$slug.txt"
done

# The evidence must not name this machine. A hit here is a bug in the scrubbing, not a pass.
leaks=0
for pattern in "$host_name" "${HOME:-}" "$repo"; do
  [ -n "$pattern" ] || continue
  if grep -rlF -- "$pattern" "$report_dir/report.md" "$report_dir/report.json" "$report_dir/logs" >/dev/null 2>&1; then
    say "the evidence still contains a host specific value ($pattern); see $report_dir" >&2
    leaks=1
  fi
done

overall=0
for folder in "$work"/images/*/; do
  grep -q '"exit_code": 0' "$folder/meta.json" || overall=1
  [ -s "$folder/result.json" ] || overall=1
done
[ "$leaks" = 0 ] || overall=1

say "report: $report_dir/report.md ($((SECONDS - began))s in total)"
if [ "$overall" = 0 ]; then say "PASS"; else say "FAIL"; fi
exit "$overall"
