"""Deepgram STT — cloud transcription via the batch ``/v1/listen`` endpoint.

Needs ``DEEPGRAM_API_KEY``. Nova-3 is Deepgram's accuracy-oriented batch model
and fits the file-based :class:`STTProvider` contract.

Deepgram's conversational model, Flux STT, is *streaming only*
(``wss://api.deepgram.com/v2/listen``) and carries its own end-of-turn
detection, so it belongs in the streaming voice loop rather than behind this
one-shot interface. Transport is the standard library: one POST, no new
dependency.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request

from ...config.settings import Settings
from .base import STTProvider

_ENDPOINT = "https://api.deepgram.com/v1/listen"


def _first_transcript(payload: dict) -> str:
    """Pull the top alternative's transcript out of a Deepgram response."""
    channels = payload.get("results", {}).get("channels") or []
    if not channels:
        return ""
    alternatives = channels[0].get("alternatives") or []
    if not alternatives:
        return ""
    return (alternatives[0].get("transcript") or "").strip()


class DeepgramSTT(STTProvider):
    def __init__(self, model: str = "nova-3-general", timeout: float = 30.0) -> None:
        self.model = model
        self.timeout = timeout

    def transcribe_file(self, wav_path: str) -> str:
        key = Settings.secret("DEEPGRAM_API_KEY")
        if not key:
            return ""

        with open(wav_path, "rb") as fh:
            audio = fh.read()

        query = urllib.parse.urlencode({"model": self.model, "smart_format": "true"})
        request = urllib.request.Request(
            f"{_ENDPOINT}?{query}",
            data=audio,
            method="POST",
            headers={
                "Authorization": f"Token {key}",
                "Content-Type": "audio/wav",
            },
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return _first_transcript(payload)
