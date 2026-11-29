"""Local WebSocket stand-ins for Deepgram's streaming APIs.

Real sockets on 127.0.0.1, so framing, message order and control flow are
genuinely exercised with no key, no network and no microphone. ``localhost``
also bypasses the egress proxy that blocks outbound WebSocket upgrades, which
is why these tests can run anywhere.

The Flux STT fake is *driven by the test*: push event dicts onto its queue and
they reach the client in order. That makes timing-sensitive behaviour such as
barge-in deterministic instead of a race.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

import websockets

SPEECH_ID = "dg_sp_abcdef123456"


async def _until_first(*coros) -> None:
    """Run coroutines until the first finishes, then cancel the rest.

    A fake's handler must end when the *client* disconnects; otherwise
    closing the server waits forever on a handler still reading its outbox.
    """
    tasks = [asyncio.create_task(c) for c in coros]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@contextlib.asynccontextmanager
async def serve(handler):
    """Run ``handler`` on an ephemeral localhost port; yield its ws:// URL."""
    async with websockets.serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        yield f"ws://127.0.0.1:{port}"


class Recorder:
    """What a fake server received."""

    def __init__(self) -> None:
        self.control: list[dict] = []
        self.audio_bytes = 0
        self.audio_frames = 0

    def note(self, message: Any) -> dict | None:
        if isinstance(message, bytes):
            self.audio_bytes += len(message)
            self.audio_frames += 1
            return None
        payload = json.loads(message)
        self.control.append(payload)
        return payload

    def sent(self, kind: str) -> list[dict]:
        return [m for m in self.control if m.get("type") == kind]


@contextlib.asynccontextmanager
async def fake_flux_stt():
    """Flux STT whose turn events the test pushes, in order.

    Yields ``(url, recorder, push)``. ``push`` takes an event dict; pushing
    ``None`` closes the socket.
    """
    recorder = Recorder()
    outbox: asyncio.Queue[Any] = asyncio.Queue()

    async def handler(ws):
        await ws.send(json.dumps({"type": "Connected"}))

        async def read():
            async for message in ws:
                recorder.note(message)

        async def write():
            while True:
                event = await outbox.get()
                if event is None:
                    return
                await ws.send(json.dumps(event))

        await _until_first(read(), write())

    async def push(event: dict | None) -> None:
        await outbox.put(event)

    async with serve(handler) as url:
        yield url, recorder, push


def turn(event: str, transcript: str = "", **extra: Any) -> dict:
    """One Flux STT ``TurnInfo`` event."""
    return {"type": "TurnInfo", "event": event, "transcript": transcript, **extra}


@contextlib.asynccontextmanager
async def fake_flux_tts(
    audio_bytes_per_speak: int = 480, flush_gate: "asyncio.Event | None" = None
):
    """Flux TTS that honours the real turn lifecycle.

    ``Speak`` starts a turn (once) and returns audio; ``Flush`` ends it with
    ``Flushed`` + ``SpeechMetadata``; ``Interrupt`` answers ``SpeechInterrupted``
    with the text split. Yields ``(url, recorder)``.

    ``flush_gate`` holds back a turn's completion so a test can keep it
    "still speaking" and make barge-in deterministic. It is awaited on a
    separate task, never in the read loop — a real server stays responsive to
    ``Interrupt`` while a turn is draining, and so must this one.
    """
    recorder = Recorder()

    async def handler(ws):
        await ws.send(json.dumps({"type": "Connected"}))
        state = {"speaking": False}
        pending: list[asyncio.Task] = []

        async def finish_turn():
            if flush_gate is not None:
                await flush_gate.wait()
            await ws.send(json.dumps({"type": "Flushed", "speech_id": SPEECH_ID}))
            await ws.send(
                json.dumps(
                    {
                        "type": "SpeechMetadata",
                        "speech_id": SPEECH_ID,
                        "audio_duration_ms": 640,
                        "input_character_count": 20,
                        "billable_character_count": 20,
                    }
                )
            )
            state["speaking"] = False

        try:
            async for message in ws:
                payload = recorder.note(message)
                if payload is None:
                    continue
                kind = payload.get("type")

                if kind == "Speak":
                    if not state["speaking"]:
                        state["speaking"] = True
                        await ws.send(
                            json.dumps(
                                {"type": "SpeechStarted", "speech_id": SPEECH_ID}
                            )
                        )
                    await ws.send(b"\x01\x02" * (audio_bytes_per_speak // 2))

                elif kind == "Flush":
                    pending.append(asyncio.create_task(finish_turn()))

                elif kind == "Interrupt":
                    offset = (payload.get("playback_offset") or {}).get("value", 0)
                    await ws.send(
                        json.dumps(
                            {
                                "type": "SpeechInterrupted",
                                "audio_played_ms": offset,
                                "text_spoken": "The time is",
                                "text_remaining": " half past four.",
                                "metadata": {
                                    "speech_id": SPEECH_ID,
                                    "audio_duration_ms": offset,
                                },
                            }
                        )
                    )
                    state["speaking"] = False

                elif kind == "Close":
                    return
        finally:
            for task in pending:
                task.cancel()

    async with serve(handler) as url:
        yield url, recorder


@contextlib.asynccontextmanager
async def fake_agent():
    """Deepgram Voice Agent whose server events the test pushes.

    Yields ``(url, recorder, push)``. ``push`` takes a dict (JSON event) or
    bytes (agent audio); ``None`` closes the socket.
    """
    recorder = Recorder()
    outbox: asyncio.Queue[Any] = asyncio.Queue()

    async def handler(ws):
        await ws.send(json.dumps({"type": "Welcome", "request_id": "req_test"}))

        async def read():
            async for message in ws:
                recorder.note(message)

        async def write():
            while True:
                event = await outbox.get()
                if event is None:
                    return
                await ws.send(event if isinstance(event, bytes) else json.dumps(event))

        await _until_first(read(), write())

    async def push(event) -> None:
        await outbox.put(event)

    async with serve(handler) as url:
        yield url, recorder, push


async def next_event(stream, kind: str, *, timeout: float = 5.0):
    """Pull from an async generator until an event of ``kind`` arrives.

    Returns ``(event, everything_seen)`` so a test can assert on the sequence
    that led there as well as on the event itself.
    """
    seen = []

    async def scan():
        async for event in stream:
            seen.append(event)
            if event.kind == kind:
                return event
        raise AssertionError(f"stream ended before a {kind!r} event; saw {seen}")

    return await asyncio.wait_for(scan(), timeout), seen


async def wait_until(predicate, *, timeout: float = 5.0, interval: float = 0.02):
    """Poll ``predicate`` until it is true, or fail.

    Used where a producer queues an event *before* writing to the socket, so
    observing the event does not yet guarantee the write landed.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(interval)
    raise AssertionError("condition was never met")
