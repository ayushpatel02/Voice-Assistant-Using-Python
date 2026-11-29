"""Select the configured streaming voice backend."""

from __future__ import annotations

from ...config.settings import Settings
from ...core.assistant import Assistant
from ...core.session import Session
from .base import VoiceBackend


def build_voice_backend(
    settings: Settings, assistant: Assistant, session: Session
) -> VoiceBackend:
    name = settings.voice.backend.lower()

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
            think_provider=settings.voice.agent_think_provider,
            think_model=settings.voice.agent_think_model,
            voice=settings.voice.deepgram_voice,
        )

    raise ValueError(f"Unknown voice backend: {settings.voice.backend!r}")
