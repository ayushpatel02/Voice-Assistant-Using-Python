import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from jarvis.config.settings import Settings  # noqa: E402
from jarvis.core.assistant import Assistant  # noqa: E402
from jarvis.interfaces.web.server import create_app  # noqa: E402


def _client(tmp_path) -> TestClient:
    settings = Settings()
    settings.data_dir = tmp_path
    settings.llm.provider = "fake"
    return TestClient(create_app(Assistant.create(settings=settings)))


def test_info_endpoint(tmp_path):
    body = _client(tmp_path).get("/api/info").json()
    assert body["name"] == "Jarvis"
    assert body["tool_count"] > 0


def test_skills_endpoint_lists_tools(tmp_path):
    skills = _client(tmp_path).get("/api/skills").json()
    names = {s["name"] for s in skills}
    assert "get_time" in names


def test_chat_endpoint_returns_reply(tmp_path):
    resp = _client(tmp_path).post(
        "/api/chat", json={"message": "hello", "session_id": "t1"}
    )
    data = resp.json()
    assert "reply" in data
    assert "tools_used" in data


def test_websocket_chat(tmp_path):
    with _client(tmp_path).websocket_connect("/ws") as ws:
        ws.send_json({"message": "hi", "session_id": "t2"})
        first = ws.receive_json()
        assert first == {"type": "status", "state": "thinking"}
        reply = ws.receive_json()
        assert reply["type"] == "reply"
        assert "reply" in reply


def test_index_served(tmp_path):
    r = _client(tmp_path).get("/")
    assert r.status_code == 200
    assert "J.A.R.V.I.S" in r.text


def test_voice_token_endpoint_returns_a_short_lived_token(tmp_path, monkeypatch):
    # Declared before the catch-all static route, so it must not be swallowed.
    monkeypatch.setattr(
        "jarvis.voice.deepgram_auth.mint_browser_token",
        lambda *a, **k: {"access_token": "jwt-abc", "expires_in": 30},
    )
    response = _client(tmp_path).get("/api/voice/token")
    assert response.status_code == 200
    assert response.json() == {"access_token": "jwt-abc", "expires_in": 30}


def test_voice_token_endpoint_reports_a_missing_key_as_unavailable(tmp_path, monkeypatch):
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    response = _client(tmp_path).get("/api/voice/token")
    assert response.status_code == 503
    assert "DEEPGRAM_API_KEY" in response.json()["error"]


# --- /ws/voice: the browser as the audio device ----------------------------


def _scripted_backend(input_rate=48000):
    from jarvis.voice.backends.base import (
        AGENT_AUDIO, TURN_END, USER_TEXT, VoiceBackend, VoiceEvent,
    )

    class Scripted(VoiceBackend):
        output_sample_rate = 24000

        def __init__(self):
            self.input_sample_rate = input_rate
            self.audio_seen = 0

        async def converse(self, mic):
            async for frame in mic:
                self.audio_seen += len(frame)
                yield VoiceEvent(kind=USER_TEXT, text="hello")
                yield VoiceEvent(kind=AGENT_AUDIO, audio=b"\x01\x02")
                yield VoiceEvent(kind=TURN_END, meta={"latency": {"total_latency": "0.4"}})
                return

    return Scripted()


def test_voice_socket_tells_the_browser_how_to_send_audio(tmp_path, monkeypatch):
    """The browser needs the frame size and the rates before it can capture."""
    import jarvis.voice.backends.factory as factory

    backend = _scripted_backend(input_rate=48000)
    monkeypatch.setattr(factory, "build_voice_backend", lambda *a, **k: backend)

    with _client(tmp_path).websocket_connect("/ws/voice") as ws:
        ws.send_json({"sample_rate": 48000, "session_id": "s1"})
        ready = ws.receive_json()

    assert ready["type"] == "ready"
    assert ready["input_sample_rate"] == 48000
    assert ready["output_sample_rate"] == 24000
    assert ready["frame_bytes"] == 7680  # 80ms at 48kHz, 16-bit mono


def test_voice_socket_carries_audio_up_and_events_down(tmp_path, monkeypatch):
    import jarvis.voice.backends.factory as factory

    backend = _scripted_backend()
    monkeypatch.setattr(factory, "build_voice_backend", lambda *a, **k: backend)

    with _client(tmp_path).websocket_connect("/ws/voice") as ws:
        ws.send_json({"sample_rate": 48000})
        assert ws.receive_json()["type"] == "ready"
        ws.send_bytes(b"\x00\x01" * 64)

        assert ws.receive_json() == {"type": "user_text", "text": "hello", "meta": {}}
        # Agent audio comes back as binary, everything else as JSON.
        assert ws.receive_bytes() == b"\x01\x02"
        end = ws.receive_json()

    assert end["type"] == "turn_end"
    assert end["meta"]["latency"]["total_latency"] == "0.4"
    assert backend.audio_seen == 128


def test_voice_socket_rejects_a_rate_flux_cannot_accept(tmp_path):
    """A browser reporting an odd rate gets a reason, not silent noise."""
    with _client(tmp_path).websocket_connect("/ws/voice") as ws:
        ws.send_json({"sample_rate": 22050})
        message = ws.receive_json()

    assert message["type"] == "error"
    assert "22050" in message["text"]
