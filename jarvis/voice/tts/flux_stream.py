"""Streaming client for Deepgram Flux TTS (``wss://api.deepgram.com/v2/speak``).

Where the batch endpoint renders a block of text and forgets everything,
``/v2/speak`` models a conversation: you stream LLM text into a *turn*, end it
with ``Flush``, and on barge-in send ``Interrupt`` — which answers with exactly
what the user heard (``text_spoken``) and what they did not
(``text_remaining``), so the assistant's own memory can be corrected rather
than repeating itself.

Turn lifecycle::

    Speak… -> SpeechStarted -> <audio frames> -> Flush -> Flushed -> SpeechMetadata
    Speak… -> SpeechStarted -> <audio frames> -> Interrupt -> SpeechInterrupted

Only ``Flush`` ends a turn. The server places sentence and clause boundaries
itself, so tokens can be forwarded as they arrive with no chunking — but it
inserts no whitespace between ``Speak`` messages, so separate generations need
a space between them or the words run together.

Flux TTS is served only on ``/v2/speak``; ``/v1/speak`` does not serve these
voices.
"""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from ...config.settings import Settings

_DEFAULT_URL = "wss://api.deepgram.com/v2/speak"

#: Synthetic type for a binary audio frame, which carries no JSON envelope.
AUDIO = "Audio"
CONNECTED = "Connected"
SPEECH_STARTED = "SpeechStarted"
SPEECH_METADATA = "SpeechMetadata"
SPEECH_INTERRUPTED = "SpeechInterrupted"
FLUSHED = "Flushed"
SESSION_METADATA = "SessionMetadata"
WARNING = "Warning"
ERROR = "Error"


@dataclass(frozen=True)
class FluxSpeech:
    """One message from Flux TTS, or one frame of audio."""

    type: str
    audio: bytes = b""
    speech_id: str = ""
    #: ``SpeechInterrupted`` only, and only when an offset was supplied.
    text_spoken: str = ""
    text_remaining: str = ""
    audio_played_ms: int = 0
    audio_duration_ms: int = 0
    #: ``Warning``/``Error`` only.
    code: str = ""
    description: str = ""

    @property
    def is_audio(self) -> bool:
        return self.type == AUDIO

    @property
    def turn_finished(self) -> bool:
        """True once no more audio is coming for the turn."""
        return self.type in (SPEECH_METADATA, SPEECH_INTERRUPTED)


def parse_message(payload: dict[str, Any]) -> FluxSpeech:
    """Convert one server JSON message into a :class:`FluxSpeech`."""
    kind = payload.get("type") or ""
    metadata = payload.get("metadata") or {}
    return FluxSpeech(
        type=kind,
        speech_id=payload.get("speech_id") or metadata.get("speech_id") or "",
        text_spoken=payload.get("text_spoken") or "",
        text_remaining=payload.get("text_remaining") or "",
        audio_played_ms=int(payload.get("audio_played_ms") or 0),
        audio_duration_ms=int(
            payload.get("audio_duration_ms") or metadata.get("audio_duration_ms") or 0
        ),
        code=payload.get("code") or "",
        description=payload.get("description") or payload.get("message") or "",
    )


class FluxTTSStream:
    """An open Flux TTS turn stream. Use as an async context manager."""

    def __init__(
        self,
        *,
        voice: str = "flux-conor-en",
        sample_rate: int = 24000,
        speed: float | None = None,
        base_url: str = _DEFAULT_URL,
        api_key: str | None = None,
    ) -> None:
        self.voice = voice
        self.sample_rate = sample_rate
        self.speed = speed
        self.base_url = base_url
        self.api_key = api_key
        self._ws: Any = None

    def endpoint(self) -> str:
        params: dict[str, Any] = {
            "model": self.voice,
            "encoding": "linear16",
            "sample_rate": self.sample_rate,
        }
        if self.speed is not None:
            params["speed"] = self.speed
        return f"{self.base_url}?{urllib.parse.urlencode(params)}"

    async def __aenter__(self) -> "FluxTTSStream":
        import websockets

        key = self.api_key or Settings.secret("DEEPGRAM_API_KEY")
        headers = {"Authorization": f"Token {key}"} if key else {}
        self._ws = await websockets.connect(
            self.endpoint(), additional_headers=headers, max_size=None
        )
        return self

    async def __aexit__(self, *exc: object) -> bool:
        if self._ws is not None:
            await self._ws.close()
            self._ws = None
        return False

    def _socket(self) -> Any:
        if self._ws is None:
            raise RuntimeError("FluxTTSStream is not connected; use it as a context manager")
        return self._ws

    async def speak(self, text: str) -> None:
        """Append text to the active turn, starting one if idle."""
        await self._socket().send(json.dumps({"type": "Speak", "text": text}))

    async def flush(self) -> None:
        """End the active turn. Only this closes a turn."""
        await self._socket().send(json.dumps({"type": "Flush"}))

    async def interrupt(self, playback_offset_ms: int | None = None) -> None:
        """Cancel the active turn after a barge-in.

        Stop playback locally *first*: the round trip exists to reconcile
        context, not to stop audio. Frames arriving before ``SpeechInterrupted``
        were already in flight and should be discarded. Supplying the offset —
        measured from the start of the *session* — is what makes the server
        report the ``text_spoken`` / ``text_remaining`` split.
        """
        message: dict[str, Any] = {"type": "Interrupt"}
        if playback_offset_ms is not None:
            message["playback_offset"] = {"type": "time_ms", "value": playback_offset_ms}
        await self._socket().send(json.dumps(message))

    async def configure(self, speed: float) -> None:
        """Change the speech rate mid-session."""
        await self._socket().send(json.dumps({"type": "Configure", "speed": speed}))

    async def close(self) -> None:
        await self._socket().send(json.dumps({"type": "Close"}))

    async def events(self) -> AsyncIterator[FluxSpeech]:
        """Yield audio frames and turn messages until the socket closes."""
        async for message in self._socket():
            if isinstance(message, bytes):
                yield FluxSpeech(type=AUDIO, audio=message)
            else:
                yield parse_message(json.loads(message))
