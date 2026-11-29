/**
 * J.A.R.V.I.S HUD.
 *
 * Plain JavaScript on purpose: this is the UI the desktop window loads, so it
 * must work with no network, no bundler and no framework download. The whole
 * interface is a few hundred lines and a canvas.
 *
 * The reactor is driven by real audio. While you speak it follows the
 * microphone; while the assistant speaks it follows the output. Nothing here
 * animates on a timer pretending to listen.
 */
(function () {
  "use strict";

  var SESSION_ID = Math.random().toString(36).slice(2);
  var BARS = 56;

  var STATE_LABEL = {
    idle: "standby",
    listening: "listening",
    thinking: "processing",
    speaking: "responding",
  };

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  // ── Reactor ───────────────────────────────────────────────────────────

  function Reactor(canvas, size) {
    this.canvas = canvas;
    this.size = size;
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = size * dpr;
    canvas.height = size * dpr;
    canvas.style.width = size + "px";
    canvas.style.height = size + "px";
    this.ctx = canvas.getContext("2d");
    this.ctx.scale(dpr, dpr);

    this.time = 0;
    this.state = "idle";
    this.level = 0;
    this.bars = new Array(BARS).fill(0);
    this.target = new Array(BARS).fill(0);
  }

  Reactor.prototype.palette = function () {
    return this.state === "thinking"
      ? { main: "46, 230, 255", accent: "255, 179, 71" }
      : { main: "46, 230, 255", accent: "46, 230, 255" };
  };

  Reactor.prototype.ring = function (radius, width, alpha, dash, rotation, colour) {
    var c = this.ctx;
    c.save();
    c.rotate(rotation);
    c.beginPath();
    c.arc(0, 0, radius, 0, Math.PI * 2);
    c.strokeStyle = "rgba(" + colour + "," + alpha + ")";
    c.lineWidth = width;
    if (dash) c.setLineDash(dash);
    c.stroke();
    c.restore();
  };

  Reactor.prototype.draw = function () {
    var c = this.ctx;
    var half = this.size / 2;
    var colours = this.palette();
    var busy = this.state !== "idle";
    // Breathing when idle; audio-driven otherwise.
    var energy = busy ? this.level : 0.12 + 0.05 * Math.sin(this.time * 1.5);

    c.clearRect(0, 0, this.size, this.size);
    c.save();
    c.translate(half, half);

    var base = half * 0.3;

    // Outer dashed ring, slow.
    this.ring(half * 0.92, 1, 0.3, [2, 9], this.time * 0.22, colours.main);
    // Segmented ring, opposite direction and faster while busy.
    this.ring(
      half * 0.8, 2, 0.45,
      [this.size * 0.11, this.size * 0.055],
      -this.time * (busy ? 0.95 : 0.3),
      colours.main
    );
    // Thin fixed guide ring.
    this.ring(half * 0.62, 1, 0.22, null, 0, colours.main);

    // Frequency crown.
    for (var i = 0; i < BARS; i += 1) {
      var angle = (i / BARS) * Math.PI * 2 - Math.PI / 2;
      var magnitude = this.bars[i];
      var inner = half * 0.64;
      var outer = inner + magnitude * half * 0.26 + 1.2;
      c.beginPath();
      c.moveTo(Math.cos(angle) * inner, Math.sin(angle) * inner);
      c.lineTo(Math.cos(angle) * outer, Math.sin(angle) * outer);
      c.strokeStyle = "rgba(" + colours.accent + "," + (0.25 + magnitude * 0.7) + ")";
      c.lineWidth = 2;
      c.stroke();
    }

    // Processing sweep: one bright arc chasing round the guide ring.
    if (this.state === "thinking") {
      c.save();
      c.rotate(this.time * 3.1);
      c.beginPath();
      c.arc(0, 0, half * 0.62, 0, Math.PI * 0.42);
      c.strokeStyle = "rgba(" + colours.accent + ",0.95)";
      c.lineWidth = 3;
      c.stroke();
      c.restore();
    }

    // Core: a glowing disc that swells with the sound.
    var coreRadius = base * (1 + energy * 0.5);
    var glow = c.createRadialGradient(0, 0, 0, 0, 0, coreRadius * 2.5);
    glow.addColorStop(0, "rgba(" + colours.main + "," + (0.5 + energy * 0.45) + ")");
    glow.addColorStop(0.35, "rgba(" + colours.main + "," + (0.16 + energy * 0.22) + ")");
    glow.addColorStop(1, "rgba(" + colours.main + ",0)");
    c.beginPath();
    c.arc(0, 0, coreRadius * 2.5, 0, Math.PI * 2);
    c.fillStyle = glow;
    c.fill();

    c.beginPath();
    c.arc(0, 0, coreRadius, 0, Math.PI * 2);
    c.fillStyle = "rgba(" + colours.main + "," + (0.7 + energy * 0.3) + ")";
    c.fill();

    // Triangular core detail, a nod to the original.
    c.beginPath();
    for (var v = 0; v < 3; v += 1) {
      var a = (v / 3) * Math.PI * 2 - Math.PI / 2 + this.time * 0.5;
      var r = coreRadius * 0.52;
      if (v === 0) c.moveTo(Math.cos(a) * r, Math.sin(a) * r);
      else c.lineTo(Math.cos(a) * r, Math.sin(a) * r);
    }
    c.closePath();
    c.strokeStyle = "rgba(3, 7, 12, 0.75)";
    c.lineWidth = 2;
    c.stroke();

    c.restore();
  };

  Reactor.prototype.update = function (state, level, spectrum) {
    this.state = state;
    this.level += (level - this.level) * 0.22;
    for (var i = 0; i < BARS; i += 1) {
      var want = spectrum ? spectrum[i] : 0.04 + 0.03 * Math.sin(this.time * 2 + i * 0.4);
      this.bars[i] += (want - this.bars[i]) * 0.3;
    }
  };

  Reactor.prototype.start = function (sample) {
    var self = this;
    function frame() {
      self.time += 1 / 60;
      var reading = sample();
      self.update(reading.state, reading.level, reading.spectrum);
      self.draw();
      requestAnimationFrame(frame);
    }
    requestAnimationFrame(frame);
  };

  // ── HUD ───────────────────────────────────────────────────────────────

  function Hud(root) {
    this.awaiting = false;
    this.session = null;
    this.socket = null;
    this.typing = null;

    root.appendChild(el("div", "scanline"));

    var shell = el("div", "shell");

    var brand = el("div", "panel brand");
    brand.appendChild(el("div", "word", "J.A.R.V.I.S"));
    brand.appendChild(el("div", "sub", "just a rather very intelligent system"));
    shell.appendChild(brand);

    this.rail = el("aside", "panel rail");
    this.rail.appendChild(el("h2", null, "Capabilities"));
    shell.appendChild(this.rail);

    var main = el("div", "main");

    this.status = el("div", "panel statusbar");
    main.appendChild(this.status);

    this.stage = el("div", "stage");
    this.stage.dataset.state = "idle";
    var canvas = el("canvas", "reactor");
    this.stage.appendChild(canvas);
    this.label = el("div", "reactor-label", STATE_LABEL.idle);
    this.stage.appendChild(this.label);
    main.appendChild(this.stage);

    this.chat = el("div", "panel chat");
    main.appendChild(this.chat);
    shell.appendChild(main);

    var composer = el("div", "panel composer");
    this.liveBtn = el("button", "btn live", "◎ Live");
    this.liveBtn.title = "Talk continuously — interrupt whenever you like";
    this.input = el("input");
    this.input.placeholder = "Speak, or type a command…";
    var send = el("button", "btn", "Send");
    composer.appendChild(this.liveBtn);
    composer.appendChild(this.input);
    composer.appendChild(send);
    shell.appendChild(composer);

    root.appendChild(shell);

    this.reactor = new Reactor(canvas, 170);
    this.reactor.start(this.sample.bind(this));

    var self = this;
    send.onclick = function () { self.send(self.input.value); };
    this.input.onkeydown = function (e) { if (e.key === "Enter") self.send(self.input.value); };
    this.liveBtn.onclick = function () { self.toggleLive(); };

    this.setStatus({});
    this.connectChat();
    this.loadMeta();
    this.say("assistant", "Good day. All systems nominal — how may I help?");
  }

  Hud.prototype.state = function () {
    if (this.session && this.session.speaking) return "speaking";
    if (this.awaiting) return "thinking";
    if (this.session && this.session.running) return "listening";
    return "idle";
  };

  Hud.prototype.sample = function () {
    var state = this.state();
    if (this.stage.dataset.state !== state) {
      this.stage.dataset.state = state;
      this.label.textContent = STATE_LABEL[state];
    }
    if (!this.session) return { state: state, level: 0, spectrum: null };
    var levels = this.session.levels();
    return {
      state: state,
      level: state === "speaking" ? levels.output : levels.input,
      spectrum: this.session.spectrum(BARS),
    };
  };

  Hud.prototype.setStatus = function (info) {
    this.status.textContent = "";
    var pairs = [
      ["model", info.model || "…"],
      ["provider", info.provider || "…"],
      ["tools", info.tool_count == null ? "…" : String(info.tool_count)],
    ];
    for (var i = 0; i < pairs.length; i += 1) {
      this.status.appendChild(el("span", "k", pairs[i][0]));
      this.status.appendChild(el("span", "v", pairs[i][1]));
    }
    var right = el("span", "state");
    right.appendChild(el("i", "led"));
    right.appendChild(el("span", null, this.note || "online"));
    this.status.appendChild(right);
  };

  Hud.prototype.loadMeta = function () {
    var self = this;
    fetch("/api/info").then(function (r) { return r.json(); })
      .then(function (info) { self.info = info; self.setStatus(info); })
      .catch(function () {});
    fetch("/api/skills").then(function (r) { return r.json(); })
      .then(function (skills) {
        skills.forEach(function (skill, i) {
          var row = el("div", "skill");
          row.style.animationDelay = i * 22 + "ms";
          row.title = skill.description;
          row.appendChild(el("div", "n", skill.name));
          row.appendChild(el("div", "d", skill.description));
          self.rail.appendChild(row);
        });
      })
      .catch(function () {});
  };

  Hud.prototype.say = function (role, text, tools) {
    this.stage.classList.add("compact");
    var msg = el("div", "msg " + role);
    msg.appendChild(el("div", "who", role === "user" ? "You" : role === "system" ? "System" : "Jarvis"));
    var body = el("div", "body", text);
    if (tools && tools.length) {
      var chips = el("div", "chips");
      tools.forEach(function (t) { chips.appendChild(el("span", "chip", "⚙ " + t)); });
      body.appendChild(chips);
    }
    msg.appendChild(body);
    this.chat.appendChild(msg);
    this.chat.scrollTop = this.chat.scrollHeight;
    return msg;
  };

  Hud.prototype.showTyping = function (on) {
    if (on && !this.typing) {
      this.typing = el("div", "msg assistant");
      var body = el("div", "body");
      var dots = el("div", "typing");
      dots.appendChild(el("i")); dots.appendChild(el("i")); dots.appendChild(el("i"));
      body.appendChild(dots);
      this.typing.appendChild(body);
      this.chat.appendChild(this.typing);
      this.chat.scrollTop = this.chat.scrollHeight;
    } else if (!on && this.typing) {
      this.typing.remove();
      this.typing = null;
    }
  };

  // ── Typed chat ────────────────────────────────────────────────────────

  Hud.prototype.connectChat = function () {
    var self = this;
    var scheme = location.protocol === "https:" ? "wss" : "ws";
    var socket = new WebSocket(scheme + "://" + location.host + "/ws");
    socket.onmessage = function (event) {
      var data = JSON.parse(event.data);
      if (data.type === "reply") {
        self.awaiting = false;
        self.showTyping(false);
        self.say("assistant", data.reply, data.tools_used);
      }
    };
    this.socket = socket;
  };

  Hud.prototype.send = function (text) {
    var trimmed = (text || "").trim();
    if (!trimmed) return;
    this.input.value = "";
    this.say("user", trimmed);
    this.awaiting = true;
    this.showTyping(true);
    var payload = JSON.stringify({ message: trimmed, session_id: SESSION_ID });
    if (this.socket && this.socket.readyState === WebSocket.OPEN) {
      this.socket.send(payload);
      return;
    }
    var self = this;
    fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: payload,
    })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        self.awaiting = false;
        self.showTyping(false);
        self.say("assistant", data.reply, data.tools_used);
      })
      .catch(function () {
        self.awaiting = false;
        self.showTyping(false);
        self.say("system", "The assistant is unreachable.");
      });
  };

  // ── Live voice ────────────────────────────────────────────────────────

  Hud.prototype.toggleLive = function () {
    var self = this;
    if (this.session) {
      this.session.stop();
      this.session = null;
      this.awaiting = false;
      this.showTyping(false);
      this.liveBtn.classList.remove("on");
      this.liveBtn.textContent = "◎ Live";
      this.note = "online";
      this.setStatus(this.info || {});
      return;
    }
    if (!window.JarvisVoice || !navigator.mediaDevices) {
      this.say("system", "This browser cannot capture audio.");
      return;
    }
    var session = new window.JarvisVoice.VoiceSession({
      sessionId: SESSION_ID,
      onEvent: function (e) { self.onVoice(e); },
    });
    this.session = session;
    this.liveBtn.classList.add("on");
    this.liveBtn.textContent = "◉ Live";
    this.note = "connecting";
    this.setStatus(this.info || {});
    session.start().catch(function () {
      self.session = null;
      self.liveBtn.classList.remove("on");
      self.liveBtn.textContent = "◎ Live";
    });
  };

  Hud.prototype.onVoice = function (event) {
    if (event.type === "ready") {
      this.note = event.meta.backend + " · live";
      this.setStatus(this.info || {});
    } else if (event.type === "user_text") {
      this.say("user", event.text);
      this.awaiting = true;
    } else if (event.type === "tool") {
      this.pendingTools = (this.pendingTools || []).concat([event.text]);
    } else if (event.type === "agent_text") {
      var tools = this.pendingTools || [];
      this.pendingTools = [];
      this.awaiting = false;
      this.say("assistant", event.text, tools);
    } else if (event.type === "turn_end") {
      this.awaiting = false;
      var latency = (event.meta.latency || {}).total_latency;
      this.note = latency ? "live · " + latency + "s" : "live";
      this.setStatus(this.info || {});
    } else if (event.type === "error") {
      this.awaiting = false;
      this.say("system", event.text);
    } else if (event.type === "closed") {
      this.session = null;
      this.liveBtn.classList.remove("on");
      this.liveBtn.textContent = "◎ Live";
    }
  };

  window.JarvisHud = { Hud: Hud, Reactor: Reactor };
  document.addEventListener("DOMContentLoaded", function () {
    window.__hud = new Hud(document.getElementById("root"));
  });
})();
