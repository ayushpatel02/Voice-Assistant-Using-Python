"""The seam between the voice loop and whatever runs the conversation.

Two architectures sit behind this one interface so they can be compared on
real audio:

``composable``
    Flux STT (``wss .../v2/listen``) for transcription and end-of-turn
    detection, this package's own :class:`~jarvis.core.router.Router` for the
    tool-calling loop, and Flux TTS (``wss .../v2/speak``) for speech. One
    shared core keeps serving every face — CLI, web, bot and voice.

``agent``
    Deepgram's Voice Agent API: a single socket that runs listen, think and
    speak, with skills dispatched back here as client-side functions. Less
    code and more conversational polish, but the voice face gets its own
    conversation state on Deepgram's side.

Both are *duplex*: microphone audio streams in while agent audio and
transcript events stream out. That is a different shape from the
one-turn-at-a-time :class:`~jarvis.voice.pipeline.VoicePipeline`, which is why
this is its own interface rather than another STT/TTS provider.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

#: The user's transcribed speech. ``text`` is the transcript.
USER_TEXT = "user_text"
#: What the agent said, as text. ``text`` is the utterance.
AGENT_TEXT = "agent_text"
#: A chunk of agent speech to play. ``audio`` is 16-bit mono PCM.
AGENT_AUDIO = "agent_audio"
#: The user started speaking over the agent; stop playback now.
BARGE_IN = "barge_in"
#: A skill ran. ``text`` is its name; ``meta`` holds arguments and result.
TOOL = "tool"
#: The agent finished a turn. ``meta`` may carry latency figures.
TURN_END = "turn_end"
#: Something failed. ``text`` explains what.
ERROR = "error"


@dataclass
class VoiceEvent:
    """Something that happened during a voice conversation."""

    kind: str
    text: str = ""
    audio: bytes = b""
    meta: dict[str, Any] = field(default_factory=dict)


class VoiceBackend(ABC):
    """A duplex voice conversation."""

    #: Sample rate (Hz) this backend expects microphone frames in.
    input_sample_rate: int = 16000
    #: Sample rate (Hz) of the PCM carried by ``AGENT_AUDIO`` events.
    output_sample_rate: int = 24000

    @abstractmethod
    def converse(self, mic: AsyncIterator[bytes]) -> AsyncIterator[VoiceEvent]:
        """Consume microphone PCM frames; yield events as the turn unfolds.

        Implementations are async generators, so the caller drives the
        conversation by iterating and plays each ``AGENT_AUDIO`` chunk as it
        arrives. ``BARGE_IN`` means abandon whatever is still playing.
        """
        raise NotImplementedError

    @property
    def frame_bytes(self) -> int:
        """Bytes in one 80 ms frame of 16-bit mono input audio.

        Deepgram strongly recommends 80 ms chunks for Flux.
        """
        return int(self.input_sample_rate * 0.08) * 2


class FakeVoiceBackend(VoiceBackend):
    """Replays scripted events and records the audio it was fed."""

    def __init__(self, script: list[VoiceEvent] | None = None) -> None:
        self.script = script or []
        self.audio_seen = 0

    async def converse(self, mic: AsyncIterator[bytes]) -> AsyncIterator[VoiceEvent]:
        async for frame in mic:
            self.audio_seen += len(frame)
        for event in self.script:
            yield event
