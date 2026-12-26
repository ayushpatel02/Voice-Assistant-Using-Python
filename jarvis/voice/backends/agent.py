"""Deepgram's Voice Agent API: one socket runs listen, think and speak.

``wss://agent.deepgram.com/v1/agent/converse`` carries the whole conversation.
Deepgram owns turn-taking, barge-in, backchannelling and the model loop; this
backend's job is to describe the assistant to it and to run the skills it asks
for.

The trade against :mod:`~jarvis.voice.backends.composable` is deliberate and
worth stating: here the *conversation* lives on Deepgram's side, so the voice
face no longer shares :class:`~jarvis.core.router.Router` or the session's
memory with the CLI, web and bot faces. What it keeps is the thing that makes
this assistant itself — the skills, which are declared as client-side
functions and executed here through the same registry every other face uses.

Irreversible skills are declared with ``defer_until_eot``. Deepgram dispatches
function calls *before* speech-to-text confirms the user finished speaking,
because that early dispatch is where much of the latency win comes from; agent
*audio* is held until confirmation but function calls are not. Without the
flag, a half-heard sentence could send mail or shut the machine down.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from typing import Any

from ...core.assistant import Assistant
from ...core.session import Session
from .base import (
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

_DEFAULT_URL = "wss://agent.deepgram.com/v1/agent/converse"
_DONE = object()


class DeepgramAgentBackend(VoiceBackend):
    """Hands the conversation to Deepgram, keeps the skills here."""

    def __init__(
        self,
        assistant: Assistant,
        session: Session,
        *,
        listen_model: str = "flux-general-en",
        think_provider: str = "anthropic",
        think_model: str = "claude-sonnet-4-5",
        voice: str = "flux-colin-en",
        greeting: str = "",
        input_sample_rate: int = 16000,
        output_sample_rate: int = 24000,
        base_url: str = _DEFAULT_URL,
        api_key: str | None = None,
    ) -> None:
        self.assistant = assistant
        self.session = session
        self.listen_model = listen_model
        self.think_provider = think_provider
        self.think_model = think_model
        self.voice = voice
        self.greeting = greeting
        self.input_sample_rate = input_sample_rate
        self.output_sample_rate = output_sample_rate
        self.base_url = base_url
        self.api_key = api_key
        self._cancelled: set[str] = set()
        self._latency: dict[str, Any] = {}

    # ------------------------------------------------------------------
    # Settings — pure, so it can be asserted on without a socket
    # ------------------------------------------------------------------

    def functions(self) -> list[dict[str, Any]]:
        """Describe every enabled skill as a client-side function."""
        mutating = self.assistant.registry.mutating()
        described: list[dict[str, Any]] = []
        for spec in self.assistant.registry.tool_specs():
            entry: dict[str, Any] = {
                "name": spec.name,
                "description": spec.description,
                "parameters": spec.parameters,
            }
            if spec.name in mutating:
                entry["defer_until_eot"] = True
            described.append(entry)
        return described

    def build_settings(self) -> dict[str, Any]:
        """The ``Settings`` message sent once, before any audio."""
        settings: dict[str, Any] = {
            "type": "Settings",
            "audio": {
                "input": {
                    "encoding": "linear16",
                    "sample_rate": self.input_sample_rate,
                },
                "output": {
                    "encoding": "linear16",
                    "sample_rate": self.output_sample_rate,
                    "container": "none",
                },
            },
            "agent": {
                "listen": {
                    "provider": {
                        "type": "deepgram",
                        "model": self.listen_model,
                        "version": "v2",
                    }
                },
                "think": {
                    "provider": {
                        "type": self.think_provider,
                        "model": self.think_model,
                    },
                    "prompt": self.assistant.settings.assistant.persona,
                    "functions": self.functions(),
                },
                "speak": {
                    "provider": {
                        "type": "deepgram",
                        "model": self.voice,
                        "version": "v2",
                    }
                },
            },
        }
        if self.greeting:
            settings["agent"]["greeting"] = self.greeting
        return settings

    # ------------------------------------------------------------------
    # Conversation
    # ------------------------------------------------------------------

    async def converse(self, mic: AsyncIterator[bytes]) -> AsyncIterator[VoiceEvent]:
        import asyncio

        import websockets

        key = self.api_key or self.assistant.settings.secret("DEEPGRAM_API_KEY")
        headers = {"Authorization": f"Token {key}"} if key else {}
        events: asyncio.Queue[Any] = asyncio.Queue()

        async with websockets.connect(
            self.base_url, additional_headers=headers, max_size=None
        ) as ws:
            await ws.send(json.dumps(self.build_settings()))
            tasks = [
                asyncio.create_task(self._pump_microphone(ws, mic, events)),
                asyncio.create_task(self._handle_messages(ws, events)),
            ]
            finished = 0
            try:
                while finished < len(tasks):
                    item = await events.get()
                    if item is _DONE:
                        finished += 1
                        continue
                    yield item
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    async def _pump_microphone(
        self, ws: Any, mic: AsyncIterator[bytes], events: Any
    ) -> None:
        """Microphone frames go up as raw binary ``Media``."""
        try:
            async for frame in mic:
                await ws.send(frame)
        finally:
            await events.put(_DONE)

    async def _handle_messages(self, ws: Any, events: Any) -> None:
        try:
            async for message in ws:
                if isinstance(message, bytes):
                    await events.put(VoiceEvent(kind=AGENT_AUDIO, audio=message))
                    continue
                await self._handle_one(json.loads(message), ws, events)
        finally:
            await events.put(_DONE)

    async def _handle_one(self, payload: dict[str, Any], ws: Any, events: Any) -> None:
        kind = payload.get("type")

        if kind == "ConversationText":
            role = payload.get("role")
            content = payload.get("content") or ""
            if content:
                await events.put(
                    VoiceEvent(
                        kind=USER_TEXT if role == "user" else AGENT_TEXT, text=content
                    )
                )

        elif kind == "UserStartedSpeaking":
            # Deepgram has already stopped its own audio; drop what is queued.
            await events.put(VoiceEvent(kind=BARGE_IN))

        elif kind == "LatencyReport":
            # Passed through whole rather than field by field, so a new
            # measurement from Deepgram arrives without a code change.
            self._latency = {k: v for k, v in payload.items() if k != "type"}

        elif kind == "AgentAudioDone":
            await events.put(VoiceEvent(kind=TURN_END, meta={"latency": self._latency}))
            self._latency = {}

        elif kind == "FunctionCallCancelled":
            for function in payload.get("functions") or []:
                call_id = function.get("id")
                if call_id:
                    self._cancelled.add(call_id)

        elif kind == "FunctionCallRequest":
            for function in payload.get("functions") or []:
                await self._run_function(function, ws, events)

        elif kind in ("Error", "Warning"):
            await events.put(
                VoiceEvent(
                    kind=ERROR,
                    text=payload.get("description")
                    or payload.get("message")
                    or str(payload.get("code") or kind),
                    meta={"fatal": kind == "Error"},
                )
            )

    async def _run_function(
        self, function: dict[str, Any], ws: Any, events: Any
    ) -> None:
        """Execute one requested skill and report its result back."""
        if not function.get("client_side"):
            return  # Deepgram handles its own built-ins

        call_id = function.get("id") or ""
        name = function.get("name") or ""
        if call_id in self._cancelled:
            # The turn resumed; the call is void and a late reply is dropped.
            self._cancelled.discard(call_id)
            return

        try:
            arguments = json.loads(function.get("arguments") or "{}")
        except ValueError:
            arguments = {}
        if not isinstance(arguments, dict):
            arguments = {}

        result = await self.assistant.adispatch_tool(name, arguments, self.session)

        # The user may have resumed speaking while the skill ran.
        if call_id in self._cancelled:
            self._cancelled.discard(call_id)
            return

        await events.put(VoiceEvent(kind=TOOL, text=name, meta={"result": result}))
        await ws.send(
            json.dumps(
                {
                    "type": "FunctionCallResponse",
                    "id": call_id,
                    "name": name,
                    "content": result,
                }
            )
        )
