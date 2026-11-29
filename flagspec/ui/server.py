from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse

from flagspec.client.flagsmith_api import FlagsmithAdminClient
from flagspec.config import Settings
from flagspec.linter import FlagsmithManifest, lint_paths
from flagspec.placebo import PlaceboRunner


HTML_PAGE = """<!doctype html>
<html lang="en" class="dark">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>FlagSpec + Placebo Control Room</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
</head>
<body class="bg-slate-950 text-slate-100 min-h-screen font-sans">
  <div class="max-w-7xl mx-auto px-6 py-6 space-y-6">
    <!-- Header -->
    <div class="flex flex-wrap items-center justify-between gap-4 border-b border-slate-800 pb-4">
      <div>
        <h1 class="text-2xl font-bold tracking-tight text-white">
          FlagSpec <span class="text-indigo-400">+</span> Placebo
          <span class="ml-2 text-xs font-medium px-2 py-1 rounded bg-indigo-500/20 text-indigo-300 border border-indigo-500/30">
            Self-Hosted Flagsmith Control Room
          </span>
        </h1>
        <p class="text-sm text-slate-400 mt-1">
          Tree-sitter AST Experiment Wiring Linter &amp; Jepsen-Style Chaos Proof Engine
        </p>
      </div>
      <div id="conn-badge" class="text-xs px-3 py-1.5 rounded-full bg-slate-900 border border-slate-700 text-slate-300">
        Checking Flagsmith connection...
      </div>
    </div>

    <!-- Action Bar -->
    <div class="grid grid-cols-1 md:grid-cols-4 gap-3">
      <div class="md:col-span-2 flex gap-2">
        <input id="scan-path" type="text" value="__DEFAULT_PATH__"
          class="w-full bg-slate-900 border border-slate-700 rounded-lg px-3 py-2 text-sm text-slate-100 focus:outline-none focus:border-indigo-500"
          placeholder="Path to scan (e.g. examples/checkout-demo)" />
        <button onclick="runLint()"
          class="px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-sm font-semibold whitespace-nowrap">
          Run AST Lint
        </button>
      </div>
      <button onclick="runProveRule('FS002')" id="btn-prove"
        class="px-4 py-2 rounded-lg bg-amber-600 hover:bg-amber-500 text-sm font-semibold">
        Prove Rule (FS002 Receipt)
      </button>
      <button onclick="runChaos()" id="btn-chaos"
        class="px-4 py-2 rounded-lg bg-rose-600 hover:bg-rose-500 text-sm font-semibold">
        Run Jepsen Chaos Suite
      </button>
    </div>

    <div id="status-banner" class="hidden rounded-lg px-4 py-2.5 text-sm border"></div>

    <!-- Grid: AST Findings + Proof Conservation Chart -->
    <div class="grid grid-cols-1 lg:grid-cols-2 gap-6">
      <!-- Panel 1: AST Findings -->
      <div class="bg-slate-900/70 border border-slate-800 rounded-xl p-5">
        <div class="flex items-center justify-between mb-3">
          <h2 class="text-base font-semibold text-white">1. FlagSpec AST Wiring Audit</h2>
          <span id="lint-summary" class="text-xs text-slate-400">Not run yet</span>
        </div>
        <div id="lint-list" class="space-y-3 max-h-96 overflow-y-auto pr-1 text-sm">
          <p class="text-slate-500">Click <b>Run AST Lint</b> to scan Python &amp; TypeScript files.</p>
        </div>
      </div>

      <!-- Panel 2: Proof Receipt Visual -->
      <div class="bg-slate-900/70 border border-slate-800 rounded-xl p-5">
        <div class="flex items-center justify-between mb-3">
          <h2 class="text-base font-semibold text-white">2. Placebo Proof Receipt (Broken vs Fixed)</h2>
          <div class="flex gap-1.5">
            <button onclick="runProveRule('FS002')" class="text-xs px-2 py-1 rounded bg-slate-800 hover:bg-slate-700">FS002</button>
            <button onclick="runProveRule('FS003')" class="text-xs px-2 py-1 rounded bg-slate-800 hover:bg-slate-700">FS003</button>
            <button onclick="runProveRule('FS004')" class="text-xs px-2 py-1 rounded bg-slate-800 hover:bg-slate-700">FS004</button>
            <button onclick="runProveRule('FS005')" class="text-xs px-2 py-1 rounded bg-slate-800 hover:bg-slate-700">FS005</button>
          </div>
        </div>
        <div class="h-56">
          <canvas id="receiptChart"></canvas>
        </div>
        <div id="receipt-details" class="mt-3 text-xs text-slate-300 space-y-1">
          Run a rule proof to compare event conservation and verdict accuracy against planted ground truth.
        </div>
      </div>
    </div>

    <!-- Panel 3: Jepsen Chaos Scorecard + Canary -->
    <div class="bg-slate-900/70 border border-slate-800 rounded-xl p-5">
      <div class="flex items-center justify-between mb-3">
        <h2 class="text-base font-semibold text-white">3. Placebo Jepsen Chaos &amp; Canary Oracles</h2>
        <button onclick="runCanary()" id="btn-canary"
          class="text-xs px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 font-semibold">
          Run Synthetic A/A Canary
        </button>
      </div>
      <div class="overflow-x-auto">
        <table class="w-full text-left text-sm">
          <thead class="text-xs uppercase text-slate-400 border-b border-slate-800">
            <tr>
              <th class="py-2 pr-4">Scenario</th>
              <th class="py-2 pr-4">Fault</th>
              <th class="py-2 pr-4">Planted Lift</th>
              <th class="py-2 pr-4">Exp / Conv Conservation</th>
              <th class="py-2 pr-4">Indep. SRM p-val</th>
              <th class="py-2 pr-4">Flagsmith SRM</th>
              <th class="py-2">Oracle</th>
            </tr>
          </thead>
          <tbody id="chaos-tbody" class="divide-y divide-slate-800/70 text-slate-200">
            <tr><td colspan="7" class="py-4 text-slate-500">Click <b>Run Jepsen Chaos Suite</b> or <b>Run Synthetic A/A Canary</b>.</td></tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>

<script>
let chart = null;

function setBanner(msg, kind='info') {
  const el = document.getElementById('status-banner');
  const styles = {
    info: 'bg-indigo-950/60 border-indigo-700 text-indigo-200',
    ok: 'bg-emerald-950/60 border-emerald-700 text-emerald-200',
    err: 'bg-rose-950/60 border-rose-700 text-rose-200'
  };
  el.className = 'rounded-lg px-4 py-2.5 text-sm border ' + (styles[kind] || styles.info);
  el.textContent = msg;
  el.classList.remove('hidden');
}

async function checkStatus() {
  const res = await fetch('/api/status');
  const data = await res.json();
  const badge = document.getElementById('conn-badge');
  if (data.configured) {
    badge.innerHTML = `<span class="text-emerald-400">●</span> Connected: ${data.api_url} (Project #${data.project_id})`;
  } else {
    badge.innerHTML = `<span class="text-amber-400">●</span> Offline Manifest Mode (run <code>flagspec bootstrap</code> for live Placebo)`;
  }
}

async function runLint() {
  const path = document.getElementById('scan-path').value.trim();
  setBanner(`Scanning ${path} with Tree-sitter AST...`);
  const res = await fetch(`/api/lint?path=${encodeURIComponent(path)}`);
  const data = await res.json();
  if (data.error) { setBanner(data.error, 'err'); return; }
  document.getElementById('lint-summary').textContent = `${data.files_scanned} files • ${data.findings.length} finding(s)`;
  const list = document.getElementById('lint-list');
  if (!data.findings.length) {
    list.innerHTML = '<div class="p-3 rounded-lg bg-emerald-950/50 border border-emerald-800 text-emerald-300">✅ No Flagsmith experimentation wiring issues found.</div>';
    setBanner('AST lint passed with 0 errors.', 'ok');
    return;
  }
  list.innerHTML = data.findings.map(f => `
    <div class="p-3 rounded-lg bg-slate-950 border border-slate-800 space-y-1">
      <div class="flex items-center justify-between">
        <span class="font-mono text-xs font-bold px-2 py-0.5 rounded bg-rose-500/20 text-rose-300">${f.rule_id}</span>
        <span class="font-mono text-xs text-slate-400">${f.file}:${f.line}</span>
      </div>
      <p class="text-slate-200">${f.message}</p>
      <p class="text-xs text-emerald-400">Fix: ${f.fix_hint}</p>
    </div>
  `).join('');
  setBanner(`AST lint found ${data.findings.length} issue(s).`, 'info');
}

function renderChart(broken, fixed) {
  const ctx = document.getElementById('receiptChart').getContext('2d');
  if (chart) chart.destroy();
  chart = new Chart(ctx, {
    type: 'bar',
    data: {
      labels: ['Exposure Conservation %', 'Conversion Conservation %'],
      datasets: [
        {
          label: `Faulty (${broken.fault_injected})`,
          data: [broken.conservation.exposure_conservation_pct, broken.conservation.conversion_conservation_pct],
          backgroundColor: 'rgba(244, 63, 94, 0.75)'
        },
        {
          label: 'Fixed (Clean SDK)',
          data: [fixed.conservation.exposure_conservation_pct, fixed.conservation.conversion_conservation_pct],
          backgroundColor: 'rgba(16, 185, 129, 0.75)'
        }
      ]
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      scales: {
        y: { beginAtZero: true, max: 110, ticks: { color: '#94a3b8' }, grid: { color: '#1e293b' } },
        x: { ticks: { color: '#cbd5e1' }, grid: { display: false } }
      },
      plugins: { legend: { labels: { color: '#e2e8f0' } } }
    }
  });
}

async function runProveRule(ruleId) {
  setBanner(`Running live Placebo Proof Receipt for ${ruleId} on Self-Hosted Flagsmith...`);
  const res = await fetch(`/api/prove/rule?rule=${encodeURIComponent(ruleId)}&users=100`, { method: 'POST' });
  const data = await res.json();
  if (data.error) { setBanner(data.error, 'err'); return; }
  renderChart(data.broken, data.fixed);
  document.getElementById('receipt-details').innerHTML = `
    <div><span class="text-rose-400 font-semibold">Broken (${data.broken.fault_injected}):</span>
      Stored ${data.broken.conservation.stored_exposures}/${data.broken.conservation.sent_exposures} exposures,
      ${data.broken.conservation.stored_conversions}/${data.broken.conservation.sent_conversions} conversions
      (Exp #${data.broken.experiment_id})</div>
    <div><span class="text-emerald-400 font-semibold">Fixed:</span>
      Stored ${data.fixed.conservation.stored_exposures}/${data.fixed.conservation.sent_exposures} exposures,
      ${data.fixed.conservation.stored_conversions}/${data.fixed.conservation.sent_conversions} conversions
      (Exp #${data.fixed.experiment_id})</div>
  `;
  setBanner(`Proof Receipt ready for ${ruleId}.`, 'ok');
}

function appendChaosRows(rows, replace=true) {
  const tbody = document.getElementById('chaos-tbody');
  const html = rows.map(r => `
    <tr>
      <td class="py-2.5 pr-4 font-mono text-xs">${r.name} (#${r.experiment_id})</td>
      <td class="py-2.5 pr-4 text-xs text-slate-400">${r.fault_injected}</td>
      <td class="py-2.5 pr-4">${r.planted_lift_pct}%</td>
      <td class="py-2.5 pr-4">${r.conservation.exposure_conservation_pct}% / ${r.conservation.conversion_conservation_pct}%</td>
      <td class="py-2.5 pr-4 font-mono text-xs">${r.srm.p_value.toExponential(2)} ${r.srm.flagged ? '🚨' : '✅'}</td>
      <td class="py-2.5 pr-4 font-mono text-xs text-slate-400">${r.srm.flagsmith_reported_srm ?? 'null'}</td>
      <td class="py-2.5">${r.verdict_ok
        ? '<span class="px-2 py-0.5 rounded text-xs bg-emerald-500/20 text-emerald-300">HEALTHY</span>'
        : '<span class="px-2 py-0.5 rounded text-xs bg-rose-500/20 text-rose-300">FAULT DETECTED</span>'}</td>
    </tr>
  `).join('');
  tbody.innerHTML = replace ? html : html + tbody.innerHTML;
}

async function runChaos() {
  setBanner('Running Placebo Jepsen Chaos Suite (4 fault scenarios against Self-Hosted Flagsmith)...');
  const res = await fetch('/api/prove/chaos?users=100', { method: 'POST' });
  const data = await res.json();
  if (data.error) { setBanner(data.error, 'err'); return; }
  appendChaosRows(data.results, true);
  setBanner('Jepsen Chaos Suite completed.', 'ok');
}

async function runCanary() {
  setBanner('Running 0%-lift synthetic A/A Canary...');
  const res = await fetch('/api/canary?users=100', { method: 'POST' });
  const data = await res.json();
  if (data.error) { setBanner(data.error, 'err'); return; }
  appendChaosRows([data.result], false);
  setBanner(data.result.verdict_ok ? 'Canary healthy.' : 'Canary detected pipeline distortion!', data.result.verdict_ok ? 'ok' : 'err');
}

checkStatus().then(runLint);
</script>
</body>
</html>
"""


def create_app(default_path: str = "examples/checkout-demo") -> FastAPI:
    app = FastAPI(title="FlagSpec + Placebo Control Room")

    def _load_manifest(cfg: Settings) -> FlagsmithManifest:
        raw: dict[str, Any] = {}
        local_manifest = Path("flagsmith-manifest.json")
        demo_manifest = Path("examples/checkout-demo/flagsmith-manifest.json")
        if cfg.admin_token and cfg.project_id and cfg.env_key:
            try:
                admin = FlagsmithAdminClient(cfg.api_url, cfg.admin_token)
                raw = admin.export_manifest(cfg.project_id, cfg.env_key, local_manifest)
            except Exception:  # noqa: BLE001
                pass
        if not raw and local_manifest.exists():
            raw = json.loads(local_manifest.read_text(encoding="utf-8"))
        elif not raw and demo_manifest.exists():
            raw = json.loads(demo_manifest.read_text(encoding="utf-8"))
        return FlagsmithManifest.from_raw(raw)

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return HTML_PAGE.replace("__DEFAULT_PATH__", default_path)

    @app.get("/api/status")
    def status() -> dict[str, Any]:
        cfg = Settings.load()
        return {
            "configured": bool(cfg.admin_token and cfg.project_id and cfg.env_key),
            "api_url": cfg.api_url,
            "project_id": cfg.project_id,
            "env_key": cfg.env_key,
        }

    @app.get("/api/lint")
    async def api_lint(path: str = Query(default_path)) -> JSONResponse:
        target = Path(path)
        if not target.exists():
            return JSONResponse({"error": f"Path not found: {path}"}, status_code=404)
        cfg = Settings.load()
        manifest = await run_in_threadpool(_load_manifest, cfg)
        report = await run_in_threadpool(lint_paths, [target], manifest)
        return JSONResponse(json.loads(report.model_dump_json()))

    def _get_runner() -> PlaceboRunner:
        cfg = Settings.load()
        if not (cfg.admin_token and cfg.project_id and cfg.env_key):
            raise RuntimeError("Missing Flagsmith credentials. Run `flagspec bootstrap` first.")
        admin = FlagsmithAdminClient(cfg.api_url, cfg.admin_token)
        return PlaceboRunner(admin, cfg.project_id, cfg.env_key, cfg.sdk_api_url)

    @app.post("/api/prove/rule")
    async def api_prove_rule(rule: str = "FS002", users: int = 100) -> JSONResponse:
        try:
            runner = _get_runner()
            broken, fixed = await run_in_threadpool(runner.prove_rule, rule, users)
            return JSONResponse({"broken": asdict(broken), "fixed": asdict(fixed)})
        except Exception as exc:  # noqa: BLE001
            cause = exc.__cause__
            detail = str(exc)
            while cause is not None:
                detail = f"{type(cause).__name__}: {cause}"
                cause = cause.__cause__
            return JSONResponse(
                {"error": f"Flagsmith proof failed: {detail}"},
                status_code=502,
            )

    @app.post("/api/prove/chaos")
    async def api_prove_chaos(users: int = 100) -> JSONResponse:
        try:
            runner = _get_runner()
            results = await run_in_threadpool(runner.run_chaos_suite, users)
            return JSONResponse({"results": [asdict(r) for r in results]})
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/canary")
    async def api_canary(users: int = 100) -> JSONResponse:
        try:
            runner = _get_runner()
            res = await run_in_threadpool(runner.run_canary, users)
            return JSONResponse({"result": asdict(res)})
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": str(exc)}, status_code=400)

    return app