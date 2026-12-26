"""The desktop window: port selection and the fallback chain.

Nothing is launched here — each strategy is checked in isolation, so the test
runs on a machine with no browser and no display.
"""

from __future__ import annotations

import socket
from pathlib import Path

import pytest

from jarvis.interfaces import desktop


def test_free_port_is_actually_free():
    port = desktop.free_port()
    assert 1024 < port < 65536
    # Nothing is holding it, so it can be bound straight away.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))


def test_free_port_differs_between_windows():
    assert len({desktop.free_port() for _ in range(5)}) > 1


def test_browser_binary_is_none_when_nothing_is_installed(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda _name: None)
    monkeypatch.setattr(Path, "exists", lambda _self: False)
    assert desktop.browser_binary() is None


def test_browser_binary_prefers_the_first_candidate_found(monkeypatch):
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/chromium" if name == "chromium" else None
    )
    monkeypatch.setattr(Path, "exists", lambda _self: False)
    assert desktop.browser_binary() == "/usr/bin/chromium"


def test_app_window_is_skipped_when_no_browser_exists(monkeypatch, tmp_path):
    monkeypatch.setattr(desktop, "browser_binary", lambda: None)
    assert desktop.open_in_app_window("http://127.0.0.1:1/", tmp_path) is None


def test_app_window_asks_for_a_chromeless_window_and_its_own_profile(monkeypatch, tmp_path):
    captured: dict = {}

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        return "process"

    monkeypatch.setattr(desktop, "browser_binary", lambda: "/usr/bin/google-chrome")
    monkeypatch.setattr("subprocess.Popen", fake_popen)

    profile = tmp_path / "window"
    assert desktop.open_in_app_window("http://127.0.0.1:9/", profile) == "process"

    argv = captured["argv"]
    assert argv[0] == "/usr/bin/google-chrome"
    # --app is what removes the tabs and the address bar.
    assert "--app=http://127.0.0.1:9/" in argv
    # A profile of its own, so an existing browser session is never disturbed.
    assert f"--user-data-dir={profile}" in argv
    assert profile.is_dir()


def test_webview_reports_failure_rather_than_raising(monkeypatch):
    """No display or no platform backend must fall through, not crash."""
    import builtins

    real_import = builtins.__import__

    def no_webview(name, *args, **kwargs):
        if name == "webview":
            raise ImportError("not installed")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_webview)
    assert desktop.open_in_webview("http://127.0.0.1:1/") is False


def test_wait_until_serving_gives_up(monkeypatch):
    class Never:
        started = False

    assert desktop.wait_until_serving(Never(), timeout=0.2) is False


def test_wait_until_serving_returns_once_started():
    class Ready:
        started = True

    assert desktop.wait_until_serving(Ready(), timeout=5) is True
