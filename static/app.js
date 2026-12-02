/* TSX Paper-Trading Desk — frontend. Vanilla JS, no build step. */
"use strict";

const $ = (id) => document.getElementById(id);
const money = (n) => "$" + Number(n || 0).toFixed(2);

let config = {};
let currentPlan = null;   // {order, plan, sizing, risk, ticker}
let currentOrder = null;  // proposed order record from the server

async function api(path, opts) {
  const res = await fetch(path, opts ? {
    method: opts.method || "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(opts.body || {}),
  } : undefined);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
  return data;
}

/* ------------------------------------------------------------------ */
async function loadHealth() {
  try {
    const h = await api("/api/health");
    $("demo-banner").classList.toggle("hidden", !h.demo);
  } catch (e) { /* health failing just leaves the banner hidden */ }
}

async function loadPortfolio() {
  const p = await api("/api/portfolio");
  $("acct-value").textContent = money(p.account_value);
  $("cash-value").textContent = money(p.cash);
  const pl = $("day-pl");
  pl.textContent = (p.day_pl >= 0 ? "+" : "") + money(p.day_pl);
  pl.style.color = p.day_pl >= 0 ? "#16a34a" : "#dc2626";
  const g = p.guardrails;
  const gs = $("guardrail-status");
  if (g.floor_hit) { gs.textContent = "FLOOR HIT — stop trading"; gs.className = "bad"; }
  else if (g.daily_limit_hit) { gs.textContent = "Daily loss limit hit"; gs.className = "bad"; }
  else { gs.textContent = "OK — " + g.trades_today + " trades today"; gs.className = "ok"; }

  const tb = $("positions-table").querySelector("tbody");
  if (!p.positions.length) {
    tb.innerHTML = '<tr><td colspan="7" class="muted">No positions yet.</td></tr>';
  } else {
    tb.innerHTML = p.positions.map((pos) => "<tr><td>" + pos.ticker + "</td><td>" +
      pos.shares + "</td><td>" + money(pos.avg_cost) + "</td><td>" + money(pos.last_price) +
      "</td><td>" + money(pos.market_value) + "</td><td>" + money(pos.unrealized_pl) +
      '</td><td><button data-flatten="' + pos.ticker + '">Flatten</button></td></tr>').join("");
    tb.querySelectorAll("[data-flatten]").forEach((b) => b.addEventListener("click", () => flatten(b.dataset.flatten)));
  }
  const trades = await api("/api/trades");
  const tt = $("trades-table").querySelector("tbody");
  if (!trades.trades.length) {
    tt.innerHTML = '<tr><td colspan="6" class="muted">No paper trades yet.</td></tr>';
  } else {
    tt.innerHTML = trades.trades.slice().reverse().map((t) => "<tr><td>" + t.date + "</td><td>" +
      t.ticker + "</td><td>" + t.side + "</td><td>" + t.qty + "</td><td>" + money(t.price) +
      "</td><td>" + (t.realized_pl == null ? "—" : money(t.realized_pl)) + "</td></tr>").join("");
  }
}

async function loadConfig() {
  config = await api("/api/config");
  const form = $("config-form");
  for (const [k, v] of Object.entries(config)) {
    const input = form.elements.namedItem(k);
    if (input) input.value = v;
  }
}

async function loadAlerts() {
  const data = await api("/api/alerts");
  const ul = $("alerts-list");
  if (!data.alerts.length) { ul.innerHTML = "No alerts yet."; return; }
  ul.innerHTML = data.alerts.map((a) => "<li>" + a.ticker + " — " + a.kind + " " +
    money(a.price) + (a.triggered ? " — TRIGGERED at " + money(a.triggered_price) : "") + "</li>").join("");
}

async function loadNotifyStatus() {
  const el = $("notify-status");
  try {
    const s = await api("/api/notify/status");
    if (!s.enabled) {
      el.textContent = "Disabled in config (pushover_enabled is false).";
    } else if (!s.configured) {
      el.textContent = "Not configured yet — set " + s.missing_env.join(" and ") +
        " in your environment, then restart the desk. See README.md.";
    } else {
      el.textContent = "On — top " + s.top_n + " every " + s.interval_minutes +
        " minutes during the entry window" +
        (s.only_on_change ? ", only when the list changes" : "") + "." +
        (s.last_top && s.last_top.length ? " Last top list: " + s.last_top.join(", ") + "." : "") +
        (s.last_result ? " Last scan: " + s.last_result + "." : "");
    }
  } catch (e) {
    el.textContent = "Notification status unavailable: " + e.message;
  }
}

/* ------------------------------------------------------------------ */
async function runScan() {
  $("scan-status").textContent = "Scanning… (Yahoo is slow; cached results are instant)";
  try {
    const data = await api("/api/scan");
    const tb = $("scan-table").querySelector("tbody");
    if (!data.results.length) {
      tb.innerHTML = '<tr><td colspan="7" class="muted">No setups found' +
        (data.skipped.length ? " — " + data.skipped.length + " tickers had no data." : ".") + "</td></tr>";
    } else {
      tb.innerHTML = data.results.map((r) => "<tr data-ticker='" + r.ticker + "'><td><strong>" +
        r.ticker + "</strong><br><span class='muted'>" + (r.sector || "") + "</span></td><td>" +
        (r.setups.length ? r.setups.join(", ") : "—") + "</td><td>" +
        (r.price == null ? "—" : money(r.price)) + "</td><td>" +
        (r.range_high == null ? "—" : money(r.range_low) + "–" + money(r.range_high)) + "</td><td>" +
        (r.rsi == null ? "—" : r.rsi.toFixed(1)) + "</td><td>" +
        (r.volume_ratio == null ? "—" : r.volume_ratio.toFixed(2) + "×") + "</td><td>" +
        (r.orb || "—") + "</td></tr>").join("");
      tb.querySelectorAll("tr[data-ticker]").forEach((tr) =>
        tr.addEventListener("click", () => selectTicker(tr.dataset.ticker)));
    }
    $("scan-status").textContent = "Scanned " + data.scanned + " tickers" +
      (data.demo ? " (demo data)" : "") + " at " + new Date(data.asof).toLocaleTimeString();
  } catch (e) {
    $("scan-status").textContent = "Scan failed: " + e.message;
  }
}

async function selectTicker(ticker) {
  $("planner-ticker").textContent = "— " + ticker;
  $("planner-empty").classList.add("hidden");
  $("planner-body").classList.remove("hidden");
  $("news-ticker").textContent = "— " + ticker;
  currentPlan = null; currentOrder = null;
  $("ticket").classList.add("hidden");
  $("record-btn").disabled = true;
  $("confirm-trade").checked = false;
  $("record-status").textContent = "Loading plan…";
  try {
    const plan = await api("/api/plan?ticker=" + encodeURIComponent(ticker));
    currentPlan = plan;
    $("plan-entry").textContent = money(plan.plan.entry);
    $("plan-stop").textContent = money(plan.plan.stop);
    $("plan-target").textContent = money(plan.plan.target);
    $("plan-shares").textContent = plan.sizing.shares;
    $("plan-cost").textContent = money(plan.sizing.cost);
    $("plan-maxloss").textContent = money(plan.sizing.max_loss);
    $("plan-status").textContent =
      plan.entry_state === "triggered"
        ? "Triggered at " + plan.trigger.time + " at " + money(plan.trigger.price) + ". Flat by " + plan.plan.flat_by + " ET."
        : plan.entry_state === "waiting"
          ? "Waiting — entry is the range high " + money(plan.range.high) + ". Flat by " + plan.plan.flat_by + " ET."
          : "Entry " + plan.entry_state + ".";
    if (plan.sizing.reasons.length) {
      $("plan-status").textContent += " Sizing note: " + plan.sizing.reasons.join("; ");
    }
    const v = $("risk-verdict");
    v.textContent = "Risk: " + plan.risk.verdict;
    v.className = "verdict " + (plan.risk.verdict === "PASS" ? "pass" : "block");
    $("risk-reasons").innerHTML = plan.risk.reasons.map((r) => "<li>" + r + "</li>").join("");
    $("risk-warnings").innerHTML = plan.risk.warnings.map((w) => "<li>" + w + "</li>").join("");
    $("record-status").textContent = "";
    updateRecordButton();
    loadSim(ticker, plan);
  } catch (e) {
    $("plan-status").textContent = "Plan unavailable: " + e.message;
    $("sim-note").textContent = "";
    $("sim-bars").innerHTML = "";
  }
  try {
    const n = await api("/api/news?ticker=" + encodeURIComponent(ticker));
    $("news-list").innerHTML = n.headlines.length
      ? n.headlines.map((h) => '<p><a href="' + h.link + '" target="_blank" rel="noopener">' +
        h.title + "</a><br><span class='muted'>" + (h.published || "") + "</span></p>").join("")
      : '<p class="muted">No headlines found.</p>';
  } catch (e) {
    $("news-list").innerHTML = '<p class="muted">News unavailable.</p>';
  }
}

async function loadSim(ticker, plan) {
  try {
    const sim = await api("/api/simulate?ticker=" + encodeURIComponent(ticker) +
      "&entry=" + plan.plan.entry + "&stop=" + plan.plan.stop + "&target=" + plan.plan.target);
    const mc = sim.monte_carlo, bt = sim.backtest;
    $("sim-bars").innerHTML =
      '<div class="sim-target" style="width:' + mc.target_first_pct + '%" title="target first"></div>' +
      '<div class="sim-stop" style="width:' + mc.stop_first_pct + '%" title="stop first"></div>' +
      '<div class="sim-open" style="width:' + mc.still_open_pct + '%" title="still open"></div>';
    $("sim-note").textContent =
      "10,000 replays: target first " + mc.target_first_pct + "%, stop first " +
      mc.stop_first_pct + "%, still open at the close " + mc.still_open_pct + "%. " +
      "Backtest on " + bt.sessions + " past sessions: setup fired " + bt.fired +
      " times — target " + bt.target + ", stop " + bt.stop + ", neither " + bt.neither + ".";
  } catch (e) {
    $("sim-note").textContent = "Simulation unavailable: " + e.message;
  }
}

function updateRecordButton() {
  const ok = currentPlan && currentPlan.risk.verdict === "PASS" &&
    currentPlan.sizing.shares > 0 && $("confirm-trade").checked;
  $("record-btn").disabled = !ok;
}

async function recordTrade() {
  if (!currentPlan) return;
  const btn = $("record-btn");
  btn.disabled = true;
  $("record-status").textContent = "Proposing order…";
  try {
    const order = currentPlan.order;
    order.qty = currentPlan.sizing.shares;
    const res = await api("/api/orders", { body: order });
    currentOrder = res.order;
    $("ticket").textContent = res.ticket;
    $("ticket").classList.remove("hidden");
    if (res.verdict.verdict !== "PASS") {
      $("record-status").textContent = "Blocked: " + res.verdict.reasons.join("; ");
      return;
    }
    $("record-status").textContent = "Recording your yes…";
    const ok = await api("/api/orders/approve", {
      body: { fingerprint: res.order.fingerprint, reply: "yes" },
    });
    if (!ok.ok) { $("record-status").textContent = "Approval failed: " + ok.message; return; }
    $("record-status").textContent = "Recording paper fill at " + money(order.entry) + "…";
    const filled = await api("/api/orders/fill", {
      body: { fingerprint: res.order.fingerprint, price: order.entry, note: "paper fill at planned entry" },
    });
    if (filled.ok) {
      $("record-status").textContent = "Paper trade recorded: bought " + order.qty + " " +
        order.ticker + " at " + money(order.entry) + ".";
      await loadPortfolio();
    } else {
      $("record-status").textContent = "Fill failed: " + filled.message;
    }
  } catch (e) {
    $("record-status").textContent = "Failed: " + e.message;
  } finally {
    updateRecordButton();
  }
}

async function flatten(ticker) {
  if (!confirm("Flatten " + ticker + " — sell the whole position as a paper trade?")) return;
  try {
    const p = await api("/api/portfolio");
    const pos = p.positions.find((x) => x.ticker === ticker);
    if (!pos) return;
    const res = await api("/api/orders", { body: {
      ticker, side: "sell", qty: pos.shares, entry: pos.last_price,
      stop: null, target: null, kind: "exit", why: "flatten before the close",
    } });
    if (res.verdict.verdict !== "PASS") { alert("Flatten blocked: " + res.verdict.reasons.join("; ")); return; }
    await api("/api/orders/approve", { body: { fingerprint: res.order.fingerprint, reply: "yes" } });
    await api("/api/orders/fill", { body: { fingerprint: res.order.fingerprint, price: pos.last_price, note: "flatten" } });
    await loadPortfolio();
  } catch (e) { alert("Flatten failed: " + e.message); }
}

/* ------------------------------------------------------------------ */
$("scan-btn").addEventListener("click", runScan);
$("confirm-trade").addEventListener("change", updateRecordButton);
$("record-btn").addEventListener("click", recordTrade);
$("reset-btn").addEventListener("click", async () => {
  if (!confirm("Reset the paper account to $100 and clear all paper trades?")) return;
  await api("/api/portfolio", { body: { reset: true } });
  await loadPortfolio();
});
$("config-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = {};
  for (const el of e.target.elements) {
    if (!el.name) continue;
    body[el.name] = el.type === "number" ? Number(el.value) : el.value;
  }
  await api("/api/config", { body });
  $("config-status").textContent = "Saved.";
  setTimeout(() => { $("config-status").textContent = ""; }, 2000);
});
$("notify-test-btn").addEventListener("click", async () => {
  $("notify-action-status").textContent = "Sending test…";
  try {
    await api("/api/notify/test", { body: {} });
    $("notify-action-status").textContent = "Test sent — check your phone.";
  } catch (e) {
    $("notify-action-status").textContent = e.message;
  }
  loadNotifyStatus();
});
$("notify-run-btn").addEventListener("click", async () => {
  $("notify-action-status").textContent = "Scanning…";
  try {
    const r = await api("/api/notify/run", { body: {} });
    $("notify-action-status").textContent = r.sent
      ? "Sent top list: " + (r.top || []).join(", ")
      : r.reason;
  } catch (e) {
    $("notify-action-status").textContent = e.message;
  }
  loadNotifyStatus();
});
$("alert-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  await api("/api/alerts", { body: {
    ticker: $("alert-ticker").value, kind: $("alert-kind").value,
    price: Number($("alert-price").value),
  } });
  e.target.reset();
  loadAlerts();
});

(async function init() {
  await loadHealth();
  await loadConfig();
  await loadPortfolio();
  await loadAlerts();
  await loadNotifyStatus();
})();
