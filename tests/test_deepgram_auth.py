"""Short-lived Deepgram browser tokens: offline, no key, no network."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from jarvis.voice import deepgram_auth
from jarvis.voice.deepgram_auth import mint_browser_token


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
def granted(monkeypatch):
    """Capture the grant request; ``granted.body`` is what Deepgram replies."""

    class Recorder(list):
        body = b""

    recorder = Recorder()

    def fake_urlopen(request, timeout=None):
        recorder.append(request)
        return _FakeResponse(recorder.body)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("DEEPGRAM_API_KEY", "project-key")
    return recorder


def test_posts_to_the_grant_endpoint_with_the_project_key(granted):
    granted.body = json.dumps({"access_token": "jwt-abc", "expires_in": 30}).encode()

    result = mint_browser_token()

    assert result == {"access_token": "jwt-abc", "expires_in": 30}
    request = granted[0]
    assert request.full_url == "https://api.deepgram.com/v1/auth/grant"
    assert request.get_method() == "POST"
    # The grant uses the long-lived key; only the JWT it returns leaves here.
    assert request.get_header("Authorization") == "Token project-key"
    assert json.loads(request.data) == {"ttl_seconds": 30}


def test_custom_ttl_is_requested(granted):
    granted.body = json.dumps({"access_token": "jwt", "expires_in": 600}).encode()
    assert mint_browser_token(ttl_seconds=600)["expires_in"] == 600
    assert json.loads(granted[0].data) == {"ttl_seconds": 600}


def test_only_the_token_and_lifetime_are_returned(granted):
    """Nothing else from Deepgram's reply may reach a browser."""
    granted.body = json.dumps(
        {
            "access_token": "jwt",
            "expires_in": 30,
            "project_id": "should-not-leak",
            "api_key_id": "should-not-leak",
        }
    ).encode()

    assert set(mint_browser_token()) == {"access_token", "expires_in"}


def test_requires_a_key_and_makes_no_request(monkeypatch):
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda *a, **k: pytest.fail("must not call Deepgram without a key"),
    )
    with pytest.raises(RuntimeError, match="DEEPGRAM_API_KEY"):
        mint_browser_token()


def test_a_reply_without_a_token_is_an_error(granted):
    granted.body = json.dumps({"err_code": "FORBIDDEN"}).encode()
    with pytest.raises(RuntimeError, match="no access_token"):
        mint_browser_token()


def test_default_ttl_is_the_shortest_useful_one():
    # A longer token is a longer-lived credential sitting in a browser.
    assert deepgram_auth.DEFAULT_TTL_SECONDS == 30
