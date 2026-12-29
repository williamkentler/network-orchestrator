"""FastAPI HTTP API + lightweight zero-Node dashboard for Pi 3 hosts."""

from __future__ import annotations

import os
import secrets
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from .. import __version__
from ..config import AppSettings, load_site_bundle
from ..engine import OrchestratorCoordinator
from ..mcp_server import dispatch_mcp_jsonrpc, is_allowed_mcp_client
from ..storage import FlightRecorder


def _detect_git_sha() -> str:
    env_sha = os.environ.get("NETORCH_GIT_SHA")
    if env_sha:
        return env_sha[:8]
    repo_root = Path(__file__).resolve().parents[3]
    try:
        out = subprocess.check_output(
            ["git", "-C", str(repo_root), "rev-parse", "--short", "HEAD"],
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        return out.decode("utf-8").strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"

_DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>network-orchestrator</title>
  <style>
    :root { --bg:#0f172a; --card:#1e293b; --fg:#f1f5f9; --muted:#94a3b8; --ok:#22c55e; --warn:#f59e0b; --err:#ef4444; --accent:#38bdf8; }
    body { margin:0; font-family:system-ui,sans-serif; background:var(--bg); color:var(--fg); line-height:1.5; }
    header { padding:1rem 1.5rem; border-bottom:1px solid #334155; display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:.75rem; }
    main { max-width:1100px; margin:0 auto; padding:1.5rem; display:grid; gap:1.25rem; }
    .card { background:var(--card); border:1px solid #334155; border-radius:10px; padding:1.1rem 1.25rem; }
    h1 { font-size:1.2rem; margin:0; } h2 { font-size:1rem; margin:0 0 .75rem; color:var(--accent); }
    .badge { display:inline-block; padding:.15rem .5rem; border-radius:999px; font-size:.75rem; font-weight:600; text-transform:uppercase; }
    .ready,.up,.healthy { background:#14532d; color:#86efac; }
    .degraded,.attention_needed,.warning { background:#78350f; color:#fde68a; }
    .blocked,.down,.critical { background:#7f1d1d; color:#fca5a5; }
    .unknown,.info { background:#334155; color:#cbd5e1; }
    table { width:100%; border-collapse:collapse; font-size:.9rem; }
    th,td { text-align:left; padding:.45rem .5rem; border-bottom:1px solid #334155; }
    .muted { color:var(--muted); font-size:.85rem; }
    button { background:var(--accent); color:#0f172a; border:none; border-radius:6px; padding:.4rem .8rem; font-weight:600; cursor:pointer; }
  </style>
</head>
<body>
  <header>
    <div><h1 id="siteTitle">network-orchestrator</h1><div class="muted" id="headline">Loading...</div></div>
    <div><button onclick="toggleBurst()">Toggle Burst Diagnostics</button></div>
  </header>
  <main>
    <section class="card">
      <h2>Hardware Capabilities &amp; Bottlenecks</h2>
      <div id="bottlenecks" class="muted">Loading...</div>
    </section>
    <section class="card">
      <h2>Observed Digital Twin</h2>
      <table><thead><tr><th>Role ID</th><th>Device</th><th>Status</th><th>Assurance</th><th>Uptime</th><th>Link / Details</th></tr></thead>
      <tbody id="devices"></tbody></table>
    </section>
    <section class="card">
      <h2>Recent Incidents (Last 7 Days)</h2>
      <div id="incidents" class="muted">Loading...</div>
    </section>
  </main>
  <script>
    async function load() {
      const [sum, bn, twin] = await Promise.all([
        fetch('/api/v1/summary?hours=168').then(r => r.json()),
        fetch('/api/v1/bottlenecks').then(r => r.json()),
        fetch('/api/v1/twin').then(r => r.json()),
      ]);
      document.getElementById('siteTitle').textContent = sum.site_name + ' — network-orchestrator';
      document.getElementById('headline').textContent = sum.headline;
      document.getElementById('bottlenecks').innerHTML = bn.map(b => `
        <div style="margin-bottom:.85rem;padding-bottom:.75rem;border-bottom:1px solid #334155">
          <span class="badge ${b.status}">${b.status}</span> <strong>${b.goal_title}</strong>
          <div style="margin-top:.25rem">${b.plain_english_reason}</div>
          ${b.what_if_upgrade ? `<div class="muted" style="margin-top:.25rem"><strong>What-If Upgrade:</strong> ${b.what_if_upgrade.action} → Unlocks: ${b.what_if_upgrade.unlocks.join('; ')}</div>` : ''}
        </div>`).join('') || 'No site goals defined.';
      function fmtUptime(s) {
        if (s == null) return '—';
        const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
        return d > 0 ? `${d}d ${h}h` : `${h}h ${m}m`;
      }
      document.getElementById('devices').innerHTML = twin.devices.map(d => {
        const obs = twin.observations[d.identity.role_id] || {status:'unknown', assurance:'inferred', metrics:{}};
        const m = obs.metrics || {};
        const details = [];
        if (m.link_speed_mbps != null) details.push(`${m.link_speed_mbps} Mbps` + (m.uplink_device_port ? ` (via P${m.uplink_device_port})` : ''));
        if (m.cpu_util != null) details.push(`CPU ${m.cpu_util}% / Mem ${m.mem_util}%`);
        if (obs.client_count != null) details.push(`${obs.client_count} clients`);
        if (m.switch_name && m.switch_port) details.push(`${m.switch_name} P${m.switch_port}`);
        if (obs.latency_ms != null) details.push(`${obs.latency_ms} ms`);
        return `<tr><td><code>${d.identity.role_id}</code></td><td>${d.identity.display_name}</td>
          <td><span class="badge ${obs.status}">${obs.status}</span></td><td>${obs.assurance}</td>
          <td>${fmtUptime(obs.uptime_seconds)}</td><td class="muted">${details.join(' · ') || '—'}</td></tr>`;
      }).join('');
      document.getElementById('incidents').innerHTML = sum.recent_incidents.length
        ? sum.recent_incidents.map(i => `<div style="margin-bottom:.5rem"><span class="badge ${i.severity}">${i.category}</span> <strong>${i.title}</strong> — ${i.plain_english_summary}</div>`).join('')
        : 'No incidents recorded in this window.';
    }
    async function toggleBurst() {
      await fetch('/api/v1/diagnostics/burst', {method:'POST'});
      load();
    }
    load();
  </script>
</body>
</html>
"""


def create_app(
    settings: AppSettings | None = None,
    *,
    start_background_loops: bool = True,
) -> FastAPI:
    cfg = settings or AppSettings()
    bundle = load_site_bundle(cfg.site_dir)
    recorder = FlightRecorder(cfg.data_dir)
    coordinator = OrchestratorCoordinator(bundle, recorder, cfg)
    git_sha = _detect_git_sha()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if start_background_loops:
            await coordinator.start()
        else:
            await coordinator.probe_all_capabilities()
        try:
            yield
        finally:
            if start_background_loops:
                await coordinator.stop()
            else:
                recorder.close()

    app = FastAPI(
        title="network-orchestrator",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.coordinator = coordinator
    app.state.settings = cfg

    @app.get("/", response_class=HTMLResponse)
    async def dashboard() -> str:
        return _DASHBOARD_HTML

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "git_sha": git_sha,
            "site_id": bundle.site.site_id,
            "read_only": cfg.read_only,
            "burst_mode": coordinator.burst_mode_active,
        }

    @app.post("/mcp")
    async def mcp_endpoint(request: Request) -> dict[str, Any]:
        """Tailscale + Bearer-token guarded Read-Only MCP JSON-RPC 2.0 endpoint."""
        client_host = request.client.host if request.client else None
        if not is_allowed_mcp_client(client_host):
            raise HTTPException(
                status_code=403,
                detail="MCP endpoint only accepts loopback or Tailscale (100.64.0.0/10) clients.",
            )

        expected_token = cfg.mcp_bearer_token
        if expected_token:
            auth = request.headers.get("authorization", "")
            prefix = "Bearer "
            supplied = auth[len(prefix) :] if auth.startswith(prefix) else ""
            if not secrets.compare_digest(supplied, expected_token):
                raise HTTPException(status_code=401, detail="Invalid or missing MCP bearer token.")
        elif client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            raise HTTPException(
                status_code=503,
                detail="NETORCH_MCP_BEARER_TOKEN must be configured for remote Tailscale MCP access.",
            )

        body = await request.json()
        return await dispatch_mcp_jsonrpc(body, coordinator)

    @app.get("/api/v1/summary")
    async def summary(hours: int = Query(default=168, ge=1, le=2160)) -> dict[str, Any]:
        return coordinator.since_last_visit(hours=hours).model_dump(mode="json")

    @app.get("/api/v1/twin")
    async def twin() -> dict[str, Any]:
        return {
            "site": bundle.site.model_dump(mode="json"),
            "devices": [d.model_dump(mode="json") for d in bundle.topology.devices],
            "links": [l.model_dump(mode="json") for l in bundle.topology.links],
            "power_links": [p.model_dump(mode="json") for p in bundle.topology.power_links],
            "observations": {
                k: v.model_dump(mode="json") for k, v in recorder.observations.items()
            },
            "capabilities": {
                k: v.model_dump(mode="json") for k, v in recorder.capabilities.items()
            },
        }

    @app.get("/api/v1/bottlenecks")
    async def bottlenecks() -> list[dict[str, Any]]:
        return [f.model_dump(mode="json") for f in coordinator.bottlenecks()]

    @app.get("/api/v1/clients")
    async def clients() -> list[dict[str, Any]]:
        return coordinator.active_clients()

    @app.get("/api/v1/incidents")
    async def incidents(
        hours: int = Query(default=168, ge=1, le=2160),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> list[dict[str, Any]]:
        return [i.model_dump(mode="json") for i in recorder.list_incidents(since_hours=hours, limit=limit)]

    @app.get("/api/v1/incidents/{incident_id}/snapshot")
    async def incident_snapshot(incident_id: str) -> dict[str, Any]:
        snap = recorder.get_fault_snapshot(incident_id)
        if snap is None:
            raise HTTPException(status_code=404, detail="Fault snapshot not found")
        return snap.model_dump(mode="json")

    @app.get("/api/v1/diagnostics/export-fixture/{incident_id}")
    async def export_fixture(incident_id: str) -> dict[str, Any]:
        fixture = recorder.export_redacted_fixture(incident_id)
        if fixture is None:
            raise HTTPException(status_code=404, detail="Fault snapshot not found for incident")
        return fixture

    @app.post("/api/v1/diagnostics/burst")
    async def toggle_burst(duration_seconds: int | None = None) -> dict[str, Any]:
        if coordinator.burst_mode_active:
            coordinator.disable_burst_mode()
            return {"burst_mode": False}
        until = coordinator.enable_burst_mode(duration_seconds=duration_seconds)
        return {"burst_mode": True, "active_until": until.isoformat()}

    return app
