"""Deepgram Flux TTS — voice-agent-first speech via batch ``/v2/speak``.

Needs ``DEEPGRAM_API_KEY``. Model strings are ``flux-{voice}-{language}``; the
catalog lives at https://developers.deepgram.com/docs/flux-tts/voices. Flux TTS
is served only on ``/v2/speak`` — the older ``/v1/speak`` endpoint does not
serve these voices.

The WebSocket transport (``wss://api.deepgram.com/v2/speak``) is what the
streaming voice loop will use, since it supports barge-in and reports what the
user actually heard. This batch POST satisfies the file-based
:class:`TTSProvider` contract using only the standard library.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
import wave

from ...config.settings import Settings
from .base import TTSProvider

_ENDPOINT = "https://api.deepgram.com/v2/speak"


def _parse_wav(data: bytes) -> tuple[int, int, int, bytes]:
    """Return ``(channels, sampwidth, framerate, pcm)`` from a RIFF/WAVE blob.

    Deepgram's batch ``/v2/speak`` replies with a *streaming* WAV header whose
    RIFF and ``data`` chunk sizes are placeholders (~2 GiB) rather than the real
    payload length, so the declared sizes cannot be trusted: a player that
    believes them reports a ~12-hour clip. The format fields in ``fmt `` are
    accurate, and the real payload is simply everything after the ``data``
    header, so both are read directly and the container is rewritten.
    """
    if not data.startswith(b"RIFF"):
        raise ValueError("Deepgram returned audio that is not RIFF/WAVE")

    channels = sampwidth = framerate = 0
    index = 12
    while index + 8 <= len(data):
        chunk_id = data[index : index + 4]
        size = int.from_bytes(data[index + 4 : index + 8], "little")
        body = index + 8
        if chunk_id == b"fmt " and size >= 16:
            channels = int.from_bytes(data[body + 2 : body + 4], "little")
            framerate = int.from_bytes(data[body + 4 : body + 8], "little")
            bits = int.from_bytes(data[body + 14 : body + 16], "little")
            sampwidth = bits // 8
        elif chunk_id == b"data":
            # Ignore `size`; trust the bytes actually delivered.
            return channels, sampwidth, framerate, data[body:]
        if size > len(data):  # placeholder size on a non-data chunk
            break
        index = body + size + (size & 1)
    raise ValueError("Deepgram WAV had no data chunk")


class DeepgramTTS(TTSProvider):
    suffix = ".wav"

    def __init__(
        self,
        voice: str = "flux-conor-en",
        sample_rate: int = 24000,
        timeout: float = 30.0,
    ) -> None:
        self.voice = voice
        self.sample_rate = sample_rate
        self.timeout = timeout

    def synthesize_to_file(self, text: str, out_path: str) -> str:
        key = Settings.secret("DEEPGRAM_API_KEY")
        if not key:
            raise RuntimeError("Deepgram TTS needs DEEPGRAM_API_KEY.")

        query = urllib.parse.urlencode(
            {
                "model": self.voice,
                "encoding": "linear16",
                "sample_rate": self.sample_rate,
                "container": "wav",
            }
        )
        request = urllib.request.Request(
            f"{_ENDPOINT}?{query}",
            data=json.dumps({"text": text}).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Token {key}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            payload = response.read()

        channels, sampwidth, framerate, pcm = _parse_wav(payload)
        with wave.open(out_path, "wb") as wf:
            wf.setnchannels(channels or 1)
            wf.setsampwidth(sampwidth or 2)
            wf.setframerate(framerate or self.sample_rate)
            wf.writeframes(pcm)
        return out_path
