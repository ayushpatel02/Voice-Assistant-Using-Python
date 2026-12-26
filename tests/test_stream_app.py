"""The streaming voice loop: what each event does to the speaker and the screen.

No audio hardware: the player records calls and the backend is scripted.
"""

from __future__ import annotations

import asyncio

from jarvis.interfaces.stream_app import describe_turn, drive
from jarvis.voice.backends.base import (
    AGENT_AUDIO,
    AGENT_TEXT,
    BARGE_IN,
    ERROR,
    TOOL,
    TURN_END,
    USER_TEXT,
    FakeVoiceBackend,
    VoiceEvent,
)


class RecordingPlayer:
    def __init__(self) -> None:
        self.written: list[bytes] = []
        self.stops = 0

    def write(self, pcm: bytes) -> None:
        self.written.append(pcm)

    def stop(self) -> None:
        self.stops += 1


async def _no_mic():
    return
    yield b""  # pragma: no cover - makes this an async generator


def _run(script):
    player = RecordingPlayer()
    lines: list[str] = []
    backend = FakeVoiceBackend(script)
    asyncio.run(drive(backend, _no_mic(), player, name="Jarvis", report=lines.append))
    return player, lines


def test_audio_reaches_the_speaker_and_text_reaches_the_screen():
    player, lines = _run(
        [
            VoiceEvent(kind=USER_TEXT, text="what time is it"),
            VoiceEvent(kind=TOOL, text="get_time"),
            VoiceEvent(kind=AGENT_TEXT, text="Half past four."),
            VoiceEvent(kind=AGENT_AUDIO, audio=b"\x01\x02"),
            VoiceEvent(kind=AGENT_AUDIO, audio=b"\x03\x04"),
        ]
    )

    assert player.written == [b"\x01\x02", b"\x03\x04"]
    assert player.stops == 0
    assert lines == [
        "You: what time is it",
        "  [tool: get_time]",
        "Jarvis: Half past four.",
    ]


def test_barge_in_silences_the_speaker_at_once():
    player, lines = _run(
        [
            VoiceEvent(kind=AGENT_AUDIO, audio=b"\x01\x02"),
            VoiceEvent(kind=BARGE_IN),
            VoiceEvent(kind=AGENT_AUDIO, audio=b"\x05\x06"),
        ]
    )

    # Queued audio is abandoned, not drained; later audio still plays.
    assert player.stops == 1
    assert player.written == [b"\x01\x02", b"\x05\x06"]
    assert "  [interrupted]" in lines


def test_errors_are_reported_not_raised():
    _, lines = _run([VoiceEvent(kind=ERROR, text="bad think model")])
    assert lines == ["  [error: bad think model]"]


def test_the_microphone_is_consumed_by_the_backend():
    async def mic():
        for _ in range(4):
            yield b"\x00\x01" * 1280

    backend = FakeVoiceBackend([])
    asyncio.run(drive(backend, mic(), RecordingPlayer(), report=lambda _: None))
    assert backend.audio_seen == 4 * 2560


def test_turn_summary_shows_the_latency_breakdown():
    """This line is what makes the two backends comparable."""
    line = describe_turn(
        VoiceEvent(kind=TURN_END, meta={"latency": {"stt_latency": "0.21", "total_latency": "0.8"}})
    )
    assert "stt_latency=0.21" in line and "total_latency=0.8" in line


def test_turn_summary_shows_what_the_user_actually_heard():
    line = describe_turn(
        VoiceEvent(
            kind=TURN_END,
            meta={"interrupted": True, "audio_played_ms": 2340, "text_spoken": "The time is"},
        )
    )
    assert "interrupted after 2340ms" in line and "The time is" in line


def test_turn_summary_falls_back_to_the_audio_duration():
    line = describe_turn(VoiceEvent(kind=TURN_END, meta={"audio_duration_ms": 640}))
    assert "640ms" in line
    assert describe_turn(VoiceEvent(kind=TURN_END)) == "  [turn done]"
