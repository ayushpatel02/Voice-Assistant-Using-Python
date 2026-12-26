"""Flux STT streaming client: parsing offline, protocol against a local server.

The protocol tests run a real WebSocket server on localhost, so framing,
control messages and the turn lifecycle are genuinely exercised without a
Deepgram key, network access or a microphone. Async tests use ``asyncio.run``
rather than a pytest plugin so the suite needs nothing beyond pytest.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import urllib.parse

import pytest

from jarvis.voice.stt.flux_stream import (
    EAGER_END_OF_TURN,
    END_OF_TURN,
    START_OF_TURN,
    TURN_RESUMED,
    UPDATE,
    FluxSTTStream,
    parse_event,
)

websockets = pytest.importorskip("websockets", reason="needs the voice extra")


# --------------------------------------------------------------------------
# URL construction
# --------------------------------------------------------------------------


def _params(url: str) -> dict[str, str]:
    return dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))


def test_endpoint_uses_v2_and_required_audio_params():
    url = FluxSTTStream().endpoint()
    # Flux is not served on /v1/listen.
    assert url.startswith("wss://api.deepgram.com/v2/listen?")
    assert _params(url) == {
        "model": "flux-general-en",
        "encoding": "linear16",
        "sample_rate": "16000",
    }


def test_endpoint_omits_turn_params_that_were_not_set():
    """eager_eot_threshold must be absent unless asked for.

    Its mere presence enables EagerEndOfTurn/TurnResumed and, per Deepgram,
    can raise LLM calls by 50-70% through speculative replies.
    """
    assert "eager_eot_threshold" not in FluxSTTStream().endpoint()
    assert "eot_threshold" not in FluxSTTStream().endpoint()
    assert "eot_timeout_ms" not in FluxSTTStream().endpoint()


def test_endpoint_includes_turn_params_when_set():
    url = FluxSTTStream(
        eot_threshold=0.8, eager_eot_threshold=0.5, eot_timeout_ms=3000
    ).endpoint()
    params = _params(url)
    assert params["eot_threshold"] == "0.8"
    assert params["eager_eot_threshold"] == "0.5"
    assert params["eot_timeout_ms"] == "3000"


@pytest.mark.parametrize(
    "rate,expected", [(16000, 2560), (24000, 3840), (48000, 7680)]
)
def test_frame_bytes_is_one_80ms_chunk(rate, expected):
    assert FluxSTTStream(sample_rate=rate).frame_bytes == expected


# --------------------------------------------------------------------------
# Event parsing
# --------------------------------------------------------------------------


def test_parse_event_reads_a_turn():
    turn = parse_event(
        {
            "type": "TurnInfo",
            "event": END_OF_TURN,
            "turn_index": 2,
            "transcript": " set a timer  ",
            "end_of_turn_confidence": 0.7,
            "trigger": "model",
        }
    )
    assert turn is not None
    assert turn.event == END_OF_TURN
    assert turn.transcript == "set a timer"
    assert turn.turn_index == 2
    assert turn.confidence == 0.7
    assert turn.trigger == "model"
    assert turn.ended and not turn.started


def test_parse_event_accepts_messages_without_a_type_field():
    # The state-machine docs present turn events with only "event".
    turn = parse_event({"event": START_OF_TURN, "transcript": "Hi I"})
    assert turn is not None and turn.started


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "Connected"},
        {"type": "TurnInfo", "event": "SomethingNew"},
        {"type": "Warning", "event": UPDATE},
        {"event": "Nonsense"},
        {},
    ],
)
def test_parse_event_skips_anything_that_is_not_a_turn(payload):
    assert parse_event(payload) is None


def test_parse_event_tolerates_missing_optional_fields():
    turn = parse_event({"event": UPDATE})
    assert turn is not None
    assert turn.transcript == "" and turn.turn_index == 0
    assert turn.confidence == 0.0 and turn.trigger == ""


# --------------------------------------------------------------------------
# Protocol, against a real local WebSocket server
# --------------------------------------------------------------------------


@contextlib.asynccontextmanager
async def fake_flux(script: list[dict]):
    """Serve a scripted Flux conversation on localhost.

    The handler greets with ``Connected``, counts the audio it receives, and
    replays ``script`` once the client sends any control message, then closes.
    """
    seen: dict = {"audio_bytes": 0, "control": []}

    async def handler(ws):
        await ws.send(json.dumps({"type": "Connected"}))
        async for message in ws:
            if isinstance(message, bytes):
                seen["audio_bytes"] += len(message)
                continue
            seen["control"].append(json.loads(message))
            for event in script:
                await ws.send(json.dumps(event))
            return

    async with websockets.serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        yield f"ws://127.0.0.1:{port}", seen


def test_streams_audio_and_reads_the_whole_turn_lifecycle():
    script = [
        {"type": "TurnInfo", "event": UPDATE, "transcript": ""},
        {"type": "TurnInfo", "event": START_OF_TURN, "transcript": "Hi I"},
        {"type": "TurnInfo", "event": EAGER_END_OF_TURN,
         "transcript": "Hi I need a timer.", "end_of_turn_confidence": 0.3},
        {"type": "TurnInfo", "event": TURN_RESUMED,
         "transcript": "Hi I need a timer please"},
        {"type": "TurnInfo", "event": END_OF_TURN,
         "transcript": "Hi I need a timer please.", "trigger": "model",
         "end_of_turn_confidence": 0.7},
    ]

    async def scenario():
        async with fake_flux(script) as (url, seen):
            stream = FluxSTTStream(base_url=url, api_key="unused-locally")
            async with stream:
                for _ in range(4):
                    await stream.send_audio(b"\x00\x01" * (stream.frame_bytes // 2))
                await stream.close_stream()
                return [t async for t in stream.turns()], seen

    turns, seen = asyncio.run(scenario())

    # The Connected handshake is not a turn and must not surface.
    assert [t.event for t in turns] == [
        UPDATE, START_OF_TURN, EAGER_END_OF_TURN, TURN_RESUMED, END_OF_TURN
    ]
    assert seen["audio_bytes"] == 4 * 2560
    assert seen["control"] == [{"type": "CloseStream"}]

    # StartOfTurn is the barge-in signal and carries a non-empty transcript.
    start = next(t for t in turns if t.started)
    assert start.transcript == "Hi I"
    # TurnResumed means: throw away any draft reply built from EagerEndOfTurn.
    assert turns[3].event == TURN_RESUMED
    assert turns[-1].ended and turns[-1].trigger == "model"


def test_force_end_turn_sends_the_control_message():
    async def scenario():
        async with fake_flux([{"event": END_OF_TURN, "trigger": "manual"}]) as (url, seen):
            stream = FluxSTTStream(base_url=url, api_key="unused-locally")
            async with stream:
                await stream.force_end_turn()
                return [t async for t in stream.turns()], seen

    turns, seen = asyncio.run(scenario())
    assert seen["control"] == [{"type": "ForceEndTurn"}]
    assert turns[0].ended and turns[0].trigger == "manual"


def test_sending_before_connecting_is_an_error():
    with pytest.raises(RuntimeError, match="not connected"):
        asyncio.run(FluxSTTStream().send_audio(b"\x00\x00"))
