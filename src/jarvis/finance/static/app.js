(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const actions = [...document.querySelectorAll("[data-action]")];
  const state = {
    token: "",
    session: 0,
    connected: false,
    busy: false,
    fetching: false,
    refreshRequired: false,
    revision: 0,
    timer: null,
    quote: "",
    status: null,
    ticks: [],
    trades: [],
  };

  const actionLabels = {
    start: "Automation started.",
    pause: "Automation paused.",
    stop: "Emergency stop requested. Trading remains disabled until explicitly rearmed.",
    rearm: "Rearmed to paused. Automation is not running; daily loss limits are unchanged.",
    tick: "Market tick completed.",
  };

  function setText(id, value) { $(id).textContent = value; }
  function displayValue(value) {
    if (value === null || typeof value === "undefined" || value === "") return "—";
    return String(value);
  }
  function number(value) {
    if (value === null || value === "" || typeof value === "boolean") return NaN;
    const n = Number(value);
    return Number.isFinite(n) ? n : NaN;
  }
  function amount(value, currency = state.quote) {
    const n = number(value);
    if (!Number.isFinite(n)) return "—";
    const decimals = n !== 0 && Math.abs(n) < 1 ? 8 : 2;
    const formatted = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: decimals }).format(n);
    const labels = { INR: "₹", USD: "$", EUR: "€", GBP: "£" };
    if (Object.prototype.hasOwnProperty.call(labels, currency)) {
      return n < 0 ? "-" + labels[currency] + formatted.slice(1) : labels[currency] + formatted;
    }
    return currency ? formatted + " " + currency : formatted;
  }
  function units(value) {
    const n = number(value);
    return Number.isFinite(n) ? new Intl.NumberFormat("en-IN", { maximumFractionDigits: 12 }).format(n) : "—";
  }
  function timestamp(value) {
    if (value === null || value === "" || typeof value === "undefined") return null;
    const numeric = typeof value === "number" || /^[0-9]+(?:\.[0-9]+)?$/.test(String(value));
    const n = numeric ? Number(value) : NaN;
    const date = new Date(numeric ? (n < 1e11 ? n * 1000 : n) : String(value));
    return Number.isFinite(date.getTime()) ? date : null;
  }
  function timeLabel(value, short = false) {
    const date = timestamp(value);
    if (!date) return "—";
    const options = short
      ? { hour: "2-digit", minute: "2-digit", hour12: false }
      : { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false };
    return date.toLocaleString(undefined, options);
  }
  function labelize(value) {
    const str = String(value || "").replace(/_/g, " ").replace(/-/g, " ");
    return str ? str[0].toUpperCase() + str.slice(1) : "—";
  }
  function signed(id, value) {
    setText(id, amount(value));
    const node = $(id), n = number(value);
    node.classList.toggle("positive", n > 0);
    node.classList.toggle("negative", n < 0);
  }
  function message(text, error = false) {
    const node = $("message");
    node.textContent = text || "";
    node.classList.toggle("error", error);
    node.hidden = !text;
  }
  function serviceError(text) {
    const node = $("service-warning");
    node.textContent = text ? "Market service: " + text : "";
    node.hidden = !text;
  }
  function connected(value) {
    state.connected = value;
    const status = $("connection-status");
    status.classList.toggle("online", value);
    status.replaceChildren();
    $("token").placeholder = value ? "Connected (held in memory)" : "Enter local token";
    const indicator = document.createElement("span");
    indicator.className = "indicator";
    status.append(indicator, document.createTextNode(value ? " Connected" : " Disconnected"));
    $("disconnect-button").hidden = !value;
  }
  function clearDisplay() {
    state.status = null;
    state.ticks = [];
    state.trades = [];
    state.quote = "";
    setText("engine-state", "Offline");
    $("engine-state").removeAttribute("data-state");
    setText("control-state", "Offline");
    $("control-state").removeAttribute("data-state");
    setText("market-source", "Market source unavailable");
    setText("symbol", "Price history");
    setText("last-price", "—");
    setText("poll-info", "Connect to view the polling interval.");
    setText("position-quantity", "Quantity unavailable");
    $("halt-reason").hidden = true;
    ["equity","cash","position-value","fee-total"].forEach((id) => setText(id, "—"));
    ["total-pnl","daily-pnl","realized-pnl","unrealized-pnl"].forEach((id) => signed(id, null));
    setText("trade-count", "— trades");
    setText("last-updated", "Not synced");
    setText("ledger-summary", "Trade records will appear here after the simulation executes.");
    renderLimits({});
    renderTrades();
    renderActivity();
    drawChart();
    serviceError("");
    updateButtons();
  }
  function updateButtons() {
    const current = state.status && state.status.state;
    for (const button of actions) {
      const name = button.dataset.action;
      const stopped = current === "stopped" || current === "halted";
      let allowed = false;
      if (name === "start") allowed = current === "paused";
      if (name === "pause") allowed = current === "running";
      if (name === "tick") allowed = current === "running" || current === "paused";
      if (name === "stop") allowed = current === "running" || current === "paused";
      if (name === "rearm") {
        allowed = stopped;
        button.hidden = !stopped;
      }
      button.disabled = !state.connected || state.busy || state.refreshRequired || !allowed;
      button.setAttribute("aria-busy", state.busy && button.dataset.pending === "true" ? "true" : "false");
    }
  }

  // All financial values are calculated by the engine. Client formatting is display only.
  function renderStatus(data) {
    if (!data || data.mode !== "paper") {
      throw new Error("Unexpected trading mode. This console accepts paper trading only.");
    }
    state.status = data;
    state.quote = data.quote_currency || "";
    const engineState = ["running", "paused", "halted", "stopped"].includes(data.state) ? data.state : "unknown";
    setText("engine-state", labelize(engineState));
    setText("control-state", labelize(engineState));
    $("engine-state").dataset.state = engineState;
    $("control-state").dataset.state = engineState;
    const source = data.source === "coindcx" ? "CoinDCX public market data"
      : data.source === "demo" ? "Offline demo feed" : displayValue(data.source);
    setText("market-source", source);
    setText("symbol", data.symbol ? String(data.symbol) : "Price history");
    const halt = $("halt-reason");
    halt.hidden = !data.halt_reason;
    halt.textContent = data.halt_reason ? String(data.halt_reason) : "";
    setText("poll-info", Number.isFinite(number(data.poll_seconds)) ? "Market polling every " + data.poll_seconds + " seconds while running." : "Polling interval unavailable.");
    setText("equity", amount(data.equity));
    setText("cash", amount(data.cash));
    setText("position-value", amount(data.position_value));
    setText("position-quantity", data.quantity !== null && typeof data.quantity !== "undefined" ? "Quantity " + units(data.quantity) : "Quantity unavailable");
    setText("last-price", amount(data.price));
    signed("total-pnl", data.total_pnl);
    signed("daily-pnl", data.daily_pnl);
    signed("realized-pnl", data.realized_pnl);
    signed("unrealized-pnl", data.unrealized_pnl);
    setText("fee-total", amount(data.fee_total));
    setText("trade-count", displayValue(data.trades_count) + " simulated trades");
    serviceError(data.service_error || "");
    renderLimits(data.limits || {});
    updateButtons();
  }

  function renderLimits(limits) {
    const list = $("risk-limits");
    list.replaceChildren();
    const entries = typeof limits === "object" && limits !== null ? Object.entries(limits).filter(([key]) => !["symbol","quote_currency"].includes(key)) : [];
    if (!entries.length) {
      entries.push(["risk_configuration", "Unavailable"]);
    }
    for (const [key, value] of entries.slice(0, 24)) {
      const row = document.createElement("div");
      const dt = document.createElement("dt");
      dt.textContent = labelize(key);
      const dd = document.createElement("dd");
      const normalizedKey = key.toLowerCase();
      if (typeof value === "object" && value !== null) {
        dd.textContent = Array.isArray(value) ? value.map(String).join(", ") : "Configured";
      } else if (["order_fraction","max_exposure","max_daily_loss","fee_rate","slippage_rate"].includes(normalizedKey) && Number.isFinite(number(value))) {
        dd.textContent = new Intl.NumberFormat("en-IN", {style: "percent", maximumFractionDigits: 4}).format(number(value));
      } else if (/pct|percent|percentage/.test(normalizedKey) && Number.isFinite(number(value))) {
        dd.textContent = displayValue(value) + "%";
      } else if (/bps/.test(normalizedKey)) {
        dd.textContent = displayValue(value) + " bps";
      } else if (/cash|notional|daily_loss|exposure|max_order|position_value/.test(normalizedKey) && !/count|number|limit_trades|orders|trades/.test(normalizedKey)) {
        dd.textContent = Number.isFinite(number(value)) ? amount(value) : displayValue(value);
      } else {
        dd.textContent = displayValue(value);
      }
      row.append(dt, dd);
      list.append(row);
    }
  }
  function cell(row, value, className) {
    const td = document.createElement("td");
    td.textContent = value;
    if (className) td.className = className;
    row.append(td);
  }
  function sortLatest(items) {
    return [...items].sort((a,b) => (timestamp(b.timestamp)?.getTime() || 0) - (timestamp(a.timestamp)?.getTime() || 0));
  }
  function renderTrades() {
    const body = $("trades");
    body.replaceChildren();
    const trades = sortLatest(state.trades).slice(0, 20);
    if (!trades.length) {
      const row = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 7;
      td.className = "table-empty";
      td.textContent = "No simulated trades available.";
      row.append(td);
      body.append(row);
      return;
    }
    for (const t of trades) {
      const row = document.createElement("tr");
      const side = String(t.side || "").toUpperCase();
      const pnl = number(t.realized_pnl);
      cell(row, timeLabel(t.timestamp));
      cell(row, side || "—", side === "BUY" ? "positive" : side === "SELL" ? "negative" : "");
      cell(row, units(t.quantity));
      cell(row, amount(t.price));
      cell(row, amount(t.notional));
      cell(row, amount(t.fee));
      cell(row, amount(t.realized_pnl), pnl > 0 ? "positive" : pnl < 0 ? "negative" : "");
      body.append(row);
    }
    setText("ledger-summary", "Showing " + trades.length + " most recent recorded trade" + (trades.length === 1 ? "." : "s."));
  }
  function renderActivity() {
    const list = $("activity-list");
    list.replaceChildren();
    const ticks = sortLatest(state.ticks).slice(0, 10);
    if (!ticks.length) {
      const p = document.createElement("p");
      p.className = "muted small";
      p.textContent = "No recent market observations.";
      list.append(p);
      return;
    }
    for (const t of ticks) {
      const event = document.createElement("div");
      event.className = "event-row";
      [timeLabel(t.timestamp), labelize(t.action), amount(t.price), displayValue(t.reason)].forEach((value, i) => {
        const span = document.createElement("span");
        span.textContent = value;
        span.className = i === 3 ? "event-reason muted" : i === 0 ? "muted" : "";
        event.append(span);
      });
      list.append(event);
    }
  }
  function renderHistory(history) {
    state.ticks = Array.isArray(history?.ticks) ? history.ticks.filter(t => t && typeof t === "object") : [];
    state.trades = Array.isArray(history?.trades) ? history.trades.filter(t => t && typeof t === "object") : Array.isArray(history) ? history.filter(t => t && typeof t === "object") : [];
    renderTrades();
    renderActivity();
    drawChart();
  }
  function drawChart() {
    const canvas = $("price-chart");
    const empty = $("chart-empty");
    const points = state.ticks.map(t => ({price: number(t.price), time: timestamp(t.timestamp)}))
      .filter(p => Number.isFinite(p.price) && p.price > 0 && p.time)
      .sort((a,b) => a.time - b.time).slice(-100);
    const hasPoints = points.length > 0;
    canvas.hidden = !hasPoints;
    empty.hidden = hasPoints;
    if (!hasPoints) {
      canvas.setAttribute("aria-label", "No price observations available");
      setText("chart-range", "No recorded price history");
      return;
    }
    const context = canvas.getContext("2d");
    if (!context) {
      canvas.hidden = true;
      empty.hidden = false;
      empty.querySelector("p").textContent = "Chart unavailable in this browser.";
      setText("chart-range", points.length + " observations recorded");
      return;
    }
    const {width, height} = canvas.getBoundingClientRect();
    if (width < 30 || height < 40) return;
    const ratio = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.ceil(width * ratio);
    canvas.height = Math.ceil(height * ratio);
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    const small = width < 440;
    const left = small ? 10 : 14, right = small ? 85 : 105, top = 18, bottom = 31;
    const w = Math.max(1, width-left-right), h = Math.max(1, height-top-bottom);
    const rawMin = Math.min(...points.map(p => p.price));
    const rawMax = Math.max(...points.map(p => p.price));
    const pad = Math.max((rawMax - rawMin) * 0.1, rawMax * .001, .00000001);
    const low = Math.max(0, rawMin-pad), high = rawMax+pad;
    const timeMin = points[0].time.getTime(), timeMax = points.at(-1).time.getTime();
    const x = p => points.length === 1 || timeMax === timeMin ? left+w/2 : left + ((p.time-timeMin)/(timeMax-timeMin))*w;
    const y = p => top + ((high-p.price)/(high-low))*h;
    context.font = "11px ui-sans-serif, system-ui, sans-serif";
    context.textBaseline = "middle";
    for (let i=0; i<=4; i++) {
      const py = top+(h*i/4);
      context.strokeStyle = "#354649";
      context.lineWidth = .7;
      context.beginPath();
      context.moveTo(left, py);
      context.lineTo(left+w, py);
      context.stroke();
      context.fillStyle = "#a1b2b1";
      context.textAlign = "left";
      context.fillText(amount(high-(high-low)*i/4, ""), left+w+7, py, right-10);
    }
    if (points.length > 1) {
      const gradient = context.createLinearGradient(0,top,0,top+h);
      gradient.addColorStop(0,"rgba(167,239,202,0.24)");
      gradient.addColorStop(1,"rgba(167,239,202,0.01)");
      context.beginPath();
      context.moveTo(x(points[0]),top+h);
      points.forEach(p => context.lineTo(x(p), y(p)));
      context.lineTo(x(points.at(-1)),top+h);
      context.closePath();
      context.fillStyle = gradient;
      context.fill();
      context.beginPath();
      points.forEach((p,i) => i === 0 ? context.moveTo(x(p),y(p)) : context.lineTo(x(p),y(p)));
      context.strokeStyle = "#a7efca";
      context.lineWidth = 2;
      context.lineCap = "round";
      context.lineJoin = "round";
      context.stroke();
    }
    const last = points.at(-1);
    context.beginPath();
    context.arc(x(last), y(last), 4, 0, Math.PI*2);
    context.fillStyle = "#a7efca";
    context.fill();
    context.fillStyle = "#a1b2b1";
    context.textBaseline = "middle";
    context.textAlign = "left";
    context.fillText(timeLabel(points[0].time.toISOString(),small),left,top+h+17,w/2-6);
    if (points.length > 1) {
      context.textAlign = "right";
      context.fillText(timeLabel(last.time.toISOString(),small),left+w,top+h+17,w/2-6);
    }
    const chartDescription = points.length + " observations from " + timeLabel(points[0].time.toISOString()) + " to " + timeLabel(last.time.toISOString()) + ". Minimum " + amount(rawMin) + "; maximum " + amount(rawMax) + "; latest " + amount(last.price) + ".";
    canvas.setAttribute("aria-label", chartDescription);
    setText("chart-range", points.length + " observed point" + (points.length === 1 ? "" : "s") + " · " + timeLabel(last.time.toISOString()));
  }

  async function api(path, {method = "GET", token = state.token} = {}) {
    const abort = new AbortController();
    const timeout = setTimeout(() => abort.abort(), 12000);
    try {
      const response = await fetch(path, {
        method, headers: { Authorization: token, Accept: "application/json" },
        signal: abort.signal, credentials: "same-origin", cache: "no-store",
      });
      let data;
      try { data = await response.json(); } catch { data = null; }
      if (!response.ok) {
        const error = new Error(
          response.status === 401 || response.status === 403 ? "Invalid local token or access denied."
          : typeof data?.detail === "string" ? data.detail : "Request failed (HTTP " + response.status + ").");
        error.status = response.status;
        throw error;
      }
      if (data === null) throw new Error("Server returned an unexpected response.");
      return data;
    } catch (error) {
      if (error.name === "AbortError") throw new Error("The local server did not respond in time.");
      throw error;
    } finally { clearTimeout(timeout); }
  }

  function disconnect(error) {
    state.session++;
    state.connected = false;
    state.busy = false;
    state.fetching = false;
    state.refreshRequired = false;
    state.revision++;
    state.token = "";
    $("token").value = "";
    $("token").disabled = false;
    $("connect-button").disabled = false;
    clearTimeout(state.timer);
    connected(false);
    clearDisplay();
    message(error || "Disconnected from this console. Dashboard access is closed; the engine may still be running.", Boolean(error));
  }

  function schedule() {
    clearTimeout(state.timer);
    if (state.connected) state.timer = setTimeout(() => sync(), 2500);
  }

  async function sync() {
    if (!state.connected || state.fetching || state.busy) {
      schedule();
      return;
    }
    state.fetching = true;
    const session = state.session;
    const revision = state.revision;
    try {
      const [status, history] = await Promise.all([api("/api/status"), api("/api/history")]);
      if (session !== state.session || revision !== state.revision) return;
      state.refreshRequired = false;
      renderStatus(status);
      renderHistory(history);
      setText("last-updated", "Synced " + new Date().toLocaleTimeString());
    } catch (error) {
      if (session !== state.session || revision !== state.revision) return;
      if (error.status === 401 || error.status === 403) disconnect(error.message);
      else disconnect(error.message + " Reconnect to check the engine; its current trading state is unknown.");
    } finally {
      if (session === state.session) {
        state.fetching = false;
        schedule();
      }
    }
  }

  $("connection-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const token = $("token").value;
    if (!token || state.connected || state.busy) return;
    const session = ++state.session;
    state.busy = true;
    $("connect-button").disabled = true;
    $("token").disabled = true;
    message("");
    try {
      const [status, history] = await Promise.all([api("/api/status", {token}), api("/api/history", {token})]);
      if (session !== state.session) return;
      state.token = token;
      $("token").value = "";
      connected(true);
      renderStatus(status);
      renderHistory(history);
      setText("last-updated", "Synced " + new Date().toLocaleTimeString());
      message("Connected to local paper trading console.");
    } catch (error) {
      if (session !== state.session) return;
      state.token = "";
      $("token").value = "";
      connected(false);
      clearDisplay();
      message(error.message, true);
    } finally {
      if (session === state.session) {
        state.busy = false;
        $("connect-button").disabled = state.connected;
        $("token").disabled = state.connected;
        updateButtons();
        schedule();
      }
    }
  });
  $("disconnect-button").addEventListener("click", () => disconnect());
  for (const button of actions) {
    button.addEventListener("click", async () => {
      const action = button.dataset.action;
      if (button.disabled || !state.connected || state.busy) return;
      if (action === "rearm" && !window.confirm("Rearm the paper trading engine to paused mode? This does not resume automation, remove losses, or reset daily limits.")) return;
      const session = state.session;
      state.busy = true;
      state.refreshRequired = true;
      state.revision++;
      button.dataset.pending = "true";
      updateButtons();
      message("");
      clearTimeout(state.timer);
      try {
        await api("/api/" + action, {method: "POST"});
        if (session !== state.session) return;
        message(actionLabels[action] || "Action completed.");
      } catch (error) {
        if (session !== state.session) return;
        if (error.status === 401 || error.status === 403) disconnect(error.message);
        else message(error.message + " Refreshing the engine state.", true);
      } finally {
        delete button.dataset.pending;
        if (session === state.session) {
          state.busy = false;
          // Do not re-enable stale action controls until current state has been fetched.
          for (const b of actions) b.disabled = true;
          if (state.fetching) schedule(); else await sync();
          updateButtons();
        }
      }
    });
  }
  if (typeof ResizeObserver !== "undefined") new ResizeObserver(() => drawChart()).observe($("price-chart").parentElement);
  else window.addEventListener("resize", drawChart);
  clearDisplay();
})();
