"""Backend selection: config picks the architecture, and its tuning reaches it."""

from __future__ import annotations

import urllib.parse

import pytest

from jarvis.config.settings import Settings
from jarvis.core.assistant import Assistant
from jarvis.voice.backends.base import FakeVoiceBackend
from jarvis.voice.backends.factory import build_voice_backend


def _assistant(tmp_path) -> Assistant:
    settings = Settings()
    settings.data_dir = tmp_path
    settings.llm.provider = "fake"
    return Assistant.create(settings=settings)


def _build(tmp_path, **voice):
    assistant = _assistant(tmp_path)
    for key, value in voice.items():
        setattr(assistant.settings.voice, key, value)
    return build_voice_backend(
        assistant.settings, assistant, assistant.new_session("voice")
    )


def test_default_is_the_composable_backend():
    # One shared core behind every face stays the default.
    assert Settings().voice.backend == "composable"


def test_fake_backend_is_selectable(tmp_path):
    assert isinstance(_build(tmp_path, backend="fake"), FakeVoiceBackend)


def test_composable_backend_receives_its_models_and_turn_tuning(tmp_path):
    pytest.importorskip("websockets", reason="needs the voice extra")
    from jarvis.voice.backends.composable import ComposableBackend

    backend = _build(
        tmp_path,
        backend="composable",
        flux_model="flux-general-multi",
        deepgram_voice="flux-jack-en",
        eot_threshold=0.85,
        eager_eot_threshold=0.4,
    )

    assert isinstance(backend, ComposableBackend)
    params = dict(
        urllib.parse.parse_qsl(urllib.parse.urlparse(backend.stt.endpoint()).query)
    )
    assert params["model"] == "flux-general-multi"
    assert params["eot_threshold"] == "0.85"
    assert params["eager_eot_threshold"] == "0.4"
    assert backend.tts.voice == "flux-jack-en"
    # The seam reports the rates the pipeline must honour.
    assert backend.input_sample_rate == 16000
    assert backend.output_sample_rate == 24000


def test_unset_turn_tuning_is_left_to_deepgram(tmp_path):
    pytest.importorskip("websockets", reason="needs the voice extra")
    backend = _build(tmp_path, backend="composable")
    assert "eot_threshold" not in backend.stt.endpoint()
    assert "eager_eot_threshold" not in backend.stt.endpoint()


def test_agent_backend_receives_its_brain_and_voice(tmp_path):
    pytest.importorskip("websockets", reason="needs the voice extra")
    from jarvis.voice.backends.agent import DeepgramAgentBackend

    backend = _build(
        tmp_path,
        backend="agent",
        agent_think_provider="open_ai",
        agent_think_model="gpt-4o-mini",
        deepgram_voice="flux-kit-en",
    )

    assert isinstance(backend, DeepgramAgentBackend)
    think = backend.build_settings()["agent"]["think"]["provider"]
    assert think == {"type": "open_ai", "model": "gpt-4o-mini"}
    assert backend.build_settings()["agent"]["speak"]["provider"]["model"] == "flux-kit-en"


def test_an_unknown_backend_is_rejected_by_name(tmp_path):
    with pytest.raises(ValueError, match="nonsense"):
        _build(tmp_path, backend="nonsense")
