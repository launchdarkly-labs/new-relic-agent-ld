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
  let phones = new Set();
  let layout = { cols: 1, rows: 1, cell: 10, ox: 0, oy: 0 };
  let round = { phase: "IDLE", counts: {} };
  // Never in the past by default: a ripple is drawn only after the server reports CAUGHT.
  let rippleStart = -Infinity;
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
      ctx.strokeStyle = PHONE;
      ctx.lineWidth = Math.max(1.5, cell * 0.09);
      ctx.beginPath();
      phones.forEach((i) => {
        if (i >= count) return;
        const x = ox + ((i % cols) + 0.5) * cell;
        const y = oy + (Math.floor(i / cols) + 0.5) * cell;
        ctx.moveTo(x + baseR * 1.35, y);
        ctx.arc(x, y, baseR * 1.35, 0, Math.PI * 2);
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

    const idle = r.phase === "IDLE" || r.phase === "RESETTING";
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
      ensure(users.n);
      for (let i = 0; i < users.n; i += 1) states[i] = users.s.charCodeAt(i);
      phones = new Set(users.p || []);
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
      if (msg.p && msg.p.length !== phones.size) {
        phones = new Set(msg.p);
        dirty = true;
      }
    }
    if (msg.round) renderRound(msg.round);
  }

  let retry = 500;
  function connect() {
    const scheme = location.protocol === "https:" ? "wss://" : "ws://";
    const ws = new WebSocket(scheme + location.host + "/ws/wall");
    ws.onopen = () => {
      retry = 500;
      el("conn").textContent = "Live";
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
