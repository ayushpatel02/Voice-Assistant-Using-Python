"""The browser voice client, driven in a real Chromium.

Skipped unless Playwright and a browser are installed — ``pip install
playwright && playwright install chromium``. Set ``JARVIS_TEST_CHROMIUM`` to
use a browser already on the machine.

React is loaded from a CDN, so those requests are aborted here and the React
app never mounts. That is deliberate: ``/voice.js`` is served locally and is
what these tests exercise — the AudioWorklet, the PCM framing, the socket
protocol and the player's barge-in.
"""

from __future__ import annotations

import os
import threading
import time

import pytest

pytest.importorskip("playwright", reason="browser tests need playwright")
pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")

from playwright.sync_api import sync_playwright  # noqa: E402

from jarvis.config.settings import Settings  # noqa: E402
from jarvis.core.assistant import Assistant  # noqa: E402
from jarvis.interfaces.web.server import create_app  # noqa: E402
from jarvis.voice.backends.base import (  # noqa: E402
    AGENT_AUDIO,
    AGENT_TEXT,
    BARGE_IN,
    TURN_END,
    USER_TEXT,
    VoiceBackend,
    VoiceEvent,
)

_CHROMIUM_ARGS = [
    # A synthetic microphone, auto-granted, and audio without a user gesture.
    "--use-fake-device-for-media-stream",
    "--use-fake-ui-for-media-stream",
    "--autoplay-policy=no-user-gesture-required",
    "--no-sandbox",
]


class _Scripted(VoiceBackend):
    """Answers once audio is really flowing, so capture is proven first."""

    input_sample_rate = 16000
    output_sample_rate = 24000

    def __init__(self, speak_after: int, barge_after: int | None = None) -> None:
        self.speak_after = speak_after
        self.barge_after = barge_after
        self.frames = 0
        self.frame_sizes: set[int] = set()

    async def converse(self, mic):
        async for frame in mic:
            self.frames += 1
            self.frame_sizes.add(len(frame))
            if self.frames == self.speak_after:
                yield VoiceEvent(kind=USER_TEXT, text="what time is it")
                yield VoiceEvent(kind=AGENT_TEXT, text="Half past four.")
                # 2s of audio, so it is certainly still queued on barge-in.
                yield VoiceEvent(kind=AGENT_AUDIO, audio=bytes(bytearray([0x10, 0x20]) * 24000))
                yield VoiceEvent(kind=TURN_END, meta={"latency": {"total_latency": "0.4"}})
            elif self.barge_after and self.frames == self.barge_after:
                yield VoiceEvent(kind=BARGE_IN)


@pytest.fixture
def hud(monkeypatch):
    """Serve the real HUD with a scripted backend; yield (url, make_backend)."""
    import uvicorn

    import jarvis.voice.backends.factory as factory

    holder: dict = {}

    def install(backend):
        holder["backend"] = backend
        monkeypatch.setattr(factory, "build_voice_backend", lambda *a, **k: backend)
        return backend

    settings = Settings()
    settings.llm.provider = "fake"
    app = create_app(Assistant.create(settings=settings))
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 20
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started, "the HUD server did not start"
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}/", install
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@pytest.fixture
def page_factory():
    with sync_playwright() as playwright:
        launch: dict = {"args": _CHROMIUM_ARGS}
        binary = os.environ.get("JARVIS_TEST_CHROMIUM")
        if binary:
            launch["executable_path"] = binary
        try:
            browser = playwright.chromium.launch(**launch)
        except Exception as exc:  # playwright installed, browser not
            pytest.skip(f"no Chromium available: {exc}")
        try:
            yield browser.new_page
        finally:
            browser.close()


def _open(page_factory, url):
    page = page_factory()
    # The CDN is not needed for the code under test, and may be unreachable.
    page.route("**unpkg.com/**", lambda route: route.abort())
    page.goto(url, wait_until="domcontentloaded")
    assert page.evaluate("!!window.JarvisVoice"), "/voice.js did not load"
    page.evaluate(
        """
        window.__events = [];
        window.__session = new window.JarvisVoice.VoiceSession({
          sessionId: 'browsertest',
          onEvent: (e) => window.__events.push(e),
        });
        window.__started = window.__session.start().then(() => 'ok')
                                                   .catch((e) => 'ERR ' + e.message);
        """
    )
    return page


def test_the_browser_captures_80ms_frames_and_renders_what_comes_back(hud, page_factory):
    url, install = hud
    backend = install(_Scripted(speak_after=5))
    page = _open(page_factory, url)

    page.wait_for_function("window.__events.some(e => e.type === 'turn_end')", timeout=20000)
    events = page.evaluate("window.__events")
    rate = page.evaluate("window.__session.context.sampleRate")
    scheduled = page.evaluate("window.__session.player.cursor > 0")
    page.evaluate("window.__session.stop()")

    assert [e["type"] for e in events] == [
        "ready", USER_TEXT, AGENT_TEXT, TURN_END,
    ]
    assert [e["text"] for e in events if e["text"]] == [
        "what time is it", "Half past four.",
    ]
    # The requested rate is honoured, so no resampling is needed anywhere.
    assert rate == 16000
    # 80ms of 16kHz 16-bit mono — the chunk size Deepgram recommends for Flux.
    assert backend.frame_sizes == {2560}
    assert backend.frames >= 5
    # The binary agent audio really reached the speaker.
    assert scheduled


def test_barge_in_abandons_queued_audio_instead_of_draining_it(hud, page_factory):
    url, install = hud
    install(_Scripted(speak_after=3, barge_after=25))
    page = _open(page_factory, url)

    page.wait_for_function("window.__session.player.cursor > 0", timeout=20000)
    queued = page.evaluate("window.__session.player.sources.size")
    assert queued >= 1

    page.wait_for_function(
        "window.__events.some(e => e.type === 'barge_in')", timeout=20000
    )
    page.wait_for_timeout(250)
    assert page.evaluate("window.__session.player.sources.size") == 0
    assert page.evaluate("window.__session.player.cursor") == 0
    page.evaluate("window.__session.stop()")


# --- The HUD itself -------------------------------------------------------


def test_the_hud_renders_and_answers_a_typed_message(hud, page_factory):
    """A smoke test of the window's actual interface."""
    url, _install = hud
    page = page_factory()
    page.goto(url, wait_until="load")

    # Capabilities arrive from /api/skills.
    page.wait_for_selector(".skill", timeout=10000)
    assert page.eval_on_selector_all(".skill .n", "n => n.length") > 5

    # The reactor is a real, sized canvas, not a placeholder.
    box = page.eval_on_selector(
        ".reactor", "c => ({w: c.width, h: c.height, drawn: !!c.getContext('2d')})"
    )
    assert box["w"] > 0 and box["h"] > 0 and box["drawn"]
    assert page.text_content(".reactor-label") == "standby"

    page.fill(".composer input", "hello there")
    page.keyboard.press("Enter")
    page.wait_for_function(
        "document.querySelectorAll('.msg.assistant').length >= 2", timeout=10000
    )

    texts = page.eval_on_selector_all(".msg .body", "n => n.map(x => x.textContent)")
    assert any("hello there" in t for t in texts)
    # The offline echo brain answers, so some reply came back through /ws.
    assert len(texts) >= 3


def test_the_reactor_follows_the_conversation_state(hud, page_factory):
    url, _install = hud
    page = page_factory()
    page.goto(url, wait_until="load")
    page.wait_for_selector(".skill", timeout=10000)

    assert page.get_attribute(".stage", "data-state") == "idle"
    page.evaluate("window.__hud.awaiting = true")
    page.wait_for_function(
        "document.querySelector('.stage').dataset.state === 'thinking'", timeout=5000
    )
    assert page.text_content(".reactor-label") == "processing"

    page.evaluate("window.__hud.awaiting = false")
    page.wait_for_function(
        "document.querySelector('.stage').dataset.state === 'idle'", timeout=5000
    )
