"""FastAPI HTTP API + lightweight zero-Node dashboard with interactive SVG Network Map."""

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
      const powerLinks = twin.power_links || [];
      const obsMap = twin.observations || {};

      const devById = Object.fromEntries(devices.map(d => [d.identity.role_id, d]));
      const childrenByUp = {};
      const upByChild = {};
      links.forEach(l => {
        (childrenByUp[l.upstream] ||= []).push(l.downstream);
        (upByChild[l.downstream] ||= []).push(l.upstream);
      });

      const upsProtected = new Set();
      const pwrMap = Object.fromEntries(powerLinks.map(p => [p.device, p]));
      devices.forEach(d => {
        let cur = d.identity.role_id;
        const seen = new Set();
        while (cur && !seen.has(cur)) {
          seen.add(cur);
          const p = pwrMap[cur];
          if (!p) break;
          if (p.poe_from) { cur = p.poe_from; continue; }
          if (p.powered_by && p.powered_by !== 'mains' && devById[p.powered_by]?.role === 'ups') {
            upsProtected.add(d.identity.role_id);
            break;
          }
          cur = p.powered_by;
        }
      });

      // Partition main connected IT/WAN graph vs isolated domains (e.g. Milan AVB, Conventional AV)
      const linkedIds = new Set();
      links.forEach(l => { linkedIds.add(l.upstream); linkedIds.add(l.downstream); });
      const isolated = devices.filter(d => !linkedIds.has(d.identity.role_id));
      const connected = devices.filter(d => linkedIds.has(d.identity.role_id));

      // Compute BFS topological depth from roots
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

      // Compute downstream set for selected node
      const highlighted = new Set();
      if (SELECTED_NODE) {
        highlighted.add(SELECTED_NODE);
        const dq = [...(childrenByUp[SELECTED_NODE] || [])];
        while (dq.length) {
          const cur = dq.shift();
          if (highlighted.has(cur)) continue;
          highlighted.add(cur);
          (childrenByUp[cur] || []).forEach(c => dq.push(c));
        }
      }

      let html = '';
      if (isolated.length) {
        html += `<rect x="${mainWidth + 10}" y="18" width="${isoWidth}" height="${isolated.length * 82 + 48}" rx="10" fill="none" stroke="#475569" stroke-dasharray="6 4" />`;
        html += `<text x="${mainWidth + 22}" y="38" fill="#94a3b8" font-size="11" font-weight="600">ISOLATED / SEPARATE FABRICS</text>`;
      }

      // Draw edges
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
        const speed = dObs?.metrics?.link_speed_mbps;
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

      // Draw nodes
      devices.forEach(d => {
        const id = d.identity.role_id;
        const p = pos[id];
        if (!p) return;
        const obs = obsMap[id] || { status:'unknown', metrics:{} };
        const col = statusColor(obs.status);
        const isSel = SELECTED_NODE === id;
        const dimmed = SELECTED_NODE && !highlighted.has(id) ? 'dimmed' : '';
        const isCrit = ['gateway','core_switch','controller','wan_modem'].includes(d.role) || (d.critical_tags?.length > 0);
        const noUps = isCrit && d.location !== 'external' && !upsProtected.has(id);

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
        const downCount = highlighted.size - 1;
        document.getElementById('inspector').innerHTML = `
          <strong>${esc(d.identity.display_name)}</strong> (<code>${esc(SELECTED_NODE)}</code>)
          &nbsp;<span class="badge ${esc(obs.status || 'unknown')}">${esc(obs.status || 'unknown')}</span>
          &nbsp;<span class="muted">Role: ${esc(d.role)} · Domain: ${esc(d.domain)} · Location: ${esc(d.location)} · IP: ${esc(d.management_ip || '—')} · MAC: ${esc(d.identity.hardware?.mac_address || '—')}</span>
          <div style="margin-top:.3rem"><strong>Blast Radius:</strong> ${downCount} downstream device(s) depend on this node${downCount ? ': ' + [...highlighted].filter(x => x !== SELECTED_NODE).join(', ') : '.'}</div>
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
        if (m.link_speed_mbps != null) details.push(`${m.link_speed_mbps} Mbps` + (m.uplink_device_port ? ` (via P${m.uplink_device_port})` : ''));
        if (m.cpu_util != null) details.push(`CPU ${m.cpu_util}% / Mem ${m.mem_util}%`);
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
        return [c.model_dump(mode="json") for c in coordinator.active_clients()]

    @app.get("/api/v1/plugins")
    async def plugins() -> list[dict[str, Any]]:
        return coordinator.plugins.list_manifests()

    @app.get("/api/v1/discovery")
    async def discovery() -> dict[str, Any]:
        items = coordinator.discovery_engine.last_results
        return {
            "total": len(items),
            "unmodeled_count": sum(1 for d in items if not d.is_modeled),
            "devices": [d.model_dump(mode="json") for d in items],
        }

    @app.post("/api/v1/discovery/scan")
    async def discovery_scan() -> dict[str, Any]:
        items = await coordinator.run_discovery(probe_banners=True)
        return {
            "total": len(items),
            "unmodeled_count": sum(1 for d in items if not d.is_modeled),
            "devices": [d.model_dump(mode="json") for d in items],
        }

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
