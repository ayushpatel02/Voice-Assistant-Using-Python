/**
 * Live voice in the browser.
 *
 * The browser supplies what a server process may not have: a microphone,
 * speakers and an unrestricted WebSocket. Everything else stays on the
 * server — the Deepgram sockets, the API key, the skills — so only audio
 * crosses `/ws/voice`, and whichever backend is configured (the composable
 * Flux stack or Deepgram's Voice Agent) works here unchanged.
 */
(function () {
  "use strict";

  // Requested rate; the real one is read back from the context and sent to
  // the server, which passes it to Flux rather than resampling.
  const PREFERRED_SAMPLE_RATE = 16000;

  /** Average loudness of an analyser, 0..1. */
  function levelOf(analyser) {
    if (!analyser) return 0;
    const bins = new Uint8Array(analyser.frequencyBinCount);
    analyser.getByteFrequencyData(bins);
    let total = 0;
    for (let i = 0; i < bins.length; i += 1) total += bins[i];
    return total / bins.length / 255;
  }

  /** Plays 16-bit PCM chunks back to back, and can be silenced instantly. */
  class PcmPlayer {
    constructor(sampleRate) {
      this.sampleRate = sampleRate;
      this.context = null;
      this.analyser = null;
      this.cursor = 0;
      this.sources = new Set();
    }

    /** True while audio is still scheduled to play. */
    get speaking() {
      return !!this.context && this.cursor > this.context.currentTime;
    }

    level() {
      return levelOf(this.analyser);
    }

    play(arrayBuffer) {
      const pcm = new Int16Array(arrayBuffer);
      if (!pcm.length) return;

      if (!this.context) {
        this.context = new (window.AudioContext || window.webkitAudioContext)();
        // Everything plays through the analyser, so the reactor can be driven
        // by the assistant's actual voice rather than a fake animation.
        this.analyser = this.context.createAnalyser();
        this.analyser.fftSize = 256;
        this.analyser.smoothingTimeConstant = 0.7;
        this.analyser.connect(this.context.destination);
        this.cursor = 0;
      }
      const context = this.context;

      // Declaring the buffer's own rate lets the graph resample it, so the
      // output rate need not match the device.
      const buffer = context.createBuffer(1, pcm.length, this.sampleRate);
      const channel = buffer.getChannelData(0);
      for (let i = 0; i < pcm.length; i += 1) channel[i] = pcm[i] / 0x8000;

      const source = context.createBufferSource();
      source.buffer = buffer;
      source.connect(this.analyser);

      // A small lead keeps consecutive chunks from under-running into clicks.
      const startAt = Math.max(context.currentTime + 0.02, this.cursor);
      source.start(startAt);
      this.cursor = startAt + buffer.duration;

      this.sources.add(source);
      source.onended = () => this.sources.delete(source);
    }

    /** Barge-in: abandon everything queued rather than letting it drain. */
    stop() {
      this.sources.forEach((source) => {
        try {
          source.stop();
        } catch (err) {
          /* already finished */
        }
      });
      this.sources.clear();
      this.cursor = 0;
    }

    async close() {
      this.stop();
      if (this.context) {
        await this.context.close();
        this.context = null;
      }
    }
  }

  class VoiceSession {
    /**
     * @param {object} options
     * @param {string} options.sessionId  Shares memory with the typed chat.
     * @param {function} options.onEvent  Receives {type, text, meta}.
     */
    constructor(options) {
      this.sessionId = options.sessionId;
      this.onEvent = options.onEvent || function () {};
      this.socket = null;
      this.stream = null;
      this.context = null;
      this.node = null;
      this.player = null;
      this.inputAnalyser = null;
      this.running = false;
    }

    /** Live loudness of both directions, 0..1, for the visualiser. */
    levels() {
      return {
        input: levelOf(this.inputAnalyser),
        output: this.player ? this.player.level() : 0,
      };
    }

    /** Frequency bins of whichever side is making sound. */
    spectrum(bars) {
      const analyser = this.player && this.player.speaking
        ? this.player.analyser
        : this.inputAnalyser;
      const out = new Array(bars).fill(0);
      if (!analyser) return out;
      const bins = new Uint8Array(analyser.frequencyBinCount);
      analyser.getByteFrequencyData(bins);
      const per = Math.max(1, Math.floor(bins.length / bars));
      for (let b = 0; b < bars; b += 1) {
        let total = 0;
        for (let i = 0; i < per; i += 1) total += bins[b * per + i] || 0;
        out[b] = total / per / 255;
      }
      return out;
    }

    get speaking() {
      return !!(this.player && this.player.speaking);
    }

    async start() {
      if (this.running) return;
      this.running = true;
      try {
        await this._start();
      } catch (err) {
        this.running = false;
        await this.stop();
        this.onEvent({ type: "error", text: String(err.message || err), meta: {} });
        throw err;
      }
    }

    async _start() {
      // Echo cancellation is not cosmetic here: without it the microphone
      // hears the assistant and Flux reads its own voice as the user starting
      // a turn, which fires a barge-in on every reply.
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });

      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      this.context = new AudioCtx({ sampleRate: PREFERRED_SAMPLE_RATE });
      if (this.context.state === "suspended") await this.context.resume();

      const ready = await this._connect(this.context.sampleRate);
      this.player = new PcmPlayer(ready.output_sample_rate);

      await this.context.audioWorklet.addModule("/voice-worklet.js");
      this.node = new AudioWorkletNode(this.context, "jarvis-frame-processor", {
        numberOfInputs: 1,
        numberOfOutputs: 0,
        processorOptions: { frameBytes: ready.frame_bytes },
      });
      this.node.port.onmessage = (event) => {
        if (this.socket && this.socket.readyState === WebSocket.OPEN) {
          this.socket.send(event.data.buffer);
        }
      };
      const source = this.context.createMediaStreamSource(this.stream);
      source.connect(this.node);
      // A second tap for the UI. Deliberately not connected to the output —
      // that would feed the microphone straight back to the speakers.
      this.inputAnalyser = this.context.createAnalyser();
      this.inputAnalyser.fftSize = 512;
      this.inputAnalyser.smoothingTimeConstant = 0.6;
      source.connect(this.inputAnalyser);

      this.onEvent({ type: "ready", text: "", meta: ready });
    }

    /** Open the socket, send the hello, and resolve once the server is ready. */
    _connect(sampleRate) {
      const scheme = location.protocol === "https:" ? "wss" : "ws";
      const socket = new WebSocket(`${scheme}://${location.host}/ws/voice`);
      socket.binaryType = "arraybuffer";
      this.socket = socket;

      return new Promise((resolve, reject) => {
        let settled = false;

        socket.onopen = () => {
          socket.send(
            JSON.stringify({ sample_rate: sampleRate, session_id: this.sessionId })
          );
        };

        socket.onmessage = (event) => {
          if (typeof event.data !== "string") {
            if (this.player) this.player.play(event.data);
            return;
          }
          const message = JSON.parse(event.data);

          if (!settled) {
            settled = true;
            if (message.type === "ready") {
              resolve(message);
            } else {
              reject(new Error(message.text || "the server would not start voice"));
            }
            return;
          }

          // The agent is being talked over: drop what is queued at once.
          if (message.type === "barge_in" && this.player) this.player.stop();
          this.onEvent(message);
        };

        socket.onerror = () => {
          if (!settled) {
            settled = true;
            reject(new Error("could not reach /ws/voice"));
          }
        };

        socket.onclose = () => {
          if (!settled) {
            settled = true;
            reject(new Error("the voice socket closed before it was ready"));
          } else if (this.running) {
            this.running = false;
            this.onEvent({ type: "closed", text: "", meta: {} });
          }
        };
      });
    }

    async stop() {
      this.running = false;
      if (this.node) {
        this.node.port.onmessage = null;
        this.node.disconnect();
        this.node = null;
      }
      if (this.stream) {
        this.stream.getTracks().forEach((track) => track.stop());
        this.stream = null;
      }
      if (this.context) {
        await this.context.close();
        this.context = null;
      }
      if (this.player) {
        await this.player.close();
        this.player = null;
      }
      if (this.socket) {
        if (this.socket.readyState === WebSocket.OPEN) this.socket.close();
        this.socket = null;
      }
    }
  }

  window.JarvisVoice = { VoiceSession, PcmPlayer };
})();
