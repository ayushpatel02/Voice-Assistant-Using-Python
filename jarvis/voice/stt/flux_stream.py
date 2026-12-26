"""Streaming client for Deepgram Flux STT (``wss://api.deepgram.com/v2/listen``).

Flux is Deepgram's conversational speech model: end-of-turn detection lives
*inside* the model instead of in a separate VAD, which is otherwise the
slowest stage of a cascaded voice pipeline. This client streams microphone
audio up and yields turn events back.

The vocabulary comes from Flux's state machine::

    Initial     --StartOfTurn-->    TurnOngoing
    TurnOngoing --EagerEndOfTurn--> AwaitingEnd
    AwaitingEnd --TurnResumed-->    TurnOngoing
    AwaitingEnd --EndOfTurn-->      Initial

``Update`` arrives for roughly every 0.25 s of audio. ``StartOfTurn`` is
Deepgram's recommended barge-in trigger: unlike an external VAD it is
guaranteed to carry a non-empty transcript, so it will not fire on noise.
``EagerEndOfTurn`` lets a reply start before the user has quite finished, and
``TurnResumed`` is the signal to throw that draft reply away — it only ever
follows an ``EagerEndOfTurn``, and only fires when ``eager_eot_threshold``
is set.

Flux requires ``/v2/listen``; the v1 endpoint does not serve it.
"""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from ...config.settings import Settings

_DEFAULT_URL = "wss://api.deepgram.com/v2/listen"

UPDATE = "Update"
START_OF_TURN = "StartOfTurn"
EAGER_END_OF_TURN = "EagerEndOfTurn"
TURN_RESUMED = "TurnResumed"
END_OF_TURN = "EndOfTurn"

_TURN_EVENTS = frozenset(
    {UPDATE, START_OF_TURN, EAGER_END_OF_TURN, TURN_RESUMED, END_OF_TURN}
)


@dataclass(frozen=True)
class FluxTurn:
    """One ``TurnInfo`` event from Flux."""

    event: str
    transcript: str = ""
    turn_index: int = 0
    confidence: float = 0.0
    #: ``EndOfTurn`` only: "model", "manual" (ForceEndTurn) or "timeout".
    trigger: str = ""

    @property
    def started(self) -> bool:
        """True on ``StartOfTurn`` — the barge-in signal."""
        return self.event == START_OF_TURN

    @property
    def ended(self) -> bool:
        """True on ``EndOfTurn`` — the transcript is final, go think."""
        return self.event == END_OF_TURN


def parse_event(payload: dict[str, Any]) -> FluxTurn | None:
    """Convert one server JSON message to a :class:`FluxTurn`, else ``None``.

    Flux wraps turn events as ``{"type": "TurnInfo", "event": ..., ...}``.
    Anything else — the ``Connected`` handshake, warnings, errors — is not a
    turn and is skipped. Messages carrying a known ``event`` but no ``type``
    are accepted too, which is how the state-machine docs present them.
    """
    kind = payload.get("type")
    if kind is not None and kind != "TurnInfo":
        return None
    event = payload.get("event")
    if event not in _TURN_EVENTS:
        return None
    return FluxTurn(
        event=event,
        transcript=(payload.get("transcript") or "").strip(),
        turn_index=int(payload.get("turn_index") or 0),
        confidence=float(payload.get("end_of_turn_confidence") or 0.0),
        trigger=payload.get("trigger") or "",
    )


class FluxSTTStream:
    """An open Flux STT conversation. Use as an async context manager."""

    def __init__(
        self,
        *,
        model: str = "flux-general-en",
        sample_rate: int = 16000,
        eot_threshold: float | None = None,
        eager_eot_threshold: float | None = None,
        eot_timeout_ms: int | None = None,
        base_url: str = _DEFAULT_URL,
        api_key: str | None = None,
    ) -> None:
        self.model = model
        self.sample_rate = sample_rate
        self.eot_threshold = eot_threshold
        self.eager_eot_threshold = eager_eot_threshold
        self.eot_timeout_ms = eot_timeout_ms
        self.base_url = base_url
        self.api_key = api_key
        self._ws: Any = None

    def endpoint(self) -> str:
        """The full WebSocket URL, including query parameters."""
        params: dict[str, Any] = {
            "model": self.model,
            "encoding": "linear16",
            "sample_rate": self.sample_rate,
        }
        # Omitted rather than defaulted: setting eager_eot_threshold at all is
        # what enables EagerEndOfTurn and TurnResumed events.
        if self.eot_threshold is not None:
            params["eot_threshold"] = self.eot_threshold
        if self.eager_eot_threshold is not None:
            params["eager_eot_threshold"] = self.eager_eot_threshold
        if self.eot_timeout_ms is not None:
            params["eot_timeout_ms"] = self.eot_timeout_ms
        return f"{self.base_url}?{urllib.parse.urlencode(params)}"

    @property
    def frame_bytes(self) -> int:
        """Bytes in one 80 ms frame — the chunk size Deepgram recommends."""
        return int(self.sample_rate * 0.08) * 2

    async def __aenter__(self) -> "FluxSTTStream":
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
            raise RuntimeError("FluxSTTStream is not connected; use it as a context manager")
        return self._ws

    async def send_audio(self, frame: bytes) -> None:
        await self._socket().send(frame)

    async def force_end_turn(self) -> None:
        """End the current turn now, whatever the model's confidence."""
        await self._socket().send(json.dumps({"type": "ForceEndTurn"}))

    async def close_stream(self) -> None:
        """Tell Flux no more audio is coming."""
        await self._socket().send(json.dumps({"type": "CloseStream"}))

    async def turns(self) -> AsyncIterator[FluxTurn]:
        """Yield turn events until the socket closes."""
        async for message in self._socket():
            if isinstance(message, bytes):
                continue  # Flux STT sends no audio; ignore stray binary frames
            turn = parse_event(json.loads(message))
            if turn is not None:
                yield turn
