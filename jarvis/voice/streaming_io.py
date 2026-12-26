"""Continuous microphone capture and interruptible playback.

The file-based :class:`~jarvis.voice.audio_io.AudioIO` records a clip, then
plays a clip. Streaming needs both at once and needs playback that can be
*abandoned* mid-sentence, which is what barge-in is. Both live here so the
rest of the voice stack stays free of audio-library concerns.

``sounddevice`` is imported lazily, so the package still imports without the
voice extra.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

_INSTALL_HINT = (
    "Streaming voice needs the voice extras and the PortAudio system library. "
    "Install with: pip install 'jarvis-assistant[voice]' — on Debian/Ubuntu "
    "also: sudo apt-get install portaudio19-dev"
)


def _sounddevice() -> Any:
    try:
        import sounddevice as sd
    except Exception as exc:  # pragma: no cover - needs audio libs
        raise RuntimeError(_INSTALL_HINT) from exc
    return sd


async def microphone_frames(
    sample_rate: int, frame_bytes: int
) -> AsyncIterator[bytes]:
    """Yield 16-bit mono PCM frames from the default microphone, forever.

    Each frame is ``frame_bytes`` long — 80 ms, the chunk size Deepgram
    recommends for Flux. Reads happen in a worker thread so the event loop
    keeps serving the sockets.
    """
    sd = _sounddevice()
    samples = frame_bytes // 2
    stream = sd.RawInputStream(
        samplerate=sample_rate, channels=1, dtype="int16", blocksize=samples
    )
    stream.start()
    try:
        while True:
            data, _overflowed = await asyncio.to_thread(stream.read, samples)
            yield bytes(data)
    finally:
        stream.stop()
        stream.close()


class StreamingPlayer:
    """An output device that can be silenced instantly.

    ``stop`` aborts rather than drains: on barge-in the audio already queued
    in the device buffer must not keep playing, because the user is talking
    over it and the assistant has been told to stop.
    """

    def __init__(self, sample_rate: int) -> None:
        self.sample_rate = sample_rate
        self._stream: Any = None

    def _ensure(self) -> Any:
        if self._stream is None:
            sd = _sounddevice()
            self._stream = sd.RawOutputStream(
                samplerate=self.sample_rate, channels=1, dtype="int16"
            )
            self._stream.start()
        return self._stream

    def write(self, pcm: bytes) -> None:
        self._ensure().write(pcm)

    def stop(self) -> None:
        """Discard whatever is queued; the next write starts a fresh stream."""
        if self._stream is not None:
            self._stream.abort()
            self._stream.close()
            self._stream = None

    def close(self) -> None:
        self.stop()
