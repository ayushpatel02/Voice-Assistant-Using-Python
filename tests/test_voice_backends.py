"""The VoiceBackend seam: the contract both voice architectures implement."""

from __future__ import annotations

import asyncio

import pytest

from jarvis.voice.backends.base import (
    AGENT_AUDIO,
    AGENT_TEXT,
    USER_TEXT,
    FakeVoiceBackend,
    VoiceBackend,
    VoiceEvent,
)


async def _frames(count: int, size: int):
    for _ in range(count):
        yield b"\x00\x01" * (size // 2)


@pytest.mark.parametrize("rate,expected", [(16000, 2560), (24000, 3840), (48000, 7680)])
def test_frame_bytes_is_one_80ms_chunk(rate, expected):
    class Backend(FakeVoiceBackend):
        input_sample_rate = rate

    assert Backend().frame_bytes == expected


def test_fake_backend_consumes_audio_then_replays_its_script():
    backend = FakeVoiceBackend(
        [
            VoiceEvent(kind=USER_TEXT, text="what time is it"),
            VoiceEvent(kind=AGENT_TEXT, text="It is nine o'clock."),
            VoiceEvent(kind=AGENT_AUDIO, audio=b"\x01\x02"),
        ]
    )

    async def scenario():
        return [e async for e in backend.converse(_frames(3, backend.frame_bytes))]

    events = asyncio.run(scenario())

    assert [e.kind for e in events] == [USER_TEXT, AGENT_TEXT, AGENT_AUDIO]
    assert events[0].text == "what time is it"
    assert events[2].audio == b"\x01\x02"
    assert backend.audio_seen == 3 * 2560


def test_voice_event_defaults_are_empty_not_shared():
    first, second = VoiceEvent(kind=USER_TEXT), VoiceEvent(kind=USER_TEXT)
    first.meta["latency_ms"] = 120
    assert second.meta == {}  # dataclass field(default_factory), not a shared dict
    assert first.text == "" and first.audio == b""


def test_backend_is_abstract():
    with pytest.raises(TypeError):
        VoiceBackend()  # type: ignore[abstract]
