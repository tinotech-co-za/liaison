#!/usr/bin/env bash
# Run the leak and secret gate. All arguments are passed to scripts/leak_check.py;
# run it with --help for the list. Works on Linux, macOS and Git Bash on Windows.
set -eu

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Find a Python 3.10 or newer. LEAK_CHECK_PYTHON overrides the search.
find_python() {
  if [ -n "${LEAK_CHECK_PYTHON:-}" ]; then
    echo "$LEAK_CHECK_PYTHON"
    return 0
  fi
  for candidate in python3 python py; do
    if command -v "$candidate" >/dev/null 2>&1; then
      if "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
        echo "$candidate"
        return 0
      fi
    fi
  done
  return 1
}

if ! python_bin="$(find_python)"; then
  echo "leak-check: Python 3.10 or newer is required (set LEAK_CHECK_PYTHON to point at one)" >&2
  exit 2
fi

exec "$python_bin" "$here/leak_check.py" "$@"
