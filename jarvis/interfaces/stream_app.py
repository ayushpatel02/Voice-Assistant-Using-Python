"""Streaming voice entry point: continuous listening with barge-in.

``jarvis voice`` waits for a wake word and then takes one turn at a time.
This drives whichever streaming backend is configured — the composable Flux
stack or Deepgram's Voice Agent — so audio flows both ways at once and the
user can talk over the assistant.

:func:`drive` holds the whole event loop and takes its player as an argument,
so it is testable with no audio hardware at all.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any, Callable, Protocol

from ..voice.backends.base import (
    AGENT_AUDIO,
    AGENT_TEXT,
    BARGE_IN,
    ERROR,
    TOOL,
    TURN_END,
    USER_TEXT,
    VoiceBackend,
    VoiceEvent,
)

log = logging.getLogger(__name__)


class Player(Protocol):
    """Whatever turns PCM into sound, and can be silenced at once."""

    def write(self, pcm: bytes) -> None: ...

    def stop(self) -> None: ...


def describe_turn(event: VoiceEvent) -> str:
    """One readable line about how a turn ended.

    The latency breakdown is what makes the two backends comparable, so it is
    surfaced rather than logged and forgotten.
    """
    if event.meta.get("interrupted"):
        heard = event.meta.get("text_spoken") or ""
        return f"  [interrupted after {event.meta.get('audio_played_ms', 0)}ms: {heard!r}]"
    latency = event.meta.get("latency") or {}
    if latency:
        parts = ", ".join(f"{k}={v}" for k, v in sorted(latency.items()))
        return f"  [turn done — {parts}]"
    duration = event.meta.get("audio_duration_ms")
    return f"  [turn done — {duration}ms of audio]" if duration else "  [turn done]"


async def drive(
    backend: VoiceBackend,
    mic: AsyncIterator[bytes],
    player: Player,
    *,
    name: str = "Jarvis",
    report: Callable[[str], Any] = print,
) -> None:
    """Pump one conversation: play what comes back, stop dead on barge-in."""
    async for event in backend.converse(mic):
        if event.kind == AGENT_AUDIO:
            player.write(event.audio)
        elif event.kind == BARGE_IN:
            # Silence the device buffer; the user is already talking over it.
            player.stop()
            report("  [interrupted]")
        elif event.kind == USER_TEXT:
            report(f"You: {event.text}")
        elif event.kind == AGENT_TEXT:
            report(f"{name}: {event.text}")
        elif event.kind == TOOL:
            report(f"  [tool: {event.text}]")
        elif event.kind == TURN_END:
            report(describe_turn(event))
        elif event.kind == ERROR:
            report(f"  [error: {event.text}]")


def run_stream(allow_power: bool = False) -> None:
    import asyncio

    from ..config.settings import load_settings
    from ..core.assistant import Assistant
    from ..voice.backends.factory import build_voice_backend
    from ..voice.streaming_io import StreamingPlayer, microphone_frames

    settings = load_settings()
    try:
        assistant = Assistant.create(settings=settings, allow_power=allow_power)
        session = assistant.new_session("voice")
        backend = build_voice_backend(settings, assistant, session)
    except Exception as exc:
        print(f"Could not start streaming voice: {exc}")
        return

    player = StreamingPlayer(backend.output_sample_rate)
    print(
        f"{settings.assistant.name} listening "
        f"({settings.voice.backend} backend). Just talk — Ctrl+C to stop."
    )

    async def main() -> None:
        mic = microphone_frames(backend.input_sample_rate, backend.frame_bytes)
        await drive(backend, mic, player, name=settings.assistant.name)

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nStopping.")
    except RuntimeError as exc:
        print(f"\nStreaming voice stopped: {exc}")
    finally:
        player.close()
        assistant.shutdown()
