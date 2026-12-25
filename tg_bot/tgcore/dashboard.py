"""Lightweight zero-dependency HTML dashboard for the 10-agent trading desk.

Served directly from the bot's existing HTTP server at `/dashboard`, polling
`/api/state` every few seconds. Mirrors the visual layout of the 10-agent
desk: portfolio card, scanner table, 10 named agent icons with live tags,
event log, trade history, and bottom risk-limits bar.
"""

from __future__ import annotations

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>10-Agent Trading Desk</title>
<style>
  :root {
    --bg: #070d16;
    --panel: #0d1624;
    --panel2: #111d2f;
    --border: #1e2f48;
    --text: #e2e8f0;
    --muted: #8496ad;
    --green: #34d399;
    --red: #f87171;
    --amber: #fbbf24;
    --cyan: #38bdf8;
    --violet: #a78bfa;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    background: radial-gradient(circle at top right, #10203a 0%, var(--bg) 52%);
    color: var(--text);
    font-family: ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
    font-size: 13px;
    padding: 14px;
    min-height: 100vh;
  }
  .topbar {
    display: flex; align-items: center; justify-content: space-between;
    background: var(--panel); border: 1px solid var(--border); border-radius: 10px;
    padding: 10px 14px; margin-bottom: 12px; gap: 10px; flex-wrap: wrap;
  }
  .brand { font-weight: 700; font-size: 15px; display: flex; align-items: center; gap: 8px; }
  .dot { width: 9px; height: 9px; border-radius: 50%; background: var(--green); box-shadow: 0 0 8px var(--green); }
  .pill { padding: 3px 9px; border-radius: 999px; font-size: 11px; font-weight: 600; background: #16263d; border: 1px solid var(--border); color: var(--cyan); }
  .grid-top { display: grid; grid-template-columns: 1.15fr 1.85fr; gap: 12px; margin-bottom: 12px; }
  @media (max-width: 900px) { .grid-top, .grid-bot { grid-template-columns: 1fr !important; } }
  .card {
    background: var(--panel); border: 1px solid var(--border); border-radius: 10px;
    padding: 12px 14px;
  }
  .card h3 { font-size: 11px; letter-spacing: .08em; text-transform: uppercase; color: var(--muted); margin-bottom: 8px; display: flex; justify-content: space-between; }
  .equity { font-size: 32px; font-weight: 800; color: var(--green); letter-spacing: -0.02em; }
  .stats-row { display: flex; gap: 18px; margin-top: 8px; flex-wrap: wrap; color: var(--muted); }
  .stats-row strong { display: block; color: var(--text); font-size: 13px; margin-top: 2px; }
  table { width: 100%; border-collapse: collapse; font-size: 12px; }
  th { text-align: left; color: var(--muted); font-weight: 600; padding: 4px 6px; border-bottom: 1px solid var(--border); }
  td { padding: 5px 6px; border-bottom: 1px solid rgba(30,47,72,.5); white-space: nowrap; }
  .pos { color: var(--green); }
  .neg { color: var(--red); }
  .warn { color: var(--amber); }
  .agents-bar {
    display: grid; grid-template-columns: repeat(10, minmax(92px, 1fr)); gap: 8px;
    overflow-x: auto; margin-bottom: 12px; padding-bottom: 4px;
  }
  .agent {
    background: var(--panel); border: 1px solid var(--border); border-radius: 10px;
    padding: 10px 6px; text-align: center; position: relative;
  }
  .agent-role { font-size: 9px; letter-spacing: .08em; color: var(--muted); margin-bottom: 6px; }
  .avatar {
    width: 42px; height: 42px; border-radius: 50%; margin: 0 auto 6px;
    display: flex; align-items: center; justify-content: center;
    box-shadow: inset 0 -6px 10px rgba(0,0,0,.3), 0 0 12px rgba(255,255,255,.08);
    font-weight: 900; color: #07101c; font-size: 15px;
  }
  .avatar .eyes { letter-spacing: 3px; font-size: 11px; }
  .agent-name { font-weight: 800; font-size: 11px; letter-spacing: .05em; }
  .badge {
    display: inline-block; margin-top: 4px; padding: 1px 6px; border-radius: 999px;
    font-size: 9px; font-weight: 700; border: 1px solid var(--border);
  }
  .badge.ACTIVE, .badge.OK { color: var(--green); background: rgba(52,211,153,.12); border-color: rgba(52,211,153,.35); }
  .badge.SCAN { color: var(--cyan); background: rgba(56,189,248,.12); border-color: rgba(56,189,248,.35); }
  .badge.WARN { color: var(--amber); background: rgba(251,191,36,.12); border-color: rgba(251,191,36,.35); }
  .badge.VETO, .badge.LOCKED { color: var(--red); background: rgba(248,113,113,.12); border-color: rgba(248,113,113,.35); }
  .badge.IDLE { color: var(--muted); background: rgba(132,150,173,.1); }
  .agent-detail { font-size: 10px; color: var(--muted); margin-top: 4px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .grid-bot { display: grid; grid-template-columns: 1.3fr 1fr 1fr; gap: 12px; margin-bottom: 12px; }
  .log-list { max-height: 210px; overflow-y: auto; font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 11px; }
  .log-item { padding: 3px 0; border-bottom: 1px solid rgba(30,47,72,.35); display: flex; gap: 8px; }
  .log-t { color: var(--muted); flex-shrink: 0; }
  .log-a { font-weight: 700; min-width: 62px; flex-shrink: 0; }
  .limits {
    display: flex; justify-content: space-between; gap: 12px; flex-wrap: wrap;
    background: var(--panel2); border: 1px solid var(--border); border-radius: 10px; padding: 10px 14px;
  }
  .limit-item { font-size: 11px; color: var(--muted); }
  .limit-item strong { display: block; color: var(--text); font-size: 12px; margin-top: 2px; }
  .tag { padding: 1px 6px; border-radius: 4px; font-size: 10px; font-weight: 700; }
  .tag-ENTER { background: rgba(52,211,153,.2); color: var(--green); }
  .tag-WATCH { background: rgba(56,189,248,.2); color: var(--cyan); }
  .tag-SKIP { background: rgba(248,113,113,.15); color: var(--red); }
</style>
</head>
<body>
  <div class="topbar">
    <div class="brand"><span class="dot"></span> 10-Agent Memecoin Desk <span class="pill" id="mode">PAPER</span></div>
    <div style="display:flex;gap:8px;align-items:center;">
      <span class="pill" id="online-count">10 agents online</span>
      <span class="pill" id="elapsed">0h 0m</span>
      <span class="pill" id="updated">--:--</span>
    </div>
  </div>

  <div class="grid-top">
    <div class="card">
      <h3><span>Portfolio</span><span id="open-badge">0/4 open</span></h3>
      <div class="equity" id="equity">$0.00</div>
      <div class="stats-row">
        <div>Net P/L<strong id="net-pnl">$0.00</strong></div>
        <div>Win Rate<strong id="win-rate">0.0%</strong></div>
        <div>Closed<strong id="closed">0</strong></div>
        <div>Drawdown<strong id="drawdown">0.0%</strong></div>
      </div>
    </div>

    <div class="card">
      <h3><span>SCOUT Scanner</span><span id="scan-count">0 tokens</span></h3>
      <div style="overflow-x:auto;max-height:145px;">
        <table>
          <thead><tr><th>Token</th><th>Cat</th><th>5m</th><th>Liq</th><th>Rug</th><th>Whale</th><th>Sig</th><th>Gate</th></tr></thead>
          <tbody id="scanner-body"><tr><td colspan="8" style="color:var(--muted)">Waiting for first scan…</td></tr></tbody>
        </table>
      </div>
    </div>
  </div>

  <div class="agents-bar" id="agents-bar"></div>

  <div class="grid-bot">
    <div class="card">
      <h3><span>JOURNAL / Live Log</span><span id="veto-top"></span></h3>
      <div class="log-list" id="log-list"></div>
    </div>
    <div class="card">
      <h3><span>Open Positions</span><span id="pos-count">0</span></h3>
      <div style="overflow-x:auto;max-height:210px;">
        <table>
          <thead><tr><th>Asset</th><th>Peak</th><th>Left</th><th>Flags</th></tr></thead>
          <tbody id="pos-body"><tr><td colspan="4" style="color:var(--muted)">No open positions</td></tr></tbody>
        </table>
      </div>
    </div>
    <div class="card">
      <h3><span>Trade History</span><span id="hist-count">0</span></h3>
      <div style="overflow-x:auto;max-height:210px;">
        <table>
          <thead><tr><th>Asset</th><th>Size</th><th>P/L</th></tr></thead>
          <tbody id="hist-body"><tr><td colspan="3" style="color:var(--muted)">Waiting for first exit</td></tr></tbody>
        </table>
      </div>
    </div>
  </div>

  <div class="limits" id="limits-bar"></div>

<script>
const AGENT_COLORS = {
  CHIEF:"#a78bfa", SCOUT:"#38bdf8", RUG:"#60a5fa", WHALE:"#facc15", SNIPER:"#f87171",
  RISK:"#4ade80", EXIT:"#c084fc", SHILL:"#22d3ee", SIGNAL:"#fb923c", JOURNAL:"#fbbf24"
};

function fmtUsd(v) {
  const n = Number(v || 0);
  return (n < 0 ? "-$" : "$") + Math.abs(n).toLocaleString(undefined, {minimumFractionDigits:2, maximumFractionDigits:2});
}
function fmtElapsed(sec) {
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60);
  return h + "h " + m + "m";
}
function esc(s) {
  return String(s ?? "").replace(/[&<>"]/g, c => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;" }[c]));
}

async function refresh() {
  try {
    const r = await fetch("/api/state", {cache: "no-store"});
    if (!r.ok) return;
    const d = await r.json();
    document.getElementById("mode").textContent = (d.mode || "paper").toUpperCase();
    document.getElementById("equity").textContent = fmtUsd(d.balance);
    document.getElementById("open-badge").textContent = `${d.open_count}/${d.max_positions} open`;
    document.getElementById("elapsed").textContent = fmtElapsed((d.desk||{}).elapsed_seconds || 0);
    document.getElementById("updated").textContent = new Date().toLocaleTimeString();

    const st = d.stats || {};
    const pnlEl = document.getElementById("net-pnl");
    pnlEl.textContent = (st.net_pnl >= 0 ? "+" : "") + fmtUsd(st.net_pnl);
    pnlEl.className = st.net_pnl >= 0 ? "pos" : "neg";
    document.getElementById("win-rate").textContent = (st.win_rate_pct || 0).toFixed(1) + "%";
    document.getElementById("closed").textContent = st.closed_trades || 0;
    document.getElementById("drawdown").textContent = (st.drawdown_pct || 0).toFixed(1) + "%";

    const agents = (d.desk || {}).agents || [];
    document.getElementById("online-count").textContent = agents.length + " agents online";
    document.getElementById("agents-bar").innerHTML = agents.map(a => `
      <div class="agent" title="${esc(a.detail)}">
        <div class="agent-role">${esc(a.role)}</div>
        <div class="avatar" style="background:radial-gradient(circle at 35% 30%, #ffffff99, ${a.color} 60%, #00000055)">
          <span class="eyes">••</span>
        </div>
        <div class="agent-name" style="color:${a.color}">${esc(a.name)}</div>
        <span class="badge ${esc(a.status)}">${esc(a.status)}</span>
        <div class="agent-detail">${esc(a.detail)}</div>
      </div>`).join("");

    const rows = (d.desk || {}).scanner || [];
    document.getElementById("scan-count").textContent = rows.length + " tokens";
    document.getElementById("scanner-body").innerHTML = rows.length ? rows.map(x => `
      <tr>
        <td><strong>$${esc(x.symbol)}</strong></td>
        <td style="color:var(--muted)">${esc(x.category)}</td>
        <td class="${x.chg_5m >= 0 ? 'pos' : 'neg'}">${Number(x.chg_5m||0).toFixed(1)}%</td>
        <td>$${Math.round((x.liq_usd||0)/1000)}k</td>
        <td class="${x.rug > 30 ? 'neg' : 'pos'}">${Number(x.rug||0).toFixed(0)}</td>
        <td>${esc(x.whale)}</td>
        <td>${esc(x.signal)}</td>
        <td><span class="tag tag-${esc(x.action)}">${esc(x.action)}</span></td>
      </tr>`).join("") : `<tr><td colspan="8" style="color:var(--muted)">Waiting for first scan…</td></tr>`;

    const events = ((d.desk || {}).events || []).slice().reverse();
    document.getElementById("log-list").innerHTML = events.map(e => `
      <div class="log-item">
        <span class="log-t">${esc(e.time)}</span>
        <span class="log-a" style="color:${AGENT_COLORS[e.agent] || '#94a3b8'}">${esc(e.agent)}</span>
        <span>${esc(e.message)}</span>
      </div>`).join("");

    const ops = d.open_positions || [];
    document.getElementById("pos-count").textContent = ops.length;
    document.getElementById("pos-body").innerHTML = ops.length ? ops.map(p => `
      <tr>
        <td><strong>$${esc(p.symbol)}</strong></td>
        <td class="${p.peak_mult >= 1 ? 'pos' : 'neg'}">${Number(p.peak_mult).toFixed(2)}x</td>
        <td>${Number(p.left_pct).toFixed(0)}%</td>
        <td>${p.breakeven ? 'BE ' : ''}${p.trailing ? 'TRL' : ''}</td>
      </tr>`).join("") : `<tr><td colspan="4" style="color:var(--muted)">No open positions</td></tr>`;

    const hist = d.trade_history || [];
    document.getElementById("hist-count").textContent = hist.length;
    document.getElementById("hist-body").innerHTML = hist.length ? hist.map(h => `
      <tr>
        <td><strong>$${esc(h.symbol)}</strong></td>
        <td>${fmtUsd(h.size)}</td>
        <td class="${h.pnl >= 0 ? 'pos' : 'neg'}">${h.pnl >= 0 ? '+' : ''}${Number(h.pnl_pct).toFixed(1)}%</td>
      </tr>`).join("") : `<tr><td colspan="3" style="color:var(--muted)">Waiting for first exit</td></tr>`;

    const l = d.limits || {};
    document.getElementById("limits-bar").innerHTML = `
      <div class="limit-item">Max clip<strong>${Number(l.max_clip_pct||45).toFixed(0)}%</strong></div>
      <div class="limit-item">Mint / Freeze<strong>${esc(l.mint_freeze || "Revoked")}</strong></div>
      <div class="limit-item">Top wallet cap<strong>&le; ${Number(l.max_top_wallet_pct||10).toFixed(0)}%</strong></div>
      <div class="limit-item">Hard stop<strong class="neg">${Number(l.hard_stop_pct||-18).toFixed(0)}%</strong></div>
      <div class="limit-item">Breakeven<strong class="pos">+${Number(l.breakeven_pct||35).toFixed(0)}%</strong></div>
      <div class="limit-item">Daily loss cap<strong>${Number(l.max_daily_loss_pct||5).toFixed(1)}%</strong></div>
      <div class="limit-item">Auto-kill<strong class="${l.auto_kill ? 'pos' : 'warn'}">${l.auto_kill ? 'Enabled (' + Number(l.max_drawdown_pct).toFixed(0) + '% DD)' : 'Off'}</strong></div>`;
  } catch (e) {}
}
refresh();
setInterval(refresh, 4000);
</script>
</body>
</html>
"""
