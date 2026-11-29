"""Desktop app: a native window onto the assistant, with no terminal.

The HUD is already HTML, so the window only has to host it. Three strategies
are tried in order, so this works whatever is installed:

1. **pywebview** — a real OS window using the system webview (WebKit on
   macOS, WebView2 on Windows, WebKitGTK on Linux). No Chromium is bundled and
   no JavaScript toolchain is involved, and PyInstaller can turn the result
   into a double-clickable ``.app`` / ``.exe``. Optional extra, because its
   Linux backend needs PyGObject.
2. **A chromeless Chrome or Edge window** (``--app=``) — looks and behaves
   like an app window, needs no extra Python dependency.
3. **The default browser** — always available.

The server is bound to loopback on a free port and started in this process, so
there is nothing to run first and nothing left listening afterwards.
"""

from __future__ import annotations

import contextlib
import logging
import os
import socket
import subprocess
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

WINDOW_TITLE = "J.A.R.V.I.S"
WINDOW_SIZE = (1180, 820)

#: Checked in order; the first that exists is used for the chromeless window.
_BROWSER_BINARIES = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "microsoft-edge",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
)


def free_port() -> int:
    """An unused loopback port, so two windows never collide."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def browser_binary() -> str | None:
    """A Chrome-family binary that supports ``--app=``, if one is installed."""
    import shutil

    for candidate in _BROWSER_BINARIES:
        found = shutil.which(candidate) or (
            candidate if Path(candidate).exists() else None
        )
        if found:
            return found
    return None


def serve(app, port: int) -> "tuple[object, threading.Thread]":
    """Run the HUD server on loopback, in a daemon thread."""
    import uvicorn

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True, name="jarvis-hud")
    thread.start()
    return server, thread


def wait_until_serving(server, timeout: float = 25.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if getattr(server, "started", False):
            return True
        time.sleep(0.05)
    return False


def webview_backend_available() -> bool:
    """Is there a usable native webview on this machine?

    Asked separately, and quietly: pywebview logs a full traceback when a
    platform backend is missing, which is noise when that is simply the signal
    to try the next strategy. Probing first keeps the real ``start()`` call
    unmuffled, so genuine problems still surface.
    """
    try:
        import webview.guilib as guilib
    except ImportError:
        return False

    logger = logging.getLogger("pywebview")
    previous = logger.level
    logger.setLevel(logging.CRITICAL)
    try:
        with open(os.devnull, "w") as devnull, contextlib.redirect_stderr(devnull):
            guilib.initialize()
        return True
    except Exception as exc:
        log.info("No native webview backend: %s", exc)
        return False
    finally:
        logger.setLevel(previous)


def open_in_webview(url: str) -> bool:
    """A native window via pywebview. Blocks until it is closed."""
    if not webview_backend_available():
        return False
    import webview

    try:
        webview.create_window(
            WINDOW_TITLE,
            url,
            width=WINDOW_SIZE[0],
            height=WINDOW_SIZE[1],
            background_color="#03070C",
        )
        webview.start()
        return True
    except Exception as exc:
        log.info("pywebview could not open a window: %s", exc)
        return False


def open_in_app_window(url: str, profile_dir: Path) -> "subprocess.Popen | None":
    """A chromeless Chrome/Edge window: an app window without the extra dep."""
    binary = browser_binary()
    if binary is None:
        return None
    profile_dir.mkdir(parents=True, exist_ok=True)
    try:
        return subprocess.Popen(
            [
                binary,
                f"--app={url}",
                f"--window-size={WINDOW_SIZE[0]},{WINDOW_SIZE[1]}",
                # Its own profile, so this never reuses or disturbs a normal
                # browser session, and the microphone grant persists.
                f"--user-data-dir={profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        log.info("Could not open an app window with %s: %s", binary, exc)
        return None


def window_stayed_open(process: "subprocess.Popen", settle: float = 2.0) -> bool:
    """Did the browser actually open a window, or die on the spot?

    A browser with nowhere to draw (no display, no session bus) exits almost
    at once. Waiting on that corpse would look exactly like the user closing
    the app, so a quick death is treated as a failed strategy and the next one
    is tried instead.
    """
    try:
        process.wait(timeout=settle)
    except subprocess.TimeoutExpired:
        return True  # still running, so a window is up
    return False


def run_app(allow_power: bool = False) -> None:
    from ..config.settings import load_settings
    from ..core.assistant import Assistant
    from .web.server import create_app

    settings = load_settings()
    try:
        assistant = Assistant.create(settings=settings, allow_power=allow_power)
        app = create_app(assistant)
    except RuntimeError as exc:
        print(exc)
        print("Install the desktop requirements: pip install -e '.[web]'")
        return

    port = free_port()
    url = f"http://127.0.0.1:{port}/"
    server, _thread = serve(app, port)
    if not wait_until_serving(server):
        print("The interface did not start in time.")
        return

    print(f"{settings.assistant.name} ready — {url}")
    try:
        if open_in_webview(url):
            return

        process = open_in_app_window(url, settings.data_dir / "window")
        if process is not None and window_stayed_open(process):
            print("Close the window to quit.")
            process.wait()
            return

        import webbrowser

        webbrowser.open(url)
        print("Opened in your browser. Press Ctrl+C to quit.")
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        server.should_exit = True
        assistant.shutdown()
