"""Deepgram STT/TTS providers: offline tests with no key and no network.

``urllib.request.urlopen`` is replaced so the real request objects the
providers build can be asserted on without reaching Deepgram.
"""

from __future__ import annotations

import json
import struct
import urllib.parse
import urllib.request
import wave

import pytest

from jarvis.config.settings import Settings
from jarvis.voice.stt.deepgram_stt import DeepgramSTT
from jarvis.voice.stt.factory import build_stt
from jarvis.voice.tts.deepgram_tts import DeepgramTTS
from jarvis.voice.tts.factory import build_tts

# Shape copied from a real Deepgram /v1/listen response.
_STT_PAYLOAD = {
    "metadata": {"duration": 2.32},
    "results": {
        "channels": [
            {
                "alternatives": [
                    {
                        "transcript": "What is the weather in London today?",
                        "confidence": 1.0,
                    }
                ]
            }
        ]
    },
}


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


@pytest.fixture
def sent(monkeypatch):
    """Capture requests; the body returned is set per-test via ``sent.body``."""
    calls: list[urllib.request.Request] = []

    class Recorder(list):
        body = b""

    recorder = Recorder()

    def fake_urlopen(request, timeout=None):
        recorder.append(request)
        return _FakeResponse(recorder.body)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("DEEPGRAM_API_KEY", "test-key")
    recorder.calls = calls
    return recorder


def _query(request: urllib.request.Request) -> dict[str, str]:
    return dict(urllib.parse.parse_qsl(urllib.parse.urlparse(request.full_url).query))


def _wav(path, frames: bytes = b"\x00\x00" * 1600) -> str:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(frames)
    return str(path)


def test_stt_posts_audio_and_returns_transcript(sent, tmp_path):
    sent.body = json.dumps(_STT_PAYLOAD).encode()
    path = _wav(tmp_path / "in.wav")

    text = DeepgramSTT().transcribe_file(path)

    assert text == "What is the weather in London today?"
    assert len(sent) == 1
    request = sent[0]
    assert request.full_url.startswith("https://api.deepgram.com/v1/listen?")
    assert _query(request)["model"] == "nova-3-general"
    assert _query(request)["smart_format"] == "true"
    assert request.get_header("Authorization") == "Token test-key"
    assert request.get_header("Content-type") == "audio/wav"
    # The audio itself is the request body, not a multipart form.
    assert request.data == open(path, "rb").read()


def test_stt_returns_empty_without_key(monkeypatch, tmp_path):
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    # No key means no request is attempted at all.
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda *a, **k: pytest.fail("should not call Deepgram without a key"),
    )
    assert DeepgramSTT().transcribe_file(_wav(tmp_path / "in.wav")) == ""


@pytest.mark.parametrize(
    "payload",
    [{}, {"results": {}}, {"results": {"channels": []}},
     {"results": {"channels": [{"alternatives": []}]}}],
)
def test_stt_tolerates_responses_with_no_transcript(sent, tmp_path, payload):
    sent.body = json.dumps(payload).encode()
    assert DeepgramSTT().transcribe_file(_wav(tmp_path / "in.wav")) == ""


def _streaming_wav(pcm: bytes, rate: int = 24000, channels: int = 1) -> bytes:
    """A RIFF/WAVE blob carrying Deepgram's ~2 GiB placeholder chunk sizes."""
    placeholder = 2147418112
    fmt = struct.pack("<HHIIHH", 1, channels, rate, rate * channels * 2, channels * 2, 16)
    return (
        b"RIFF" + struct.pack("<I", placeholder + 36) + b"WAVE"
        + b"fmt " + struct.pack("<I", 16) + fmt
        + b"data" + struct.pack("<I", placeholder) + pcm
    )


def test_tts_writes_audio_and_requests_configured_voice(sent, tmp_path):
    pcm = b"\x01\x02" * 1200
    sent.body = _streaming_wav(pcm)
    out = tmp_path / "out.wav"

    returned = DeepgramTTS(voice="flux-colin-en").synthesize_to_file("Hello, boss.", str(out))

    assert returned == str(out)
    with wave.open(str(out)) as wf:
        assert wf.readframes(wf.getnframes()) == pcm
    request = sent[0]
    assert request.full_url.startswith("https://api.deepgram.com/v2/speak?")
    query = _query(request)
    assert query["model"] == "flux-colin-en"
    assert query["container"] == "wav"
    assert query["encoding"] == "linear16"
    assert request.get_header("Authorization") == "Token test-key"
    assert json.loads(request.data) == {"text": "Hello, boss."}


def test_tts_rewrites_deepgram_placeholder_header(sent, tmp_path):
    """The written file must declare its true length, not Deepgram's placeholder.

    Deepgram's batch /v2/speak sends a streaming header claiming ~2 GiB of
    audio; trusting it makes a 2.4s clip look like ~12 hours and breaks any
    player that reads the header (browsers, ffmpeg, soundfile).
    """
    pcm = b"\x00\x01" * 48000  # 48000 frames = exactly 2.0s at 24kHz mono 16-bit
    sent.body = _streaming_wav(pcm, rate=24000)
    out = tmp_path / "out.wav"

    DeepgramTTS().synthesize_to_file("two seconds", str(out))

    with wave.open(str(out)) as wf:
        assert wf.getnframes() == 48000
        assert wf.getnframes() / wf.getframerate() == pytest.approx(2.0)
        assert wf.getframerate() == 24000
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
    # Declared RIFF size matches the real file, unlike the upstream response.
    raw = out.read_bytes()
    assert struct.unpack_from("<I", raw, 4)[0] == len(raw) - 8


def test_tts_rejects_payload_that_is_not_wav(sent, tmp_path):
    sent.body = b'{"err":"nope"}'
    with pytest.raises(ValueError, match="RIFF"):
        DeepgramTTS().synthesize_to_file("hi", str(tmp_path / "out.wav"))


def test_tts_requires_key(monkeypatch, tmp_path):
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="DEEPGRAM_API_KEY"):
        DeepgramTTS().synthesize_to_file("hi", str(tmp_path / "out.wav"))


def test_factories_select_deepgram_and_pass_the_voice():
    settings = Settings()
    settings.voice.stt = "deepgram"
    settings.voice.tts = "deepgram"
    settings.voice.deepgram_voice = "flux-jack-en"

    assert isinstance(build_stt(settings), DeepgramSTT)
    tts = build_tts(settings)
    assert isinstance(tts, DeepgramTTS)
    assert tts.voice == "flux-jack-en"
    assert tts.suffix == ".wav"
