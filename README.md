# Jarvis — Cross-Platform LLM Voice + Chat Assistant

Jarvis is a modular, provider-agnostic AI assistant in the spirit of Tony Stark's
AI. An LLM understands what you ask in natural language and calls real **skills**
(tools) to get things done. The brain, the voice stack, and the OS layer are all
swappable via config, and every interface (CLI, voice, web, bot) plugs into one
shared core.

> **Status:** Phases 1–4 complete — the core brain, skill-plugin system, a typed
> CLI, a hands-free **voice mode** (wake word "Jarvis" + STT/TTS) with
> **launch-at-login autostart**, a **browser HUD** (React + FastAPI, tool trace,
> in-browser voice), and a **Telegram bot** all run on the same core.
>
> 📖 New here? Read **[docs/GUIDE.md](docs/GUIDE.md)** — a guided tour of how it
> all fits together and how to extend it.

## Architecture: one core, many faces

```
interfaces (cli · voice · web · bot)   ← thin adapters, just I/O
            │  call Assistant.handle(text) → Response
            ▼
core  (assistant · router · memory · session)
            │  router runs the LLM tool-call loop
   ┌────────┼─────────────┐
   ▼        ▼             ▼
 llm/     skills/      services/        platform/
(LiteLLM, (auto-       (sqlite store,   (Windows /
 swappable)discovered  scheduler,       macOS /
           plugins)    http)            Linux)
```

- **LLM-as-router, Python-as-executor:** the model only decides *which* tool to
  call with *what* arguments; deterministic Python does the work.
- **Provider-agnostic brain:** via [LiteLLM](https://docs.litellm.ai), the same
  code talks to Claude, OpenAI, Ollama, or a local model — chosen in config.
- **Skills are one-file drop-ins:** subclass `Skill` anywhere under
  `jarvis/skills/` and it's auto-discovered and exposed to the model.
- **Secrets only from the environment** (`.env`), never in code or config.

## Install

```bash
python -m pip install -e '.[full]'     # core + all v1 skills + LiteLLM
# or a minimal dev install:
python -m pip install -e '.[dev]'
```

Optional extras: `llm`, `knowledge`, `productivity`, `system`, `comms`, `voice`,
`wakeword`, `web`, `bots`, `desktop`.

#### Windows

```powershell
git clone https://github.com/ayushpatel02/Voice-Assistant-Using-Python.git
cd Voice-Assistant-Using-Python

py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -e ".[web,voice,desktop,llm,knowledge]"

Copy-Item .env.example .env   # then fill in your keys
.venv\Scripts\jarvis.exe app
```

Calling the interpreter inside `.venv` directly means there is nothing to
activate, nothing on PATH to get wrong, and no execution-policy prompt. To
work in the environment instead, activate it — but remember that activation
lasts only for that one window:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.venv\Scripts\Activate.ps1      # the prompt gains a (.venv) prefix
python -m pip install -e ".[wakeword]"
jarvis app
```

* **Use Python 3.12.** Everything above works on 3.13 too, but `wakeword`
  does not — and 3.12 avoids a build failure in one of pywebview's
  dependencies. Get it from python.org and tick "Add python.exe to PATH".
* **No PortAudio install is needed.** Unlike Linux, the Windows `sounddevice`
  wheel ships PortAudio itself.
* **Quote the extras**: PowerShell treats bare `[ ]` specially, so write
  `".[web,voice]"`, not `.[web,voice]`.
* **"The term 'pip' is not recognized"** means the virtual environment is not
  active in *this* window — activation does not persist between windows, and
  a bare `pip` only resolves when something is on PATH. Use
  `.venv\Scripts\python.exe -m pip ...`, which always works, or activate
  again. `python -m pip` is also safer than `pip` everywhere, because it uses
  the interpreter you actually named.
* If activating the venv is refused, allow it for this window only:
  `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`.
* `jarvis app` uses the **WebView2** runtime, which ships with Windows 11 and
  current Windows 10. Without it the app falls back to a chromeless Edge or
  Chrome window, so it still works.
* Allow the microphone the first time Windows asks, or afterwards under
  Settings → Privacy & security → Microphone.

> **`wakeword` needs Python 3.11 or 3.12.** openWakeWord depends on
> `tflite-runtime`, which publishes no wheels for Python 3.13, so it is a
> separate extra rather than part of `[voice]`. Only `jarvis voice` uses it —
> `jarvis stream` and the browser listen continuously and let Flux detect the
> end of a turn, so they install and run on any supported Python.

## Configure

1. Copy `.env.example` to `.env` and fill in the keys you want (LLM provider key,
   and any skill keys like `OPENWEATHER_API_KEY`). For email, use a Gmail
   **App Password**, not your account password.
2. Non-secret choices (which model, voice, enabled skills) live in
   `jarvis/config/defaults.toml`. Override any value with a `JARVIS_*` env var,
   e.g. `JARVIS_LLM_MODEL=gpt-4o`, or point `JARVIS_CONFIG` at your own TOML file.

No API key handy? Run with the offline echo brain to try the plumbing:

```bash
JARVIS_LLM_PROVIDER=fake python -m jarvis
```

## Run

```bash
jarvis                 # typed CLI chat (default)
jarvis web             # browser HUD at http://127.0.0.1:8765
jarvis voice           # hands-free: say "Jarvis", then speak your command
jarvis bot             # Telegram bot (needs TELEGRAM_BOT_TOKEN)
jarvis --allow-power   # also permit shutdown/restart/logout actions
jarvis version
```

### Desktop app — no terminal

```bash
jarvis app
```

A native window onto the assistant. Three strategies are tried in order, so it
works whatever you have installed:

| | Needs | Gives |
|---|---|---|
| **pywebview** | `pip install -e '.[desktop]'` | A real OS window using the system webview — and a double-clickable `.app`/`.exe` via PyInstaller |
| **Chromeless Chrome/Edge** | nothing | An app window (`--app=`), its own profile, no tabs or address bar |
| **Default browser** | nothing | Always works |

Why pywebview rather than Electron or Tauri: this project is Python and the UI
is already HTML, so the window is the only missing piece. Electron would bundle
a second Chromium and a JavaScript build chain; Tauri would add Rust. pywebview
uses the webview the OS already ships — on macOS and Windows it needs nothing
extra. On Linux it also wants PyGObject and WebKitGTK from the system package
manager, which is exactly why it is optional and why the fallbacks exist.

The server binds loopback on a free port inside the same process, so there is
nothing to start first and nothing left listening afterwards.

To make it double-clickable:

```bash
pip install pyinstaller && pyinstaller --noconfirm --windowed --name Jarvis \
  --add-data "jarvis/interfaces/web/static:jarvis/interfaces/web/static" \
  --add-data "jarvis/config/defaults.toml:jarvis/config" \
  -c "from jarvis.interfaces.desktop import run_app; run_app()"
```

### Web UI

```bash
pip install -e '.[web]'
jarvis web             # open the printed URL in your browser
```

A dark **Iron-Man-style HUD**: a capabilities sidebar, a chat that shows 🔧
**tool-trace chips** (so you can see which skills the brain invoked), a mic
button for **in-browser voice** (Web Speech API), and a toggle to have replies
spoken back. Built with React + JSX served straight from FastAPI — no build step.

### Telegram bot

```bash
# 1. Create a bot with @BotFather, copy the token into .env:
#    TELEGRAM_BOT_TOKEN=123:ABC
#    (optional) TELEGRAM_OWNER_ID=...  -> only you can use it
jarvis bot             # long-polls Telegram; message your bot
```

Reach Jarvis from your phone. Each chat keeps its own conversation memory, and
`/help`, `/reset`, and `/whoami` are built in. The transport is pure standard
library — no extra dependency beyond a bot token.

### Voice mode

Install the voice extras (needs PortAudio on the system), then run `jarvis voice`:

```bash
pip install -e '.[voice,wakeword]'   # mic + local STT/TTS + wake word
# Linux may need: sudo apt-get install portaudio19-dev
jarvis voice
```

Say **"Jarvis"** to wake it, then speak. STT (faster-whisper), TTS (edge-tts),
and the wake-word backend (openWakeWord; Porcupine optional) are all chosen in
`jarvis/config/defaults.toml` and swappable — e.g. set `tts = "elevenlabs"` for
a cinematic voice (with `ELEVENLABS_API_KEY`).

### Streaming voice — continuous, with barge-in

`jarvis voice` waits for "Jarvis", then takes one turn at a time. `jarvis stream`
keeps the microphone open and lets you talk **over** the assistant:

```bash
pip install -e '.[voice]'
jarvis stream
```

Two architectures sit behind one `VoiceBackend` seam, chosen by
`voice.backend` in `defaults.toml`, so they can be compared on real audio:

| `backend` | Who runs the conversation | Trade |
|---|---|---|
| `composable` (default) | **We do.** Flux STT → our `Router` → Flux TTS | One shared core and one memory behind every face |
| `agent` | **Deepgram does**, via the Voice Agent API | Far more polish, but the voice face gets its own conversation state |

Both listen with **Flux STT**, whose end-of-turn detection lives inside the
model rather than in a separate VAD — the slowest stage of a cascaded voice
pipeline — and both speak with **Flux TTS**, which reports what the user
actually heard when interrupted.

Each turn prints a latency line, which is what makes the two comparable.

```toml
[voice]
backend = "agent"                  # or "composable"
# eager_eot_threshold = 0.5        # speculative replies: faster, costs more
```

Irreversible skills (`send_email`, `shutdown_computer`, `restart_computer`,
`logout`) are marked `mutates=True` and declared to Deepgram with
`defer_until_eot`, because the Voice Agent dispatches function calls *before*
speech-to-text confirms you finished speaking. A half-heard sentence must
never send mail.

### Voice in the browser

The HUD can hold the audio itself. Open it, hit **◉ Live**, and talk — a
browser has a microphone, speakers and an unrestricted WebSocket, which a
server shell may not.

Only audio crosses `/ws/voice`. The Deepgram sockets, the API key and the
skills all stay on the server, so **either** backend works from the browser
through one implementation rather than reimplementing one in JavaScript. The
browser reports the sample rate its `AudioContext` actually produces and Flux
is configured to match, so nothing is resampled.

Three static files do it, with no build step: `voice-worklet.js` frames the
microphone into 80 ms chunks of 16-bit PCM on the audio thread, `voice.js`
owns the socket and a player that *abandons* queued audio on barge-in rather
than draining it, and `app.jsx` adds the button.

Echo cancellation is requested deliberately. Without it the microphone hears
the assistant, Flux reads its own voice as the user starting a turn, and every
reply interrupts itself.

`GET /api/voice/token` mints a 30-second Deepgram JWT. The browser does not
need it in this design — it is there for the case where the HUD is served from
a different machine than the one holding the key, so the browser can talk to
Deepgram directly.

> Anything that can reach that endpoint can spend your Deepgram credits. The
> server binds loopback by default; keep it that way unless you add auth.

### Auto-start at login

Make Jarvis boot with your machine and always listen for "Jarvis":

```bash
jarvis autostart install     # systemd user service / launchd agent / Task Scheduler
jarvis autostart status
jarvis autostart uninstall
```

## Skills shipped in v1

| Area | Tools |
|---|---|
| Knowledge & web | `get_time`, `get_date`, `wikipedia_summary`, `web_search`, `get_weather`*, `get_news`* |
| Productivity | `add_note`, `list_notes`, `clear_notes`, `add_reminder`, `list_reminders`, `set_timer` |
| System control | `open_app`, `open_website`, `set_volume`, `set_brightness`, `shutdown_computer`†, `restart_computer`†, `logout`† |
| Comms & media | `send_email`*, `play_music` |

\* needs an API key/credentials (auto-disabled until configured).
† disabled unless you pass `--allow-power`.

## Test

```bash
python -m pytest
```

The suite runs with no network, no microphone, and no API keys — a `ScriptedLLMProvider`
and a `FakePlatform` stand in for the model and the OS.

## Roadmap

- **Phase 2 — Voice + autostart** ✅ wake word "Jarvis", pluggable STT/TTS, and
  launch-at-login (systemd / launchd / Task Scheduler).
- **Phase 3 — Web UI** ✅ React HUD over FastAPI: tool trace, capabilities
  sidebar, in-browser voice.
- **Phase 4 — Messaging bot** ✅ Telegram face on the shared core
  (per-chat memory, access control). A Discord adapter slots in the same way.

## Adding a skill

Create a file under `jarvis/skills/<area>/` with a `Skill` subclass that returns
`Tool`s from `tools()`. That's it — no registration step. See
`jarvis/skills/knowledge/datetime_skill.py` for the smallest example.
