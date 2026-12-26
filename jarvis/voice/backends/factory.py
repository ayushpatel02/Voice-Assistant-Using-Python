"""Select the configured streaming voice backend."""

from __future__ import annotations

from ...config.settings import Settings
from ...core.assistant import Assistant
from ...core.session import Session
from .base import VoiceBackend

#: Input rates Flux STT accepts. A browser's AudioContext reports 16000,
#: 44100 or 48000 in practice, all of which are here — so audio is passed
#: through at its native rate rather than resampled.
FLUX_SAMPLE_RATES = (8000, 16000, 24000, 44100, 48000)

_DEFAULT_SAMPLE_RATE = 16000


def _input_rate(requested: int | None) -> int:
    if requested is None:
        return _DEFAULT_SAMPLE_RATE
    if requested not in FLUX_SAMPLE_RATES:
        raise ValueError(
            f"Flux STT does not accept {requested} Hz input; "
            f"supported rates are {', '.join(str(r) for r in FLUX_SAMPLE_RATES)}"
        )
    return requested


def build_voice_backend(
    settings: Settings,
    assistant: Assistant,
    session: Session,
    *,
    input_sample_rate: int | None = None,
) -> VoiceBackend:
    """Build the configured backend.

    ``input_sample_rate`` lets a caller that owns the microphone — the browser,
    over ``/ws/voice`` — supply audio at its own rate instead of resampling.
    """
    name = settings.voice.backend.lower()
    rate = _input_rate(input_sample_rate)

    if name in {"fake", "test"}:
        from .base import FakeVoiceBackend

        return FakeVoiceBackend()

    if name == "composable":
        from ..stt.flux_stream import FluxSTTStream
        from ..tts.flux_stream import FluxTTSStream
        from .composable import ComposableBackend

        return ComposableBackend(
            assistant,
            session,
            stt=FluxSTTStream(
                model=settings.voice.flux_model,
                sample_rate=rate,
                eot_threshold=settings.voice.eot_threshold,
                eager_eot_threshold=settings.voice.eager_eot_threshold,
            ),
            tts=FluxTTSStream(voice=settings.voice.deepgram_voice),
        )

    if name in {"agent", "deepgram_agent"}:
        from .agent import DeepgramAgentBackend

        return DeepgramAgentBackend(
            assistant,
            session,
            listen_model=settings.voice.flux_model,
            input_sample_rate=rate,
            think_provider=settings.voice.agent_think_provider,
            think_model=settings.voice.agent_think_model,
            voice=settings.voice.deepgram_voice,
        )

    raise ValueError(f"Unknown voice backend: {settings.voice.backend!r}")
