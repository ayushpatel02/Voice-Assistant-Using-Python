"""Flux TTS streaming client: parsing offline, protocol against a local server."""

from __future__ import annotations

import asyncio
import urllib.parse

import pytest

from jarvis.voice.tts.flux_stream import (
    AUDIO,
    FLUSHED,
    SPEECH_INTERRUPTED,
    SPEECH_METADATA,
    SPEECH_STARTED,
    FluxTTSStream,
    parse_message,
)

pytest.importorskip("websockets", reason="needs the voice extra")
from tests.ws_fakes import SPEECH_ID, fake_flux_tts  # noqa: E402


def _params(url: str) -> dict[str, str]:
    return dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))


# --------------------------------------------------------------------------
# URL
# --------------------------------------------------------------------------


def test_endpoint_uses_v2_speak():
    url = FluxTTSStream().endpoint()
    # /v1/speak does not serve Flux voices.
    assert url.startswith("wss://api.deepgram.com/v2/speak?")
    assert _params(url) == {
        "model": "flux-conor-en",
        "encoding": "linear16",
        "sample_rate": "24000",
    }


def test_speed_is_omitted_unless_set():
    assert "speed" not in FluxTTSStream().endpoint()
    assert _params(FluxTTSStream(speed=1.15).endpoint())["speed"] == "1.15"


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------


def test_parses_speech_metadata():
    speech = parse_message(
        {"type": SPEECH_METADATA, "speech_id": "x", "audio_duration_ms": 3200}
    )
    assert speech.type == SPEECH_METADATA
    assert speech.audio_duration_ms == 3200
    assert speech.turn_finished and not speech.is_audio


def test_parses_the_interrupt_split_and_its_nested_metadata():
    speech = parse_message(
        {
            "type": SPEECH_INTERRUPTED,
            "audio_played_ms": 2340,
            "text_spoken": "Sure, I can help you cancel.",
            "text_remaining": " Let me pull up your account.",
            "metadata": {"speech_id": "dg_sp_1", "audio_duration_ms": 2340},
        }
    )
    assert speech.text_spoken == "Sure, I can help you cancel."
    assert speech.text_remaining == " Let me pull up your account."
    assert speech.audio_played_ms == 2340
    # speech_id and duration live under metadata for an interrupted turn.
    assert speech.speech_id == "dg_sp_1"
    assert speech.audio_duration_ms == 2340
    assert speech.turn_finished


def test_parses_an_error_description():
    speech = parse_message({"type": "Error", "code": "BAD", "description": "nope"})
    assert speech.code == "BAD" and speech.description == "nope"


def test_a_flush_acknowledgement_is_not_the_end_of_a_turn():
    # Flushed means the buffer drained; SpeechMetadata means audio is done.
    assert not parse_message({"type": FLUSHED, "speech_id": "x"}).turn_finished


# --------------------------------------------------------------------------
# Protocol
# --------------------------------------------------------------------------


def test_speak_then_flush_runs_a_whole_turn():
    async def scenario():
        async with fake_flux_tts() as (url, recorder):
            stream = FluxTTSStream(base_url=url, api_key="unused-locally")
            async with stream:
                await stream.speak("The time is ")
                await stream.speak("half past four.")
                await stream.flush()
                collected = []
                async for speech in stream.events():
                    collected.append(speech)
                    if speech.type == SPEECH_METADATA:
                        break
                return collected, recorder

    collected, recorder = asyncio.run(asyncio.wait_for(scenario(), 10))

    kinds = [s.type for s in collected]
    # Connected, then one SpeechStarted for the turn, audio, then the close-out.
    assert kinds[0] == "Connected"
    assert kinds.count(SPEECH_STARTED) == 1
    assert AUDIO in kinds
    assert kinds[-2:] == [FLUSHED, SPEECH_METADATA]

    # Streaming two Speak messages appends to one turn; only Flush ends it.
    assert [m["type"] for m in recorder.control] == ["Speak", "Speak", "Flush"]
    assert recorder.control[0]["text"] == "The time is "

    audio = b"".join(s.audio for s in collected if s.is_audio)
    assert len(audio) == 2 * 480


def test_interrupt_sends_the_offset_and_reports_what_was_heard():
    async def scenario():
        async with fake_flux_tts() as (url, recorder):
            stream = FluxTTSStream(base_url=url, api_key="unused-locally")
            async with stream:
                await stream.speak("The time is half past four.")
                await stream.interrupt(playback_offset_ms=2340)
                async for speech in stream.events():
                    if speech.type == SPEECH_INTERRUPTED:
                        return speech, recorder
        raise AssertionError("no SpeechInterrupted")

    speech, recorder = asyncio.run(asyncio.wait_for(scenario(), 10))

    interrupt = recorder.sent("Interrupt")[0]
    # The offset shape is prescribed, and is what unlocks the text split.
    assert interrupt["playback_offset"] == {"type": "time_ms", "value": 2340}
    assert speech.audio_played_ms == 2340
    assert speech.text_spoken == "The time is"
    assert speech.text_remaining == " half past four."


def test_interrupt_without_an_offset_omits_the_split():
    async def scenario():
        async with fake_flux_tts() as (url, recorder):
            stream = FluxTTSStream(base_url=url, api_key="unused-locally")
            async with stream:
                await stream.interrupt()
                return recorder

    recorder = asyncio.run(asyncio.wait_for(scenario(), 10))
    assert recorder.sent("Interrupt")[0] == {"type": "Interrupt"}


def test_configure_and_close_are_sent():
    async def scenario():
        async with fake_flux_tts() as (url, recorder):
            stream = FluxTTSStream(base_url=url, api_key="unused-locally")
            async with stream:
                await stream.configure(speed=1.2)
                await stream.close()
                await asyncio.sleep(0.1)
                return recorder

    recorder = asyncio.run(asyncio.wait_for(scenario(), 10))
    assert recorder.sent("Configure")[0]["speed"] == 1.2
    assert recorder.sent("Close")


def test_sending_before_connecting_is_an_error():
    with pytest.raises(RuntimeError, match="not connected"):
        asyncio.run(FluxTTSStream().speak("hi"))
