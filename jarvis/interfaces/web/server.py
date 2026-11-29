"""FastAPI web interface — a browser chat that drives the same Assistant core.

Exposes a REST endpoint and a WebSocket, plus a static React (CDN/JSX, no build
step) front-end. Every request flows through ``Assistant.handle`` exactly like
the CLI and voice faces; nothing about the brain or skills is duplicated here.

Note: this module intentionally does NOT use ``from __future__ import
annotations``. FastAPI must see the real ``Request``/``WebSocket`` classes (which
are imported inside ``create_app``) to bind route parameters; stringized hints
would resolve against module globals and fail.
"""

import logging
from pathlib import Path

from ...core.assistant import Assistant
from ...core.session import Session

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"


def create_app(assistant: Assistant | None = None):
    try:
        from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
        from fastapi.responses import FileResponse, JSONResponse
    except ImportError as exc:  # pragma: no cover - needs web extras
        raise RuntimeError(
            "The web UI requires FastAPI/uvicorn. "
            "Install with: pip install 'jarvis-assistant[web]'"
        ) from exc

    assistant = assistant or Assistant.create()
    sessions: dict[str, Session] = {}

    def get_session(session_id: str) -> Session:
        if session_id not in sessions:
            session = assistant.new_session("web")
            session.session_id = session_id
            sessions[session_id] = session
        return sessions[session_id]

    def answer(message: str, session_id: str) -> dict:
        session = get_session(session_id)
        response = assistant.handle(message, session)
        return {"reply": response.text, "tools_used": response.meta.get("tools_used", [])}

    app = FastAPI(title="Jarvis")

    @app.get("/api/info")
    def info() -> dict:
        return {
            "name": assistant.settings.assistant.name,
            "model": assistant.settings.llm.model,
            "provider": assistant.settings.llm.provider,
            "tool_count": len(assistant.registry),
        }

    @app.get("/api/skills")
    def skills() -> list[dict]:
        return [
            {"name": spec.name, "description": spec.description}
            for spec in assistant.registry.tool_specs()
        ]

    @app.get("/api/voice/token")
    def voice_token():
        """Mint a short-lived Deepgram token for the browser's own WebSocket.

        The API key never reaches the browser; only this 30-second JWT does.
        """
        from ...voice.deepgram_auth import mint_browser_token

        try:
            return mint_browser_token()
        except (RuntimeError, OSError) as exc:
            log.warning("Could not mint a Deepgram browser token: %s", exc)
            return JSONResponse({"error": str(exc)}, status_code=503)

    @app.post("/api/chat")
    async def chat(request: Request) -> dict:
        data = await request.json()
        return answer(data.get("message", ""), data.get("session_id", "default"))

    @app.websocket("/ws")
    async def ws(websocket: WebSocket) -> None:
        await websocket.accept()
        try:
            while True:
                data = await websocket.receive_json()
                await websocket.send_json({"type": "status", "state": "thinking"})
                result = answer(data.get("message", ""), data.get("session_id", "default"))
                await websocket.send_json({"type": "reply", **result})
        except WebSocketDisconnect:
            return

    @app.websocket("/ws/voice")
    async def voice_ws(websocket: WebSocket) -> None:
        """Run the configured streaming backend with the browser as the audio device.

        A browser has a microphone, speakers and an unrestricted WebSocket; this
        process has the Deepgram credentials and the skills. So only audio
        crosses this socket: the Deepgram sockets stay here, which keeps the API
        key off the client and lets *both* backends work from a browser through
        one implementation instead of reimplementing either in JavaScript.

        The browser opens with a JSON hello carrying the sample rate its
        AudioContext actually produces, so audio is passed through at its
        native rate rather than resampled.
        """
        from ...voice.backends.base import AGENT_AUDIO
        from ...voice.backends.factory import build_voice_backend

        await websocket.accept()
        try:
            hello = await websocket.receive_json()
        except Exception:
            return

        session = get_session(hello.get("session_id") or "voice")
        try:
            backend = build_voice_backend(
                assistant.settings,
                assistant,
                session,
                input_sample_rate=hello.get("sample_rate"),
            )
        except (ValueError, RuntimeError) as exc:
            log.warning("Could not start streaming voice: %s", exc)
            await websocket.send_json({"type": "error", "text": str(exc)})
            return

        await websocket.send_json(
            {
                "type": "ready",
                "backend": assistant.settings.voice.backend,
                "input_sample_rate": backend.input_sample_rate,
                "output_sample_rate": backend.output_sample_rate,
                "frame_bytes": backend.frame_bytes,
            }
        )

        async def microphone():
            while True:
                message = await websocket.receive()
                if message.get("type") == "websocket.disconnect":
                    return
                chunk = message.get("bytes")
                if chunk:
                    yield chunk

        try:
            async for event in backend.converse(microphone()):
                if event.kind == AGENT_AUDIO:
                    await websocket.send_bytes(event.audio)
                else:
                    await websocket.send_json(
                        {"type": event.kind, "text": event.text, "meta": event.meta}
                    )
        except WebSocketDisconnect:
            return

    # Explicit static routes (no catch-all mount, so /ws and /api keep working).
    @app.get("/")
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/{filename:path}")
    def static_file(filename: str):
        target = (STATIC_DIR / filename).resolve()
        if STATIC_DIR.resolve() in target.parents and target.is_file():
            return FileResponse(target)
        return FileResponse(STATIC_DIR / "index.html")

    return app


def run_web(allow_power: bool = False) -> None:
    from ...config.settings import load_settings

    settings = load_settings()
    try:
        import uvicorn

        app = create_app(Assistant.create(settings=settings, allow_power=allow_power))
    except RuntimeError as exc:
        print(exc)
        return
    print(f"Jarvis web UI on http://{settings.web.host}:{settings.web.port}")
    uvicorn.run(app, host=settings.web.host, port=settings.web.port)
