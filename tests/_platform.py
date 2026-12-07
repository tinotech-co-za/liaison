"""Small helpers that keep the tests honest on Windows, macOS and Linux."""


def set_home(monkeypatch, home) -> None:
    """Point the user's home directory at `home` on every platform.

    `Path.home()` reads HOME on POSIX but USERPROFILE on Windows, so a test that
    sets only HOME still resolves a different profile there.
    """
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
