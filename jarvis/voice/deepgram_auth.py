"""Short-lived Deepgram tokens, so a browser never holds the API key.

``POST /v1/auth/grant`` exchanges the project API key for a JSON Web Token
with a 30-second TTL and ``usage:write`` scope over the ``/listen`` and
``/speak`` APIs. The browser then opens its *own* WebSocket to Deepgram with
that token — which is how a web front-end gets microphone capture, playback
and streaming without this process ever carrying the audio. The socket may
outlive the token: it only has to be valid at connection time.

The API key stays on this side. Anything that can reach the endpoint serving
these tokens can spend the project's Deepgram credits, so it belongs behind a
loopback bind or real authentication — never on an open port.
"""

from __future__ import annotations

import json
import urllib.request
from typing import Any

from ..config.settings import Settings

_GRANT_URL = "https://api.deepgram.com/v1/auth/grant"

#: Deepgram's own default, and the shortest useful lifetime. The maximum is
#: 3600, but a longer token is a longer-lived credential in a browser.
DEFAULT_TTL_SECONDS = 30


def mint_browser_token(
    ttl_seconds: int = DEFAULT_TTL_SECONDS, timeout: float = 10.0
) -> dict[str, Any]:
    """Exchange the API key for a short-lived JWT the browser can use.

    Returns ``{"access_token": ..., "expires_in": ...}`` and nothing else, so
    no other part of Deepgram's reply can leak to a client. Raises
    :class:`RuntimeError` when no key is configured or the grant is refused.
    """
    key = Settings.secret("DEEPGRAM_API_KEY")
    if not key:
        raise RuntimeError("Deepgram browser tokens need DEEPGRAM_API_KEY.")

    request = urllib.request.Request(
        _GRANT_URL,
        data=json.dumps({"ttl_seconds": ttl_seconds}).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Token {key}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))

    token = payload.get("access_token")
    if not token:
        raise RuntimeError("Deepgram granted no access_token")
    return {"access_token": token, "expires_in": payload.get("expires_in", ttl_seconds)}
