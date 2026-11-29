"""The composable backend: Flux STT -> our Router -> Flux TTS, with barge-in.

Both Deepgram sockets are local fakes, so a whole spoken turn — transcript in,
skill dispatched, reply synthesised, audio out — is exercised end to end with
no key, no network and no microphone.
"""

from __future__ import annotations

import asyncio

import pytest

from jarvis.config.settings import Settings
from jarvis.core.assistant import Assistant
from jarvis.llm.base import LLMResult, ToolCall
from jarvis.llm.fake_provider import ScriptedLLMProvider
from jarvis.voice.backends.base import (
    AGENT_AUDIO,
    AGENT_TEXT,
    BARGE_IN,
    TOOL,
    TURN_END,
    USER_TEXT,
)

pytest.importorskip("websockets", reason="needs the voice extra")
from jarvis.voice.backends.composable import ComposableBackend  # noqa: E402
from jarvis.voice.stt.flux_stream import FluxSTTStream  # noqa: E402
from jarvis.voice.tts.flux_stream import FluxTTSStream  # noqa: E402
from tests.ws_fakes import fake_flux_stt, fake_flux_tts, next_event, turn  # noqa: E402


def _assistant(tmp_path, results):
    settings = Settings()
    settings.data_dir = tmp_path
    settings.llm.provider = "fake"
    assistant = Assistant.create(settings=settings)
    assistant.router.llm = ScriptedLLMProvider(results)
    return assistant


async def _mic(frames: int, size: int):
    """Yield some audio, then stay open so the socket is not closed early."""
    for _ in range(frames):
        yield b"\x00\x01" * (size // 2)
    await asyncio.sleep(3600)


def _backend(tmp_path, stt_url, tts_url, results):
    assistant = _assistant(tmp_path, results)
    return ComposableBackend(
        assistant,
        assistant.new_session("voice"),
        stt=FluxSTTStream(base_url=stt_url, api_key="unused-locally"),
        tts=FluxTTSStream(base_url=tts_url, api_key="unused-locally"),
    )


_ANSWERS = [
    LLMResult(tool_calls=[ToolCall(id="1", name="get_time", arguments={})]),
    LLMResult(text="It is half past four."),
]


def test_a_spoken_turn_runs_through_the_router_and_comes_back_as_audio(tmp_path):
    async def scenario():
        async with fake_flux_stt() as (stt_url, stt_rec, push):
            async with fake_flux_tts() as (tts_url, tts_rec):
                backend = _backend(tmp_path, stt_url, tts_url, _ANSWERS)
                stream = backend.converse(_mic(3, backend.frame_bytes))
                await push(turn("StartOfTurn", "what time"))
                await push(turn("EndOfTurn", "what time is it", trigger="model"))
                end, seen = await next_event(stream, TURN_END)
                await stream.aclose()
                return end, seen, stt_rec, tts_rec

    end, seen, stt_rec, tts_rec = asyncio.run(asyncio.wait_for(scenario(), 15))

    by_kind = {e.kind: e for e in seen}
    assert by_kind[USER_TEXT].text == "what time is it"
    # The skill ran here, through the same registry every other face uses.
    assert by_kind[TOOL].text == "get_time"
    assert by_kind[AGENT_TEXT].text == "It is half past four."
    assert by_kind[AGENT_AUDIO].audio
    assert end.meta["interrupted"] is False

    # Microphone audio really reached Flux STT.
    assert stt_rec.audio_bytes == 3 * 2560

    # One Speak then one Flush: only Flush ends a turn. The trailing space
    # keeps consecutive generations from running together.
    assert [m["type"] for m in tts_rec.control] == ["Speak", "Flush"]
    assert tts_rec.control[0]["text"] == "It is half past four. "


def test_speaking_over_the_agent_interrupts_it_and_reports_what_was_heard(tmp_path):
    gate = asyncio.Event()  # hold the turn open so it is still "speaking"

    async def scenario():
        async with fake_flux_stt() as (stt_url, stt_rec, push):
            async with fake_flux_tts(flush_gate=gate) as (tts_url, tts_rec):
                backend = _backend(tmp_path, stt_url, tts_url, _ANSWERS)
                stream = backend.converse(_mic(2, backend.frame_bytes))
                await push(turn("StartOfTurn", "what time"))
                await push(turn("EndOfTurn", "what time is it", trigger="model"))
                await next_event(stream, AGENT_AUDIO)

                # The user cuts in while audio is still playing.
                await push(turn("StartOfTurn", "actually never mind"))
                barge, _ = await next_event(stream, BARGE_IN)
                end, _ = await next_event(stream, TURN_END)
                await stream.aclose()
                return barge, end, tts_rec

    barge, end, tts_rec = asyncio.run(asyncio.wait_for(scenario(), 15))

    assert barge.kind == BARGE_IN
    # StartOfTurn drove the interrupt, and the offset was supplied — which is
    # what makes Deepgram report the split.
    interrupt = tts_rec.sent("Interrupt")[0]
    assert interrupt["playback_offset"]["type"] == "time_ms"
    assert interrupt["playback_offset"]["value"] > 0

    assert end.meta["interrupted"] is True
    assert end.meta["text_spoken"] == "The time is"
    assert end.meta["text_remaining"] == " half past four."
    gate.set()


def test_an_empty_final_transcript_is_not_a_turn(tmp_path):
    """EndOfTurn with nothing said must not wake the brain."""

    async def scenario():
        async with fake_flux_stt() as (stt_url, stt_rec, push):
            async with fake_flux_tts() as (tts_url, tts_rec):
                backend = _backend(tmp_path, stt_url, tts_url, _ANSWERS)
                stream = backend.converse(_mic(1, backend.frame_bytes))
                await push(turn("EndOfTurn", "", trigger="timeout"))
                await push(turn("Update", ""))
                await asyncio.sleep(0.4)
                await stream.aclose()
                return tts_rec

    tts_rec = asyncio.run(asyncio.wait_for(scenario(), 15))
    assert tts_rec.control == []  # nothing was spoken
