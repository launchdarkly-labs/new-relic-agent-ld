// The wall. Dots come from the shop event stream, rollout status from LaunchDarkly.
// A rollback is drawn only when the server reports phase CAUGHT, which it enters only when
// LaunchDarkly reports the release as reverted for a regression.
(function () {
  "use strict";

  const css = getComputedStyle(document.documentElement);
  const color = (name) => css.getPropertyValue(name).trim();
  const COLORS = [color("--dot-v1"), color("--dot-v2"), color("--dot-slow"), color("--dot-error")];
  const RIPPLE = color("--dot-ripple");
  const PHONE = color("--dot-phone");
  const BACKDROP = color("--ld-black");
  const PULSE_MS = 450;
  const RIPPLE_MS = 2200;

  const FAILURE_LABELS = {
    latency: "a slow query",
    "5xx": "a bad deploy",
    error: "an unhandled exception",
    none: "a good release",
  };
  const STATUS_LABELS = {
    pending: "Starting",
    in_progress: "Rolling out",
    waiting: "Waiting",
    completed: "Completed",
    reverted: "Rolled back",
  };

  const el = (id) => document.getElementById(id);
  const canvas = el("dots");
  const ctx = canvas.getContext("2d");

  let states = new Uint8Array(0);
  let changedAt = new Float64Array(0);
  let count = 0;
  let phones = new Map(); // dot index -> nickname
  let layout = { cols: 1, rows: 1, cell: 10, ox: 0, oy: 0 };
  let round = { phase: "IDLE", counts: {} };
  // Never in the past by default: a ripple is drawn only after the server reports CAUGHT.
  let rippleStart = -Infinity;
  let phoneSignature = "";
  let dirty = true;

  function ensure(n) {
    if (n <= states.length) return;
    const size = Math.max(n, states.length * 2, 256);
    const s = new Uint8Array(size);
    s.set(states);
    states = s;
    const c = new Float64Array(size);
    c.set(changedAt);
    changedAt = c;
  }

  function resize() {
    const rect = canvas.parentElement.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.max(1, Math.floor(rect.width * dpr));
    canvas.height = Math.max(1, Math.floor(rect.height * dpr));
    computeLayout();
    dirty = true;
  }

  function computeLayout() {
    const w = canvas.width;
    const h = canvas.height;
    const n = Math.max(count, 1);
    let cols = Math.ceil(Math.sqrt((n * w) / h));
    let rows = Math.ceil(n / cols);
    while (cols > 1 && (cols - 1) * rows >= n) cols -= 1;
    const cell = Math.min(w / cols, h / rows);
    layout = {
      cols,
      rows,
      cell,
      ox: (w - cell * cols) / 2,
      oy: (h - cell * rows) / 2,
    };
  }

  function draw(now) {
    const animating = now - rippleStart < RIPPLE_MS;
    let pulsing = false;
    const { cols, cell, ox, oy } = layout;
    const baseR = cell * 0.36;
    ctx.clearRect(0, 0, canvas.width, canvas.height);

    const cx = canvas.width / 2;
    const cy = canvas.height / 2;
    const maxR = Math.hypot(cx, cy);
    const rippleR = animating ? ((now - rippleStart) / RIPPLE_MS) * maxR : -1;
    const band = cell * 1.6;

    for (let s = 0; s < COLORS.length; s += 1) {
      ctx.fillStyle = COLORS[s];
      ctx.beginPath();
      for (let i = 0; i < count; i += 1) {
        if (states[i] !== s) continue;
        const x = ox + ((i % cols) + 0.5) * cell;
        const y = oy + (Math.floor(i / cols) + 0.5) * cell;
        let r = baseR;
        const age = now - changedAt[i];
        if (age < PULSE_MS) {
          r = baseR * (1 + 0.5 * Math.sin((age / PULSE_MS) * Math.PI));
          pulsing = true;
        }
        if (rippleR >= 0 && Math.abs(Math.hypot(x - cx, y - cy) - rippleR) < band) continue;
        ctx.moveTo(x + r, y);
        ctx.arc(x, y, r, 0, Math.PI * 2);
      }
      ctx.fill();
    }

    if (rippleR >= 0) {
      ctx.fillStyle = RIPPLE;
      ctx.beginPath();
      for (let i = 0; i < count; i += 1) {
        const x = ox + ((i % cols) + 0.5) * cell;
        const y = oy + (Math.floor(i / cols) + 0.5) * cell;
        if (Math.abs(Math.hypot(x - cx, y - cy) - rippleR) >= band) continue;
        ctx.moveTo(x + baseR * 1.25, y);
        ctx.arc(x, y, baseR * 1.25, 0, Math.PI * 2);
      }
      ctx.fill();
    }

    if (phones.size) {
      // Phones get a white ring here. Their nicknames are in the strip below the grid.
      ctx.strokeStyle = PHONE;
      ctx.lineWidth = Math.max(2, cell * 0.14);
      ctx.beginPath();
      phones.forEach((nick, i) => {
        if (i >= count) return;
        const x = ox + ((i % cols) + 0.5) * cell;
        const y = oy + (Math.floor(i / cols) + 0.5) * cell;
        ctx.moveTo(x + baseR * 1.45, y);
        ctx.arc(x, y, baseR * 1.45, 0, Math.PI * 2);
      });
      ctx.stroke();
    }
    return animating || pulsing;
  }

  function frame(now) {
    if (dirty) {
      dirty = draw(now);
    }
    requestAnimationFrame(frame);
  }

  function metricLabel(key) {
    const k = key.toLowerCase();
    if (k.includes("latency")) return "Request latency";
    if (k.includes("5xx")) return "HTTP 5XX rate";
    if (k.includes("error")) return "HTTP error rate";
    if (k.includes("exception")) return "Exception rate";
    return key;
  }

  function bannerText(r) {
    switch (r.phase) {
      case "ARMED":
        return "Get ready";
      case "ROLLING":
        return "Shipping " + (FAILURE_LABELS[r.failure] || "a release");
      case "CAUGHT":
        return "Rolled back by LaunchDarkly";
      case "SHIPPED":
        return "Release shipped";
      case "TIMEOUT":
        return r.message || "Round ended by operator";
      case "RESETTING":
        return "Resetting for the next release";
      default:
        return "Ready for the next release";
    }
  }

  function setText(id, text) {
    const node = el(id);
    if (node.textContent !== text) node.textContent = text;
  }

  function renderRound(r) {
    const previous = round.phase;
    round = r;
    if (document.body.dataset.phase !== r.phase) document.body.dataset.phase = r.phase;
    if (r.phase === "CAUGHT" && previous === "ROLLING") {
      rippleStart = performance.now();
      dirty = true;
    }
    setText("banner", bannerText(r));

    // Nothing exists at LaunchDarkly until the countdown ends, so ARMED reads as idle too.
    const idle = r.phase === "IDLE" || r.phase === "RESETTING" || r.phase === "ARMED";
    const what =
      (FAILURE_LABELS[r.failure] || "a release") + (r.severity ? ", level " + r.severity : "");
    setText("player", !idle && r.initials ? r.initials + " shipped " + what : "");
    if (r.phase === "ARMED") {
      setText("countdown", String(Math.ceil((r.countdown_ms || 0) / 1000)));
      setText("armed-who", (r.initials || "Someone") + " is about to ship");
      setText("armed-what", what);
    }
    renderBoard(r.leaderboard || []);
    setText("timer", ((r.elapsed_ms || 0) / 1000).toFixed(1));
    const counts = r.counts || {};
    setText("affected", String(idle ? 0 : counts.affected || 0));
    setText("protected", String(idle ? 0 : counts.protected || 0));

    setText("ld-status", idle ? "No rollout running" : STATUS_LABELS[r.ld_status] || "Starting");
    const hasStep = !idle && r.step_index !== null && r.step_index !== undefined;
    setText("ld-step", hasStep ? "Step " + (r.step_index + 1) + " of " + r.step_count : "None");
    setText("ld-percent", idle ? "0%" : Math.round(r.allocation_pct || 0) + "%");
    const regressed = !idle && r.regressed_metric ? metricLabel(r.regressed_metric) : "None";
    setText("ld-regressed", regressed);
    el("ld-regressed").classList.toggle("hit", regressed !== "None");

    const list = el("ld-metrics");
    const statuses = idle ? {} : r.metric_statuses || {};
    const keys = Object.keys(statuses).sort();
    const signature = keys.map((k) => k + "=" + statuses[k]).join("|");
    if (list.dataset.signature !== signature) {
      list.dataset.signature = signature;
      list.replaceChildren(
        ...keys.map((k) => {
          const li = document.createElement("li");
          li.className = statuses[k] === "regressed" ? "regressed" : "ok";
          li.append(metricLabel(k));
          const status = document.createElement("span");
          status.textContent = statuses[k] === "regressed" ? "Regressed" : "Healthy";
          li.append(status);
          return li;
        })
      );
    }
  }

  const STATE_CLASS = ["v1", "v2", "slow", "err"];
  const VISIBLE_CHIPS = 12;
  const ROTATE_MS = 4000;

  // Phones on the new version or with a bad order are listed first. The rest rotate through
  // the remaining places, so every nickname gets its turn on the wall.
  function visiblePhones() {
    const all = Array.from(phones.entries());
    const busy = all.filter((e) => states[e[0]] !== 0).sort((a, b) => states[b[0]] - states[a[0]]);
    const calm = all.filter((e) => states[e[0]] === 0);
    const shown = busy.slice(0, VISIBLE_CHIPS);
    const room = VISIBLE_CHIPS - shown.length;
    if (room > 0 && calm.length) {
      const pages = Math.ceil(calm.length / room);
      const page = Math.floor(Date.now() / ROTATE_MS) % pages;
      shown.push(...calm.slice(page * room, page * room + room));
    }
    return shown;
  }

  function renderPhones() {
    const strip = el("phones");
    const entries = visiblePhones();
    const signature = entries.map((e) => e[0] + ":" + e[1] + ":" + states[e[0]]).join("|");
    if (strip.dataset.signature !== signature) {
      strip.dataset.signature = signature;
      strip.replaceChildren(
        ...entries.map(([idx, nick]) => {
          const chip = document.createElement("span");
          chip.className = "chip";
          const dot = document.createElement("i");
          dot.className = "dot ring " + (STATE_CLASS[states[idx]] || "v1");
          chip.append(dot, nick);
          return chip;
        })
      );
    }
    setText("phone-count", phones.size === 1 ? "1 phone" : phones.size + " phones");
  }

  const SLOW_MS = 300;

  function renderNewRelic(nr) {
    if (!nr) return;
    const byVariation = {};
    (nr.rows || []).forEach((row) => {
      byVariation[row.variation] = row;
    });
    document.querySelectorAll(".nr-version").forEach((block) => {
      const row = nr.connected ? byVariation[block.dataset.variation] : null;
      const p95 = block.querySelector('[data-field="p95"]');
      const err = block.querySelector('[data-field="err"]');
      const count = block.querySelector('[data-field="count"]');
      if (!row || !row.requests) {
        [p95, err].forEach((node) => {
          node.textContent = nr.connected ? "No traffic" : "No data";
          node.className = "value empty";
        });
        count.textContent = "";
        return;
      }
      p95.textContent = row.p95_ms === null ? "No data" : Math.round(row.p95_ms) + " ms";
      p95.className = "value" + (row.p95_ms !== null && row.p95_ms >= SLOW_MS ? " slow" : "");
      err.textContent = row.error_pct.toFixed(row.error_pct >= 10 ? 0 : 1) + "%";
      err.className = "value" + (row.error_pct >= 1 ? " bad" : "");
      count.textContent = row.requests.toLocaleString("en-US") + " sampled requests";
    });
    let status;
    if (nr.connected) {
      status = "Last " + nr.window_s + " seconds in New Relic. Updated " + Math.round(nr.age_s || 0) + " s ago.";
    } else {
      status = nr.error || "Waiting for New Relic";
    }
    setText("nr-status", status);
  }

  // Replay mode: the badge is driven only by the server's replay marker on each message.
  function renderReplay(replay) {
    const on = Boolean(replay);
    document.body.classList.toggle("replay", on);
    el("replay-badge").hidden = !on;
    if (on) {
      const when = replay.recorded_at ? new Date(replay.recorded_at) : null;
      const text = when && !isNaN(when)
        ? "Recorded " + when.toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })
        : "Not live";
      setText("replay-when", text);
    }
  }

  function renderBoard(entries) {
    const list = el("board");
    const signature = JSON.stringify(entries.slice(0, 3));
    if (list.dataset.signature === signature) return;
    list.dataset.signature = signature;
    if (!entries.length) {
      const li = document.createElement("li");
      li.className = "empty";
      li.textContent = "No release has been caught yet. Be the first.";
      list.replaceChildren(li);
      return;
    }
    list.replaceChildren(
      ...entries.slice(0, 3).map((entry, i) => {
        const li = document.createElement("li");
        const cells = [
          ["n", String(i + 1)],
          ["who", entry.initials],
          ["", (FAILURE_LABELS[entry.failure] || entry.failure).replace(/^an? /, "")],
          ["", (entry.time_ms / 1000).toFixed(1) + " s"],
          ["", entry.affected + " affected"],
        ];
        cells.forEach(([cls, text]) => {
          const span = document.createElement("span");
          if (cls) span.className = cls;
          span.textContent = text;
          li.append(span);
        });
        return li;
      })
    );
  }

  function applyCount(n) {
    if (n === count) return;
    ensure(n);
    count = n;
    computeLayout();
    setText("user-count", n.toLocaleString("en-US") + " users");
    dirty = true;
  }

  function onMessage(msg) {
    const now = performance.now();
    if (msg.t === "hello") {
      const users = msg.users;
      count = 0;
      ensure(users.n);
      for (let i = 0; i < users.n; i += 1) states[i] = users.s.charCodeAt(i);
      rippleStart = -Infinity;
      round = { phase: "IDLE", counts: {} };
      phones = new Map(users.p || []);
      phoneSignature = "";
      applyCount(users.n);
      dirty = true;
    } else if (msg.t === "tick") {
      applyCount(msg.n);
      const c = msg.c;
      for (let i = 0; i < c.length; i += 2) {
        const idx = c[i];
        if (idx >= states.length) ensure(idx + 1);
        states[idx] = c[i + 1];
        changedAt[idx] = now;
      }
      if (c.length) dirty = true;
      if (msg.p) {
        const signature = JSON.stringify(msg.p);
        if (signature !== phoneSignature) {
          phoneSignature = signature;
          phones = new Map(msg.p);
          dirty = true;
        }
      }
    }
    renderReplay(msg.replay);
    if (msg.round) renderRound(msg.round);
    if (msg.nr !== undefined) renderNewRelic(msg.nr);
    renderPhones();
  }

  let retry = 500;
  function connect() {
    const scheme = location.protocol === "https:" ? "wss://" : "ws://";
    const ws = new WebSocket(scheme + location.host + "/ws/wall");
    ws.onopen = () => {
      retry = 500;
      el("conn").textContent = "Connected";
      el("conn").classList.add("live");
    };
    ws.onmessage = (e) => onMessage(JSON.parse(e.data));
    ws.onclose = () => {
      el("conn").textContent = "Reconnecting";
      el("conn").classList.remove("live");
      setTimeout(connect, retry);
      retry = Math.min(retry * 2, 5000);
    };
    ws.onerror = () => ws.close();
  }

  window.addEventListener("resize", resize);
  if (window.ResizeObserver) new ResizeObserver(resize).observe(canvas.parentElement);
  resize();
  requestAnimationFrame(frame);
  connect();
})();
