"""Small helpers that keep the tests honest on Windows, macOS and Linux."""

import pytest


def set_home(monkeypatch, home) -> None:
    """Point the user's home directory at `home` on every platform.

    `Path.home()` reads HOME on POSIX but USERPROFILE on Windows, so a test that
    sets only HOME still resolves a different profile there.
    """
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


def symlink_or_skip(link, target) -> None:
    """Create a symlink, or skip where the platform does not permit it (Windows without privileges)."""
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("creating symlinks is not permitted here")
