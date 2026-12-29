# network-orchestrator

**Home Assistant for Networks** — a lightweight, vendor-agnostic digital twin, capability & bottleneck analyzer, and safe cross-provider orchestration layer for hybrid networks.

`network-orchestrator` lets existing vendor controllers (like TP-Link Omada, UniFi, or Netgear Engage) handle heavy low-level device management as efficient "black-box middlemen" while unifying them with standalone managed devices (like OpenWrt), unmanaged switches, isolated AV/media fabrics, multi-WAN links, and UPS/PDU power gear. It surfaces **which pieces of hardware restrict the capabilities of your network as a whole** and pairs a Raspberry Pi 3–friendly 3-tier **Black-Box Flight Recorder** with a Tailscale-bound Read-Only Diagnostic MCP server.

## Quickstart (`v0.1` MVP)

### One-Command Raspberry Pi / Linux Install (Native Python + `systemd` + Setup Wizard)
```bash
curl -fsSL https://raw.githubusercontent.com/williamkentler/network-orchestrator/main/deploy/install.sh | bash
```

### Local Development / Shadow Mode
```bash
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1

pip install -e ".[dev,mcp]"

# Validate a SITE_DIR configuration
netorch check-site --site-dir ./examples/campus-site

# Run the Capability & Bottleneck Analyzer
netorch bottlenecks --site-dir ./examples/campus-site

# Launch the read-only API + lightweight web dashboard (http://127.0.0.1:8080)
netorch serve --site-dir ./examples/campus-site --read-only
```

Point `--site-dir` at your own external private site directory (never committed to this repository) and supply credentials via environment variables (see [examples/campus-site/.env.example](examples/campus-site/.env.example)).

## Documentation

- [Aims & Design Principles](docs/aims-and-principles.md) — Vision, hybrid-network problem statement, core principles, functional aims, and explicit non-goals
- [Architecture & Roadmap](docs/architecture-and-roadmap.md) — Observed Digital Twin, 3-tier identity, runtime capability probing & bottleneck surfacing, driver quality tiers, and phased milestones (`v0.1`–`v0.4`)
- [Development & Runtime Requirements](docs/requirements.md) — Raspberry Pi 3 hardware envelope, Python stack, 3-tier black-box diagnostics, rapid update/rollback workflow, and Tailscale MCP design
- [Deployment & Rapid-Iteration Guide](deploy/README.md) — Shadow-mode laptop dev loop, multi-arch GHCR builds, and health-checked auto-rollback on Raspberry Pi
