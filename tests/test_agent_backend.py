"""The Deepgram Voice Agent backend: settings, events, and skill dispatch.

The agent socket is a local fake, so the whole exchange — Settings up,
conversation and audio down, function calls dispatched through the real
registry and answered — runs with no key and no network.
"""

from __future__ import annotations

import asyncio

import pytest

from jarvis.config.settings import Settings
from jarvis.core.assistant import Assistant
from jarvis.voice.backends.base import (
    AGENT_AUDIO,
    AGENT_TEXT,
    BARGE_IN,
    ERROR,
    TOOL,
    TURN_END,
    USER_TEXT,
)

pytest.importorskip("websockets", reason="needs the voice extra")
from jarvis.voice.backends.agent import DeepgramAgentBackend  # noqa: E402
from tests.ws_fakes import fake_agent, next_event, wait_until  # noqa: E402


def _assistant(tmp_path):
    settings = Settings()
    settings.data_dir = tmp_path
    settings.llm.provider = "fake"
    return Assistant.create(settings=settings)


def _backend(tmp_path, url="wss://unused", **kw):
    assistant = _assistant(tmp_path)
    return DeepgramAgentBackend(
        assistant,
        assistant.new_session("voice"),
        base_url=url,
        api_key="unused-locally",
        **kw,
    )


async def _mic(frames: int = 1, size: int = 2560):
    for _ in range(frames):
        yield b"\x00\x01" * (size // 2)
    await asyncio.sleep(3600)


# --------------------------------------------------------------------------
# Settings — pure, no socket
# --------------------------------------------------------------------------


def test_settings_describe_flux_ears_and_voice_and_a_swappable_brain(tmp_path):
    settings = _backend(tmp_path).build_settings()

    assert settings["type"] == "Settings"
    assert settings["audio"]["input"] == {"encoding": "linear16", "sample_rate": 16000}
    assert settings["audio"]["output"] == {
        "encoding": "linear16",
        "sample_rate": 24000,
        "container": "none",
    }
    agent = settings["agent"]
    assert agent["listen"]["provider"] == {
        "type": "deepgram", "model": "flux-general-en", "version": "v2",
    }
    assert agent["speak"]["provider"] == {
        "type": "deepgram", "model": "flux-colin-en", "version": "v2",
    }
    # The brain stays ours: Deepgram calls Anthropic, it does not replace it.
    assert agent["think"]["provider"] == {
        "type": "anthropic", "model": "claude-sonnet-4-5",
    }
    assert "Jarvis" in agent["think"]["prompt"]


def test_every_enabled_skill_is_offered_as_a_function(tmp_path):
    backend = _backend(tmp_path)
    names = {f["name"] for f in backend.functions()}
    assert names == {spec.name for spec in backend.assistant.registry.tool_specs()}
    get_time = next(f for f in backend.functions() if f["name"] == "get_time")
    assert get_time["description"]
    assert get_time["parameters"]["type"] == "object"


def test_only_irreversible_skills_are_deferred_until_the_turn_is_confirmed(tmp_path):
    """The safety property: function calls dispatch before the turn is confirmed.

    Agent audio is held until speech-to-text confirms the user finished, but
    function calls are not — that early dispatch is where the latency win
    comes from. So anything that cannot be undone must carry
    ``defer_until_eot``, or a half-heard sentence could send mail or shut the
    machine down.
    """
    backend = _backend(tmp_path)
    deferred = {f["name"] for f in backend.functions() if f.get("defer_until_eot")}
    prompt = {f["name"] for f in backend.functions() if not f.get("defer_until_eot")}

    assert deferred == backend.assistant.registry.mutating()
    assert {"shutdown_computer", "restart_computer", "logout"} <= deferred
    # Read-only lookups must stay eager, or every turn pays the latency.
    assert {"get_time", "get_date", "list_notes"} <= prompt


def test_a_greeting_is_only_sent_when_configured(tmp_path):
    assert "greeting" not in _backend(tmp_path).build_settings()["agent"]
    spoken = _backend(tmp_path, greeting="Good evening.").build_settings()
    assert spoken["agent"]["greeting"] == "Good evening."


# --------------------------------------------------------------------------
# Live exchange against the fake socket
# --------------------------------------------------------------------------


def test_settings_are_sent_before_anything_else(tmp_path):
    async def scenario():
        async with fake_agent() as (url, recorder, push):
            backend = _backend(tmp_path, url)
            stream = backend.converse(_mic())
            await push({"type": "ConversationText", "role": "user", "content": "hi"})
            await next_event(stream, USER_TEXT)
            await stream.aclose()
            return recorder

    recorder = asyncio.run(asyncio.wait_for(scenario(), 15))
    assert recorder.control[0]["type"] == "Settings"


def test_conversation_audio_and_barge_in_become_events(tmp_path):
    async def scenario():
        async with fake_agent() as (url, recorder, push):
            backend = _backend(tmp_path, url)
            stream = backend.converse(_mic())
            await push({"type": "ConversationText", "role": "user", "content": "what time is it"})
            await push({"type": "ConversationText", "role": "assistant", "content": "Half four."})
            await push(b"\x01\x02\x03\x04")
            await push({"type": "UserStartedSpeaking"})
            await push({"type": "LatencyReport", "stt_latency": "0.21", "total_latency": "0.84"})
            await push({"type": "AgentAudioDone"})
            end, seen = await next_event(stream, TURN_END)
            await stream.aclose()
            return end, seen

    end, seen = asyncio.run(asyncio.wait_for(scenario(), 15))

    by_kind = {e.kind: e for e in seen}
    assert by_kind[USER_TEXT].text == "what time is it"
    assert by_kind[AGENT_TEXT].text == "Half four."
    assert by_kind[AGENT_AUDIO].audio == b"\x01\x02\x03\x04"
    assert BARGE_IN in by_kind
    # The latency breakdown is passed through whole, so new fields need no code.
    assert end.meta["latency"] == {"stt_latency": "0.21", "total_latency": "0.84"}


def test_a_client_side_function_runs_here_and_is_answered(tmp_path):
    async def scenario():
        async with fake_agent() as (url, recorder, push):
            backend = _backend(tmp_path, url)
            stream = backend.converse(_mic())
            await push(
                {
                    "type": "FunctionCallRequest",
                    "functions": [
                        {
                            "id": "fc_1",
                            "name": "get_time",
                            "arguments": "{}",
                            "client_side": True,
                        }
                    ],
                }
            )
            tool, _ = await next_event(stream, TOOL)
            await wait_until(lambda: bool(recorder.sent("FunctionCallResponse")))
            await stream.aclose()
            return tool, recorder

    tool, recorder = asyncio.run(asyncio.wait_for(scenario(), 15))

    assert tool.text == "get_time"
    reply = recorder.sent("FunctionCallResponse")[0]
    assert reply["id"] == "fc_1"
    assert reply["name"] == "get_time"
    # The real skill ran, through the same registry every other face uses.
    assert reply["content"] == tool.meta["result"]
    assert reply["content"]


def test_a_server_side_function_is_left_to_deepgram(tmp_path):
    async def scenario():
        async with fake_agent() as (url, recorder, push):
            backend = _backend(tmp_path, url)
            stream = backend.converse(_mic())
            await push(
                {
                    "type": "FunctionCallRequest",
                    "functions": [
                        {"id": "fc_2", "name": "end_call", "client_side": False}
                    ],
                }
            )
            await push({"type": "ConversationText", "role": "user", "content": "ok"})
            await next_event(stream, USER_TEXT)
            await stream.aclose()
            return recorder

    recorder = asyncio.run(asyncio.wait_for(scenario(), 15))
    assert recorder.sent("FunctionCallResponse") == []


def test_a_cancelled_call_is_dropped_without_a_reply(tmp_path):
    """The user resumed speaking, so the call is void and a late reply is dropped."""

    async def scenario():
        async with fake_agent() as (url, recorder, push):
            backend = _backend(tmp_path, url)
            stream = backend.converse(_mic())
            await push({"type": "FunctionCallCancelled", "functions": [{"id": "fc_3"}]})
            await push(
                {
                    "type": "FunctionCallRequest",
                    "functions": [
                        {
                            "id": "fc_3",
                            "name": "get_time",
                            "arguments": "{}",
                            "client_side": True,
                        }
                    ],
                }
            )
            await push({"type": "ConversationText", "role": "user", "content": "ok"})
            await next_event(stream, USER_TEXT)
            await stream.aclose()
            return recorder

    recorder = asyncio.run(asyncio.wait_for(scenario(), 15))
    assert recorder.sent("FunctionCallResponse") == []


def test_malformed_function_arguments_do_not_break_the_call(tmp_path):
    async def scenario():
        async with fake_agent() as (url, recorder, push):
            backend = _backend(tmp_path, url)
            stream = backend.converse(_mic())
            await push(
                {
                    "type": "FunctionCallRequest",
                    "functions": [
                        {
                            "id": "fc_4",
                            "name": "get_time",
                            "arguments": "not json at all",
                            "client_side": True,
                        }
                    ],
                }
            )
            tool, _ = await next_event(stream, TOOL)
            await wait_until(lambda: bool(recorder.sent("FunctionCallResponse")))
            await stream.aclose()
            return tool

    tool = asyncio.run(asyncio.wait_for(scenario(), 15))
    assert tool.text == "get_time"  # fell back to empty arguments


def test_an_error_from_the_agent_surfaces(tmp_path):
    async def scenario():
        async with fake_agent() as (url, recorder, push):
            backend = _backend(tmp_path, url)
            stream = backend.converse(_mic())
            await push(
                {"type": "Error", "code": "INVALID_SETTINGS", "description": "bad think model"}
            )
            event, _ = await next_event(stream, ERROR)
            await stream.aclose()
            return event

    event = asyncio.run(asyncio.wait_for(scenario(), 15))
    assert event.text == "bad think model"
    assert event.meta["fatal"] is True
