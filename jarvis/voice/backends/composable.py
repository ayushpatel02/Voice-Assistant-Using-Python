"""Flux STT -> this package's Router -> Flux TTS, with barge-in.

The conversation loop stays here, so the voice face shares one brain, one
skill registry and one session memory with the CLI, web and bot faces. What is
bought from Deepgram is the hard part — Flux's model-integrated end-of-turn
detection — rather than the orchestration.

Three things run at once: microphone frames go up to Flux STT, turn events
come back down, and Flux TTS audio streams out. A ``StartOfTurn`` arriving
while the agent is still speaking is a barge-in: playback stops locally at
once, then ``Interrupt`` reconciles what the user actually heard. That
reconciliation is reported on the ``turn_end`` event as ``text_spoken`` and
``text_remaining``, so a caller can correct the session's memory instead of
letting the assistant believe it said a sentence nobody heard.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

from ...core.assistant import Assistant
from ...core.session import Session
from ..stt.flux_stream import FluxSTTStream
from ..tts.flux_stream import ERROR as TTS_ERROR
from ..tts.flux_stream import SPEECH_INTERRUPTED, SPEECH_METADATA, FluxTTSStream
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

#: Sentinel pushed onto the queue when a producer is finished.
_DONE = object()


class ComposableBackend(VoiceBackend):
    """Runs the conversation here, using Deepgram only for ears and voice."""

    def __init__(
        self,
        assistant: Assistant,
        session: Session,
        *,
        stt: FluxSTTStream | None = None,
        tts: FluxTTSStream | None = None,
    ) -> None:
        self.assistant = assistant
        self.session = session
        self.stt = stt or FluxSTTStream()
        self.tts = tts or FluxTTSStream()
        self.input_sample_rate = self.stt.sample_rate
        self.output_sample_rate = self.tts.sample_rate
        #: True while the agent has audio in flight.
        self._speaking = False
        #: Audio played since the session began, which is the frame of
        #: reference Flux TTS requires for an interrupt offset.
        self._played_ms = 0

    def _audio_ms(self, byte_count: int) -> int:
        """Duration of 16-bit mono PCM, in milliseconds."""
        return int(byte_count / 2 / self.output_sample_rate * 1000)

    async def converse(self, mic: AsyncIterator[bytes]) -> AsyncIterator[VoiceEvent]:
        import asyncio

        events: asyncio.Queue[Any] = asyncio.Queue()

        async with self.stt, self.tts:
            tasks = [
                asyncio.create_task(self._pump_microphone(mic, events)),
                asyncio.create_task(self._handle_turns(events)),
                asyncio.create_task(self._handle_speech(events)),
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
        self, mic: AsyncIterator[bytes], events: "Any"
    ) -> None:
        """Forward microphone frames to Flux, then say we are done talking."""
        try:
            async for frame in mic:
                await self.stt.send_audio(frame)
            await self.stt.close_stream()
        finally:
            await events.put(_DONE)

    async def _handle_turns(self, events: "Any") -> None:
        """React to Flux STT: barge in, or think and speak."""
        try:
            async for turn in self.stt.turns():
                if turn.started and self._speaking:
                    # Stop playback first; the round trip is for context only.
                    self._speaking = False
                    await events.put(VoiceEvent(kind=BARGE_IN))
                    await self.tts.interrupt(self._played_ms)
                    continue

                if not (turn.ended and turn.transcript):
                    continue

                await events.put(VoiceEvent(kind=USER_TEXT, text=turn.transcript))
                response = await self.assistant.ahandle(turn.transcript, self.session)
                for name in response.meta.get("tools_used", []):
                    await events.put(VoiceEvent(kind=TOOL, text=name))
                await events.put(VoiceEvent(kind=AGENT_TEXT, text=response.text))

                self._speaking = True
                # Flux inserts no whitespace between Speak messages, so a
                # trailing space keeps successive turns from running together.
                await self.tts.speak(response.for_speech + " ")
                await self.tts.flush()
        finally:
            await events.put(_DONE)

    async def _handle_speech(self, events: "Any") -> None:
        """Stream Flux TTS audio out and report how each turn ended."""
        try:
            async for speech in self.tts.events():
                if speech.is_audio:
                    if not self._speaking:
                        continue  # in flight when the user barged in; drop it
                    self._played_ms += self._audio_ms(len(speech.audio))
                    await events.put(
                        VoiceEvent(kind=AGENT_AUDIO, audio=speech.audio)
                    )
                elif speech.type == SPEECH_INTERRUPTED:
                    await events.put(
                        VoiceEvent(
                            kind=TURN_END,
                            meta={
                                "interrupted": True,
                                "text_spoken": speech.text_spoken,
                                "text_remaining": speech.text_remaining,
                                "audio_played_ms": speech.audio_played_ms,
                            },
                        )
                    )
                elif speech.type == SPEECH_METADATA:
                    self._speaking = False
                    await events.put(
                        VoiceEvent(
                            kind=TURN_END,
                            meta={
                                "interrupted": False,
                                "audio_duration_ms": speech.audio_duration_ms,
                            },
                        )
                    )
                elif speech.type == TTS_ERROR:
                    await events.put(
                        VoiceEvent(
                            kind=ERROR, text=speech.description or speech.code
                        )
                    )
        finally:
            await events.put(_DONE)
