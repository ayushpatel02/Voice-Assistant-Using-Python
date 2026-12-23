# Architecture

A map of this assistant as it stands today, written before any gesture code
exists, so that the gesture work can be fitted to it rather than bolted on.

## Entry point and how to run it

`jarvis/__main__.py` holds the argument parser and dispatch. Two console
scripts are installed from `pyproject.toml`:

| Script | Runs |
|---|---|
| `jarvis` | `jarvis.__main__:main` — all subcommands |
| `jarvis-app` | `jarvis.interfaces.desktop:run_app` — straight to the window, no console |

| Command | Interface | Module |
|---|---|---|
| `jarvis app` | Desktop window (native webview → chromeless Chrome/Edge → browser) | `interfaces/desktop.py` |
| `jarvis cli` *(default)* | Typed chat in the terminal | `interfaces/cli.py` |
| `jarvis stream` | Continuous voice with barge-in | `interfaces/stream_app.py` |
| `jarvis web` | Browser HUD on `127.0.0.1:8765` | `interfaces/web/server.py` |
| `jarvis voice` | Wake word, then one turn at a time | `interfaces/voice_app.py` |
| `jarvis bot` | Telegram | `interfaces/bot/` |
| `jarvis autostart install\|uninstall\|status` | Launch at login | `autostart/` |

**Today's working run command**, from a checkout with the extras installed:

```bash
pip install -e '.[web,voice,desktop,llm,knowledge,system,productivity]'
cp .env.example .env     # then fill in ANTHROPIC_API_KEY and DEEPGRAM_API_KEY
jarvis app
```

`JARVIS_LLM_PROVIDER=fake jarvis cli` runs with no keys and no network, using
the offline echo brain.

## The shape of it: one core, many faces

```
interfaces (app · cli · voice · stream · web · bot)   ← thin adapters, I/O only
            │  Assistant.handle(text, session) → Response      (sync)
            │  Assistant.ahandle(text, session) → Response     (async)
            ▼
core  (assistant · router · memory · session · response)
            │  Router runs the LLM tool-call loop
   ┌────────┼─────────────┬───────────────┐
   ▼        ▼             ▼               ▼
 llm/     skills/      services/       platform/
```

Every face funnels into `Assistant`. Nothing about the brain or the skills is
duplicated per interface. **This is the property any new input modality should
preserve.**

## Speech, language and speech-out

Declared constraints live in `pyproject.toml`; the chosen implementation is
config, not code.

| Layer | Default | Alternatives | Module |
|---|---|---|---|
| LLM | LiteLLM (`litellm>=1.40`), model `claude-sonnet-4-5` | any LiteLLM target (OpenAI, Ollama, local) | `llm/litellm_provider.py` |
| LLM (offline) | `EchoLLMProvider` | `ScriptedLLMProvider` for tests | `llm/fake_provider.py` |
| STT batch | `faster-whisper>=1.0` | Deepgram nova-3, OpenAI Whisper, Vosk | `voice/stt/` |
| STT streaming | **Deepgram Flux** `wss .../v2/listen` | — | `voice/stt/flux_stream.py` |
| TTS batch | `edge-tts>=6.1` | Deepgram Flux, ElevenLabs, Piper | `voice/tts/` |
| TTS streaming | **Deepgram Flux** `wss .../v2/speak` | — | `voice/tts/flux_stream.py` |
| Wake word | openWakeWord | Porcupine | `voice/wakeword/` |

Every heavy dependency is imported **lazily, inside the method that needs it**,
so the package imports and the test suite runs with none of them installed.
Gesture code must follow the same rule.

## How the main loop is structured

Mixed, deliberately:

* **Synchronous** — `cli`, `web` (`/api/chat`, `/ws`) and `bot` call
  `Assistant.handle`. `Router.run` is an ordinary blocking loop.
* **Asynchronous** — the streaming voice path. `VoiceBackend.converse(mic)` is
  an async generator: it consumes an `AsyncIterator[bytes]` of microphone
  frames and yields `VoiceEvent`s. `interfaces/stream_app.drive()` iterates it.
* **The bridge between them** — `Router.arun` and `Assistant.ahandle` run the
  *same* blocking tool-call loop in a worker thread via `asyncio.to_thread`,
  so there is one implementation of the loop, not two.

Two streaming backends sit behind one seam (`voice/backends/base.py`):

| `voice.backend` | Who runs the conversation | Consequence |
|---|---|---|
| `composable` *(default)* | We do: Flux STT → `Router` → Flux TTS | Shared core and shared memory |
| `agent` | Deepgram's Voice Agent API | Conversation state lives on Deepgram's side |

`VoiceEvent.kind` is one of `user_text`, `agent_text`, `agent_audio`,
`barge_in`, `tool`, `turn_end`, `error`.

## Where the history and the system prompt live

* **Conversation history** — `core/memory.py`, held per `Session`
  (`core/session.py`). `Router.run` composes each request as
  `[system prompt] + session.memory.history() + [user message]`. There is no
  memory inside the LLM layer; the session owns it.
* **System prompt** — `settings.assistant.persona` in
  `jarvis/config/defaults.toml`, reachable as
  `assistant.settings.assistant.persona`. One string, changed in config.
* **Caveat for the `agent` backend** — the prompt is sent to Deepgram in
  `DeepgramAgentBackend.build_settings()["agent"]["think"]["prompt"]`, and the
  turn-by-turn history is kept **by Deepgram**, not in `session.memory`. Any
  gesture context for that backend must be injected through the socket, not by
  appending to local memory.

## Tool / function calling

Yes, and it is the backbone.

* A **skill** subclasses `Skill` (`skills/base.py`) and returns `Tool`s. Each
  `Tool` is `name`, `description`, JSON-Schema `parameters`, a `handler`, and
  `mutates: bool`.
* `build_registry()` auto-discovers every `Skill` under `jarvis.skills`, skips
  those whose `required_secrets` are absent, and builds the dispatch table.
* `Registry.tool_specs()` produces OpenAI-format schemas for the model;
  `Registry.dispatch(name, args, context)` executes one and returns a string.
* `Context` carries `settings`, `session`, `services`, `platform` into handlers.
* `Tool.mutates` marks the irreversible ones — `send_email`,
  `shutdown_computer`, `restart_computer`, `logout`. In the `agent` backend
  these are declared to Deepgram with `defer_until_eot`, because function calls
  are dispatched *before* speech-to-text confirms the turn ended.

19 tools ship today across knowledge, productivity, system control and comms.

## Python and OS assumptions

* `requires-python = ">=3.11"`, no upper bound.
* Cross-platform by design: `platform/{windows,macos,linux}.py` behind
  `platform/factory.py`; autostart via Task Scheduler, launchd or systemd.
* Optional extras carry the platform-specific pain: `wakeword` needs Python
  ≤3.12 (openWakeWord → tflite-runtime), `desktop` needs PyGObject/WebKitGTK
  on Linux only, `system` pulls pycaw only on Windows.
* The browser HUD is plain JavaScript with **no build step and no CDN**, so the
  desktop window renders with no network.

## Where a gesture event could enter

Five candidates, with what each costs.

### 1. A new `VoiceEvent` kind on the existing backend seam

Add `gesture` to `voice/backends/base.py` and have a merged source yield it
alongside audio events.

*For:* `stream_app.drive()` and `/ws/voice` already consume this stream, and
the HUD already renders it, so gestures would appear in the UI for free.
*Against:* `converse()` belongs to a backend and takes a microphone iterator;
gestures are neither. Needs a merge layer above both backends.

### 2. Straight into `Assistant.ahandle()` as injected text

The camera thread calls `ahandle("[gesture: thumbs_down]")`.

*For:* three lines, works for every face, no new concepts.
*Against:* every gesture costs a full LLM turn, so there is no instant path —
the open-palm stop would arrive a second late, which is the one gesture where
latency is the whole point.

### 3. A `gesture/bridge.py` queue, merged in the streaming loop ← **recommended**

The camera runs in its own thread and pushes events onto an `asyncio.Queue`;
the streaming loop selects over gesture events and voice events together.
Direct-route gestures call a local action at once; LLM-route gestures are
appended to the next turn.

*For:* matches the two-route design in the guide; the camera can never stall
speech and speech can never stall the camera; the instant path really is
instant.
*Against:* wires into the streaming face first; `cli`, `bot` and the
wake-word face would not see gestures until separately connected.

### 4. As a skill the model can call

A `gesture` skill exposing `get_last_gesture()` over a 2-second window.

*For:* no plumbing at all — it rides the registry that already exists, and it
is what makes *"do that again"* or *"what is this?"* resolvable.
*Against:* pull, not push. It can answer about a gesture but can never trigger
anything on its own, so it complements routes 1–3 rather than replacing them.

### 5. In the browser, with MediaPipe Tasks for JavaScript

The HUD already owns the camera permission path and talks over `/ws/voice`.

*For:* no Python CV dependency at all, and it would work inside `jarvis app`
and on a phone; sidesteps the Linux/3.13 mediapipe gap entirely.
*Against:* a second, diverging implementation in another language, and the
training/retraining loop in the guide is Python. Worth revisiting only if the
Python camera path proves painful.

**Recommendation: 3 for the event path, plus 4 for voice-and-gesture fusion,
reusing 1's vocabulary** so the HUD can display gestures without inventing a
second event shape.

## Open questions

1. **Which Python on Windows?** mediapipe 1.5.0 publishes a
   `py3-none-win_amd64` wheel, so 3.11, 3.12 and 3.13 all work there. 3.12 is
   still the better choice overall because the `wakeword` extra needs ≤3.12.
2. **The development container cannot run mediapipe.** There is no mediapipe
   wheel for Linux + Python 3.13. Camera and landmark code can be written and
   reviewed here but only executed on the user's machine, so the pure-maths
   layer must be separable and testable without it.
3. **Camera index** — assumed `0` until confirmed.
4. **Gesture vocabulary** — not yet chosen; needed before Prompt 2.
5. **Which face gets gestures first** — assumed `jarvis stream` and the HUD,
   since those are the ones with a live conversation to interrupt.
6. The voice path has **not yet been run against live Deepgram** on real
   hardware, so gesture work proceeds in parallel with that still unverified.
