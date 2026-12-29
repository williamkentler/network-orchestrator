"""FastAPI HTTP API + Tailscale/loopback access guard + typed OpenAPI contracts.

Serves:
- Typed ``/api/v1/*`` JSON endpoints (backing the upcoming React SPA via ``openapi-typescript``)
- Tailscale + Bearer-token guarded read-only ``/mcp`` JSON-RPC 2.0 endpoint
- Prebuilt SPA static bundle (when ``NETORCH_UI_DIST_DIR`` exists) or built-in fallback dashboard
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .. import __version__
from ..config import AppSettings, load_site_bundle
from ..engine import OrchestratorCoordinator
from ..mcp_server import (
    dispatch_mcp_jsonrpc,
    is_allowed_mcp_client,
    is_allowed_tailnet_or_loopback,
)
from ..models import (
    BottleneckFinding,
    FaultSnapshot,
    IncidentEvent,
    PluginIssue,
    SinceLastVisitSummary,
)
from ..plugins import ObservedClient, PluginDescriptor
from ..service import OrchestratorService
from ..storage import FlightRecorder
from .schemas import (
    BurstModeRequest,
    BurstStatusResponse,
    DeviceDetailResponse,
    DiscoveryResponse,
    FixtureExportResponse,
    HealthResponse,
    Layer3TopologyResponse,
    TelemetrySeriesResponse,
    TwinSnapshotResponse,
)


def _resolve_ui_dist_dir(configured: Path | None) -> Path | None:
    """Resolve prebuilt React SPA directory (explicit config -> /opt/netorch/ui-dist -> repo ui/dist)."""
    if configured is not None:
        return configured if (configured / "index.html").is_file() else None
    for candidate in (
        Path("/opt/netorch/ui-dist"),
        Path(__file__).resolve().parents[3] / "ui" / "dist",
    ):
        if (candidate / "index.html").is_file():
            return candidate
    return None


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
    :root { --bg:#0f172a; --card:#1e293b; --card2:#162032; --fg:#f1f5f9; --muted:#94a3b8; --border:#334155; --ok:#22c55e; --warn:#f59e0b; --err:#ef4444; --accent:#38bdf8; }
    * { box-sizing:border-box; }
    body { margin:0; font-family:system-ui,-apple-system,sans-serif; background:var(--bg); color:var(--fg); line-height:1.5; }
    header { padding:1rem 1.5rem; border-bottom:1px solid var(--border); display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:.75rem; background:#0b1220; }
    main { max-width:1240px; margin:0 auto; padding:1.25rem; display:grid; gap:1.25rem; }
    .card { background:var(--card); border:1px solid var(--border); border-radius:10px; padding:1.1rem 1.25rem; }
    h1 { font-size:1.2rem; margin:0; } h2 { font-size:1rem; margin:0 0 .75rem; color:var(--accent); display:flex; justify-content:space-between; align-items:center; gap:.5rem; }
    .badge { display:inline-block; padding:.14rem .5rem; border-radius:999px; font-size:.72rem; font-weight:600; text-transform:uppercase; letter-spacing:.02em; }
    .ready,.up,.healthy { background:#14532d; color:#86efac; }
    .degraded,.attention_needed,.warning,.unmodeled { background:#78350f; color:#fde68a; }
    .blocked,.down,.critical { background:#7f1d1d; color:#fca5a5; }
    .unknown,.info,.modeled { background:#334155; color:#cbd5e1; }
    table { width:100%; border-collapse:collapse; font-size:.86rem; }
    th,td { text-align:left; padding:.45rem .5rem; border-bottom:1px solid var(--border); vertical-align:top; }
    .muted { color:var(--muted); font-size:.83rem; }
    .btn-row { display:flex; gap:.5rem; flex-wrap:wrap; }
    button { background:var(--accent); color:#0f172a; border:none; border-radius:6px; padding:.4rem .8rem; font-weight:600; font-size:.82rem; cursor:pointer; }
    button.secondary { background:#334155; color:var(--fg); }
    button:hover { opacity:.9; }
    .map-wrap { width:100%; overflow-x:auto; background:var(--card2); border:1px solid var(--border); border-radius:8px; padding:.5rem; }
    svg.netmap { display:block; min-width:860px; width:100%; height:auto; }
    .node-group { cursor:pointer; transition:opacity .15s; }
    .node-group.dimmed { opacity:.25; }
    .edge-path { transition:opacity .15s; }
    .edge-path.dimmed { opacity:.15; }
    .inspector { margin-top:.75rem; padding:.75rem 1rem; background:var(--card2); border:1px solid var(--border); border-radius:8px; font-size:.85rem; }
    .legend { display:flex; gap:1rem; flex-wrap:wrap; font-size:.78rem; color:var(--muted); margin-bottom:.5rem; }
    .dot { display:inline-block; width:9px; height:9px; border-radius:50%; margin-right:4px; vertical-align:middle; }
  </style>
</head>
<body>
  <header>
    <div>
      <h1 id="siteTitle">network-orchestrator</h1>
      <div class="muted" id="headline">Loading...</div>
    </div>
    <div class="btn-row">
      <button class="secondary" onclick="runDiscovery()">Scan LAN Discovery</button>
      <button onclick="toggleBurst()">Toggle Burst Diagnostics</button>
    </div>
  </header>
  <main>
    <section class="card">
      <h2>
        <span>Visual Network Map</span>
        <span class="muted" id="mapHint">Click any node to highlight its downstream blast radius</span>
      </h2>
      <div class="legend">
        <span><i class="dot" style="background:#22c55e"></i>Up</span>
        <span><i class="dot" style="background:#f59e0b"></i>Degraded</span>
        <span><i class="dot" style="background:#ef4444"></i>Down</span>
        <span><i class="dot" style="background:#64748b"></i>Passive / Unprobed</span>
        <span><strong style="color:#f59e0b">---</strong> Fragile Link (Powerline / Legacy)</span>
        <span><strong style="color:#38bdf8">&#8212;</strong> Fibre / Gigabit</span>
      </div>
      <div class="map-wrap"><svg id="netmap" class="netmap" viewBox="0 0 1120 480"></svg></div>
      <div id="inspector" class="inspector muted">Click any device on the map to inspect hardware details, live metrics, and downstream blast radius.</div>
    </section>

    <section class="card">
      <h2>Hardware Capabilities &amp; Bottlenecks</h2>
      <div id="bottlenecks" class="muted">Loading...</div>
    </section>

    <section class="card">
      <h2>
        <span>LAN Discovery &amp; Unmodeled Devices</span>
        <span class="muted" id="discoverySummary"></span>
      </h2>
      <table>
        <thead><tr><th>Status</th><th>MAC / Vendor (OUI)</th><th>IP / Hostname</th><th>Switch / AP Location</th><th>Banner / SNMP / Sources</th></tr></thead>
        <tbody id="discovery"></tbody>
      </table>
    </section>

    <section class="card">
      <h2>Observed Digital Twin</h2>
      <table>
        <thead><tr><th>Role ID</th><th>Device</th><th>Status</th><th>Assurance</th><th>Uptime</th><th>Link / Details</th></tr></thead>
        <tbody id="devices"></tbody>
      </table>
    </section>

    <section class="card">
      <h2>Recent Incidents (Last 7 Days)</h2>
      <div id="incidents" class="muted">Loading...</div>
    </section>
  </main>

  <script>
    let LAST_TWIN = null;
    let SELECTED_NODE = null;

    function fmtUptime(s) {
      if (s == null) return '—';
      const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
      return d > 0 ? `${d}d ${h}h` : `${h}h ${m}m`;
    }

    function esc(str) {
      return String(str ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    }

    function renderNetworkMap(twin) {
      const svg = document.getElementById('netmap');
      const devices = twin.devices || [];
      const links = twin.links || [];
      const obsMap = twin.observations || {};

      const devById = Object.fromEntries(devices.map(d => [d.identity.role_id, d]));
      const childrenByUp = {};
      const upByChild = {};
      links.forEach(l => {
        (childrenByUp[l.upstream] ||= []).push(l.downstream);
        (upByChild[l.downstream] ||= []).push(l.upstream);
      });

      const linkedIds = new Set();
      links.forEach(l => { linkedIds.add(l.upstream); linkedIds.add(l.downstream); });
      const isolated = devices.filter(d => !linkedIds.has(d.identity.role_id));
      const connected = devices.filter(d => linkedIds.has(d.identity.role_id));

      const roots = connected.filter(d => !(upByChild[d.identity.role_id]?.length));
      const depth = {};
      const q = roots.map(r => [r.identity.role_id, 0]);
      while (q.length) {
        const [id, dep] = q.shift();
        if (depth[id] != null && depth[id] >= dep) continue;
        depth[id] = dep;
        (childrenByUp[id] || []).forEach(ch => q.push([ch, dep + 1]));
      }
      connected.forEach(d => { if (depth[d.identity.role_id] == null) depth[d.identity.role_id] = 0; });

      const layers = {};
      connected.forEach(d => (layers[depth[d.identity.role_id]] ||= []).push(d));
      const layerKeys = Object.keys(layers).map(Number).sort((a,b) => a - b);

      const nodeW = 166, nodeH = 54, colGap = 24, rowGap = 86;
      const mainWidth = Math.max(820, Math.max(...layerKeys.map(k => layers[k].length), 1) * (nodeW + colGap) + 40);
      const isoWidth = isolated.length ? 220 : 0;
      const totalW = mainWidth + isoWidth + 20;
      const totalH = Math.max(380, layerKeys.length * rowGap + 70, isolated.length * 88 + 90);
      svg.setAttribute('viewBox', `0 0 ${totalW} ${totalH}`);

      const pos = {};
      layerKeys.forEach((k, rowIdx) => {
        const row = layers[k];
        const rowW = row.length * nodeW + (row.length - 1) * colGap;
        const startX = Math.max(20, (mainWidth - rowW) / 2);
        const y = 30 + rowIdx * rowGap;
        row.forEach((d, idx) => {
          pos[d.identity.role_id] = { x: startX + idx * (nodeW + colGap), y };
        });
      });

      isolated.forEach((d, idx) => {
        pos[d.identity.role_id] = { x: mainWidth + 24, y: 54 + idx * 82 };
      });

      const statusColor = s => ({ up:'#22c55e', degraded:'#f59e0b', down:'#ef4444' }[s] || '#64748b');

      const highlighted = new Set();
      if (SELECTED_NODE && devById[SELECTED_NODE]) {
        highlighted.add(SELECTED_NODE);
        (devById[SELECTED_NODE].downstream_role_ids || []).forEach(c => highlighted.add(c));
      }

      let html = '';
      if (isolated.length) {
        html += `<rect x="${mainWidth + 10}" y="18" width="${isoWidth}" height="${isolated.length * 82 + 48}" rx="10" fill="none" stroke="#475569" stroke-dasharray="6 4" />`;
        html += `<text x="${mainWidth + 22}" y="38" fill="#94a3b8" font-size="11" font-weight="600">ISOLATED / SEPARATE FABRICS</text>`;
      }

      links.forEach(l => {
        const a = pos[l.upstream], b = pos[l.downstream];
        if (!a || !b) return;
        const x1 = a.x + nodeW / 2, y1 = a.y + nodeH;
        const x2 = b.x + nodeW / 2, y2 = b.y;
        const midY = (y1 + y2) / 2;
        const fragile = l.medium === 'powerline' || l.medium === 'legacy_cat5';
        const fibre = l.medium === 'os2_fibre' || l.medium === 'om_fibre';
        const stroke = fragile ? '#f59e0b' : (fibre ? '#38bdf8' : '#475569');
        const dash = fragile ? 'stroke-dasharray="7 4"' : '';
        const width = fragile ? 2.6 : 1.8;
        const dimmed = SELECTED_NODE && !(highlighted.has(l.upstream) && highlighted.has(l.downstream)) ? 'dimmed' : '';
        const dObs = obsMap[l.downstream];
        const speed = dObs?.uplink?.link_speed_mbps ?? dObs?.metrics?.link_speed_mbps;
        let lbl = '';
        if (fragile) lbl = `⚠ ${l.medium.toUpperCase()}` + (speed ? ` · ${speed}M` : '');
        else if (speed) lbl = `${speed}M`;
        else if (fibre) lbl = 'OS2 Fibre';

        html += `<path class="edge-path ${dimmed}" d="M ${x1} ${y1} C ${x1} ${midY}, ${x2} ${midY}, ${x2} ${y2}" fill="none" stroke="${stroke}" stroke-width="${width}" ${dash} />`;
        if (lbl) {
          const lx = (x1 + x2) / 2, ly = midY - 2;
          html += `<g class="edge-path ${dimmed}"><rect x="${lx - 48}" y="${ly - 10}" width="96" height="16" rx="4" fill="#0f172a" stroke="${stroke}" stroke-width="1" />`;
          html += `<text x="${lx}" y="${ly + 2}" text-anchor="middle" fill="${fragile ? '#fde68a' : '#cbd5e1'}" font-size="9.5" font-weight="600">${esc(lbl)}</text></g>`;
        }
      });

      devices.forEach(d => {
        const id = d.identity.role_id;
        const p = pos[id];
        if (!p) return;
        const obs = obsMap[id] || { status:'unknown', metrics:{} };
        const col = statusColor(obs.status);
        const isSel = SELECTED_NODE === id;
        const dimmed = SELECTED_NODE && !highlighted.has(id) ? 'dimmed' : '';
        const isCrit = ['gateway','core_switch','controller','wan_modem'].includes(d.role) || (d.critical_tags?.length > 0);
        const noUps = isCrit && d.location !== 'external' && !d.ups_protected;

        const sub = [];
        if (obs.latency_ms != null) sub.push(`${obs.latency_ms}ms`);
        if (obs.uptime_seconds != null) sub.push(fmtUptime(obs.uptime_seconds));
        if (obs.client_count != null) sub.push(`${obs.client_count}c`);
        if (noUps) sub.push('No UPS');

        const titleTxt = d.identity.display_name.length > 22 ? d.identity.display_name.slice(0, 21) + '…' : d.identity.display_name;
        html += `<g class="node-group ${dimmed}" onclick="selectNode('${esc(id)}')">`;
        html += `<rect x="${p.x}" y="${p.y}" width="${nodeW}" height="${nodeH}" rx="8" fill="#1e293b" stroke="${isSel ? '#38bdf8' : col}" stroke-width="${isSel ? 2.8 : 1.6}" />`;
        html += `<circle cx="${p.x + 13}" cy="${p.y + 18}" r="4.5" fill="${col}" />`;
        html += `<text x="${p.x + 24}" y="${p.y + 21}" fill="#f1f5f9" font-size="11" font-weight="600">${esc(titleTxt)}</text>`;
        html += `<text x="${p.x + 12}" y="${p.y + 39}" fill="${noUps ? '#fde68a' : '#94a3b8'}" font-size="9.5">${esc(sub.join(' · ') || d.role)}</text>`;
        html += `</g>`;
      });

      svg.innerHTML = html;

      if (SELECTED_NODE && devById[SELECTED_NODE]) {
        const d = devById[SELECTED_NODE];
        const obs = obsMap[SELECTED_NODE] || {};
        const downList = d.downstream_role_ids || [];
        document.getElementById('inspector').innerHTML = `
          <strong>${esc(d.identity.display_name)}</strong> (<code>${esc(SELECTED_NODE)}</code>)
          &nbsp;<span class="badge ${esc(obs.status || 'unknown')}">${esc(obs.status || 'unknown')}</span>
          &nbsp;<span class="muted">Role: ${esc(d.role)} · Domain: ${esc(d.domain)} · Location: ${esc(d.location)} · IP: ${esc(d.management_ip || '—')} · MAC: ${esc(d.identity.hardware?.mac_address || '—')}</span>
          <div style="margin-top:.3rem"><strong>Blast Radius:</strong> ${downList.length} downstream device(s) depend on this node${downList.length ? ': ' + downList.map(esc).join(', ') : '.'}</div>
          ${d.notes ? `<div class="muted" style="margin-top:.2rem">${esc(d.notes)}</div>` : ''}
        `;
      }
    }

    function selectNode(roleId) {
      SELECTED_NODE = (SELECTED_NODE === roleId) ? null : roleId;
      if (LAST_TWIN) renderNetworkMap(LAST_TWIN);
      if (!SELECTED_NODE) {
        document.getElementById('inspector').textContent = 'Click any device on the map to inspect hardware details, live metrics, and downstream blast radius.';
      }
    }

    async function load() {
      const [sum, bn, twin, disc] = await Promise.all([
        fetch('/api/v1/summary?hours=168').then(r => r.json()),
        fetch('/api/v1/bottlenecks').then(r => r.json()),
        fetch('/api/v1/twin').then(r => r.json()),
        fetch('/api/v1/discovery').then(r => r.json()),
      ]);
      LAST_TWIN = twin;
      renderNetworkMap(twin);

      document.getElementById('siteTitle').textContent = sum.site_name + ' — network-orchestrator';
      document.getElementById('headline').textContent = sum.headline;

      document.getElementById('bottlenecks').innerHTML = bn.map(b => `
        <div style="margin-bottom:.85rem;padding-bottom:.75rem;border-bottom:1px solid #334155">
          <span class="badge ${esc(b.status)}">${esc(b.status)}</span> <strong>${esc(b.goal_title)}</strong>
          <div style="margin-top:.25rem">${esc(b.plain_english_reason)}</div>
          ${b.what_if_upgrade ? `<div class="muted" style="margin-top:.25rem"><strong>What-If Upgrade:</strong> ${esc(b.what_if_upgrade.action)} &rarr; Unlocks: ${esc(b.what_if_upgrade.unlocks.join('; '))}</div>` : ''}
        </div>`).join('') || 'No site goals defined.';

      document.getElementById('discoverySummary').textContent = `${disc.total} seen · ${disc.unmodeled_count} unmodeled`;
      document.getElementById('discovery').innerHTML = (disc.devices || []).map(d => {
        const loc = d.switch_name ? `${d.switch_name} P${d.switch_port ?? '?'}` : (d.ap_name ? `${d.ap_name} (${d.ssid || 'Wi-Fi'})` : 'Local ARP');
        const info = [];
        if (d.http_title) info.push(`HTTP: "${d.http_title}"`);
        if (d.http_server) info.push(`Server: ${d.http_server}`);
        if (d.snmp_sys_descr) info.push(`SNMP: ${d.snmp_sys_descr}`);
        if (d.open_ports?.length) info.push(`Ports: ${d.open_ports.join(',')}`);
        info.push(d.sources.join(', '));
        return `<tr>
          <td><span class="badge ${d.is_modeled ? 'modeled' : 'unmodeled'}">${d.is_modeled ? esc(d.modeled_role_id) : 'unmodeled'}</span></td>
          <td><code>${esc(d.mac_address)}</code><div class="muted">${esc(d.vendor)}</div></td>
          <td>${esc(d.ip_address || '—')}<div class="muted">${esc(d.hostname || '')}</div></td>
          <td>${esc(loc)}</td>
          <td class="muted">${esc(info.join(' · '))}</td>
        </tr>`;
      }).join('') || '<tr><td colspan="5" class="muted">No discovered devices yet — click "Scan LAN Discovery".</td></tr>';

      document.getElementById('devices').innerHTML = twin.devices.map(d => {
        const obs = twin.observations[d.identity.role_id] || {status:'unknown', assurance:'inferred', metrics:{}};
        const m = obs.metrics || {};
        const details = [];
        const speed = obs.uplink?.link_speed_mbps ?? m.link_speed_mbps;
        const upPort = obs.uplink?.parent_port ?? m.uplink_device_port;
        if (speed != null) details.push(`${speed} Mbps` + (upPort ? ` (via P${upPort})` : ''));
        const cpu = obs.system?.cpu_pct ?? m.cpu_util;
        const mem = obs.system?.memory_pct ?? m.mem_util;
        if (cpu != null) details.push(`CPU ${cpu}% / Mem ${mem ?? '?'}%`);
        if (obs.client_count != null) details.push(`${obs.client_count} clients`);
        if (m.switch_name && m.switch_port) details.push(`${m.switch_name} P${m.switch_port}`);
        if (obs.latency_ms != null) details.push(`${obs.latency_ms} ms`);
        return `<tr><td><code>${esc(d.identity.role_id)}</code></td><td>${esc(d.identity.display_name)}</td>
          <td><span class="badge ${esc(obs.status)}">${esc(obs.status)}</span></td><td>${esc(obs.assurance)}</td>
          <td>${fmtUptime(obs.uptime_seconds)}</td><td class="muted">${esc(details.join(' · ') || '—')}</td></tr>`;
      }).join('');

      document.getElementById('incidents').innerHTML = sum.recent_incidents.length
        ? sum.recent_incidents.map(i => `<div style="margin-bottom:.5rem"><span class="badge ${esc(i.severity)}">${esc(i.category)}</span> <strong>${esc(i.title)}</strong> — ${esc(i.plain_english_summary)}</div>`).join('')
        : 'No incidents recorded in this window.';
    }

    async function toggleBurst() {
      await fetch('/api/v1/diagnostics/burst', {method:'POST'});
      load();
    }

    async function runDiscovery() {
      document.getElementById('discoverySummary').textContent = 'Scanning...';
      await fetch('/api/v1/discovery/scan', {method:'POST'});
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
    service = OrchestratorService(coordinator, git_sha=git_sha)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if start_background_loops:
            await coordinator.start()
        else:
            await coordinator.plugins.startup_all()
            await coordinator.probe_all_capabilities()
        try:
            yield
        finally:
            if start_background_loops:
                await coordinator.stop()
            else:
                await coordinator.plugins.shutdown_all()
                recorder.close()

    app = FastAPI(
        title="network-orchestrator",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.coordinator = coordinator
    app.state.service = service
    app.state.settings = cfg

    if cfg.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cfg.cors_origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type"],
        )

    @app.middleware("http")
    async def tailnet_access_guard(request: Request, call_next: Any) -> Any:
        """Protect API and UI routes to loopback + Tailscale unless NETORCH_API_TRUST_LAN=true."""
        path = request.url.path
        if path != "/healthz" and not cfg.api_trust_lan:
            client_host = request.client.host if request.client else None
            if not is_allowed_tailnet_or_loopback(client_host):
                return JSONResponse(
                    status_code=403,
                    content={
                        "detail": (
                            "Access restricted to loopback and Tailscale (100.64.0.0/10) clients. "
                            "Set NETORCH_API_TRUST_LAN=true to allow trusted LAN access."
                        )
                    },
                )
        return await call_next(request)

    @app.get("/healthz", response_model=HealthResponse)
    async def healthz() -> HealthResponse:
        return service.health()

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
        elif client_host not in ("127.0.0.1", "::1", "localhost"):
            raise HTTPException(
                status_code=503,
                detail="NETORCH_MCP_BEARER_TOKEN must be configured for remote Tailscale MCP access.",
            )

        try:
            body = await request.json()
        except (ValueError, json.JSONDecodeError):
            return {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error: invalid JSON body"},
            }
        return await dispatch_mcp_jsonrpc(body, service)

    @app.get("/api/v1/summary", response_model=SinceLastVisitSummary)
    async def summary(
        hours: int = Query(default=168, ge=1, le=2160),
    ) -> SinceLastVisitSummary:
        return service.summary(hours=hours)

    @app.get("/api/v1/twin", response_model=TwinSnapshotResponse)
    async def twin() -> TwinSnapshotResponse:
        return service.twin_snapshot()

    @app.get("/api/v1/topology/layer3", response_model=Layer3TopologyResponse)
    async def layer3_topology() -> Layer3TopologyResponse:
        return service.layer3_topology()

    @app.get("/api/v1/devices/{role_id}", response_model=DeviceDetailResponse)
    async def device_detail(
        role_id: str,
        hours: int = Query(default=168, ge=1, le=2160),
    ) -> DeviceDetailResponse:
        detail = service.device_detail(role_id, incident_hours=hours)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Unknown device role_id: {role_id}")
        return detail

    @app.get("/api/v1/telemetry", response_model=TelemetrySeriesResponse)
    async def telemetry(
        role_id: str = Query(..., min_length=1),
        metric: str = Query(..., min_length=1),
        hours: int = Query(default=24, ge=1, le=2160),
        resolution: Literal["auto", "raw", "5m"] = Query(default="auto"),
    ) -> TelemetrySeriesResponse:
        return service.telemetry_series(role_id, metric, hours=hours, resolution=resolution)

    @app.get("/api/v1/bottlenecks", response_model=list[BottleneckFinding])
    async def bottlenecks() -> list[BottleneckFinding]:
        return service.bottlenecks()

    @app.get("/api/v1/clients", response_model=list[ObservedClient])
    async def clients() -> list[ObservedClient]:
        return service.clients()

    @app.get("/api/v1/plugins", response_model=list[PluginDescriptor])
    async def plugins() -> list[PluginDescriptor]:
        return service.plugins()

    @app.get("/api/v1/issues", response_model=list[PluginIssue])
    async def issues() -> list[PluginIssue]:
        return service.active_issues()

    @app.get("/api/v1/discovery", response_model=DiscoveryResponse)
    async def discovery() -> DiscoveryResponse:
        return service.discovery()

    @app.post("/api/v1/discovery/scan", response_model=DiscoveryResponse)
    async def discovery_scan() -> DiscoveryResponse:
        return await service.run_discovery(probe_banners=True)

    @app.get("/api/v1/incidents", response_model=list[IncidentEvent])
    async def incidents(
        hours: int = Query(default=168, ge=1, le=2160),
        limit: int = Query(default=100, ge=1, le=500),
        role_id: str | None = Query(default=None),
        category: str | None = Query(default=None),
    ) -> list[IncidentEvent]:
        return service.incidents(hours=hours, limit=limit, role_id=role_id, category=category)

    @app.get("/api/v1/incidents/{incident_id}/snapshot", response_model=FaultSnapshot)
    async def incident_snapshot(incident_id: str) -> FaultSnapshot:
        snap = service.incident_snapshot(incident_id)
        if snap is None:
            raise HTTPException(status_code=404, detail="Fault snapshot not found")
        return snap

    @app.get("/api/v1/diagnostics/export-fixture/{incident_id}", response_model=FixtureExportResponse)
    async def export_fixture(incident_id: str) -> FixtureExportResponse:
        fixture = service.export_fixture(incident_id)
        if fixture is None:
            raise HTTPException(status_code=404, detail="Fault snapshot not found for incident")
        return fixture

    @app.put("/api/v1/diagnostics/burst", response_model=BurstStatusResponse)
    async def set_burst(body: BurstModeRequest) -> BurstStatusResponse:
        return service.set_burst_mode(
            enabled=body.enabled, duration_seconds=body.duration_seconds
        )

    @app.post("/api/v1/diagnostics/burst", response_model=BurstStatusResponse)
    async def toggle_burst(
        duration_seconds: int | None = Query(default=None, ge=10, le=3600),
    ) -> BurstStatusResponse:
        return service.toggle_burst_mode(duration_seconds=duration_seconds)

    # Serve prebuilt React SPA when available, else fallback dashboard
    ui_dir = _resolve_ui_dist_dir(cfg.ui_dist_dir)
    index_file = (ui_dir / "index.html") if ui_dir else None
    if ui_dir and index_file and index_file.is_file():
        assets_dir = ui_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="ui-assets")

        @app.get("/", include_in_schema=False)
        async def spa_root() -> FileResponse:
            return FileResponse(index_file)

        @app.get("/{full_path:path}", include_in_schema=False)
        async def spa_fallback(full_path: str) -> FileResponse:
            if full_path.startswith(("api/", "mcp", "healthz", "docs", "redoc", "openapi.json")):
                raise HTTPException(status_code=404, detail="Not found")
            candidate = (ui_dir / full_path).resolve()
            try:
                candidate.relative_to(ui_dir.resolve())
            except ValueError as exc:
                raise HTTPException(status_code=404, detail="Not found") from exc
            if candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(index_file)
    else:

        @app.get("/", response_class=HTMLResponse, include_in_schema=False)
        async def dashboard() -> str:
            return _DASHBOARD_HTML

    return app
