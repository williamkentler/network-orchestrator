# Deployment & Rapid-Iteration Guide

`network-orchestrator` is designed for **low-end always-on edge hosts** (such as a Raspberry Pi 3 with 1 GB RAM) with **zero on-device compilation** and **automatic rollback** on failed deploys.

---

## 1. Fastest Inner Dev Loop: Shadow Mode from Your Laptop
During active development, avoid waiting on Docker builds for every edit. Connect your workstation to the site over Tailscale and run `network-orchestrator` locally in strict read-only shadow mode:

```bash
# Test Omada Open API credentials & auto-discover siteId
netorch omada-probe --env-file /path/to/private-site/.env

# Run the live dashboard & poller locally against the site (strictly read-only)
netorch serve \
  --site-dir /path/to/private-site \
  --env-file /path/to/private-site/.env \
  --read-only
```

---

## 2. Automated Multi-Arch Builds (GitHub Actions → GHCR)
Every push to `main` (or `v*` tag) runs [.github/workflows/ci-and-release.yml](../.github/workflows/ci-and-release.yml):
1. Runs `ruff`, `pytest`, and schema validation on `examples/campus-site`.
2. Builds and pushes multi-arch Docker images (`linux/amd64`, `linux/arm64`, `linux/arm/v7`) to `ghcr.io/<owner>/network-orchestrator:latest`.

---

## 3. Edge Host Setup & Health-Checked Auto-Rollback
Keep **Tailscale and SSH managed at the host OS level** (never inside the `network-orchestrator` container) so remote recovery always stays reachable.

1. Run [bootstrap-pi.sh](bootstrap-pi.sh) on the Pi to verify Docker + Compose and create `/opt/netorch`.
2. Copy `docker-compose.yml` and [update.sh](update.sh) into `/opt/netorch/`.
3. Create a local, `chmod 600` `.env` file pointing `SITE_DIR` at your cloned private site configuration directory and supplying Omada/heartbeat/MCP env vars.
4. Deploy or update at any time with automatic 30-second `/healthz` verification and rollback:

```bash
SITE_REPO_DIR=/opt/site-repo /opt/netorch/update.sh
```

If `/healthz` fails to respond within 30 seconds, `update.sh` prints the last 50 container log lines and automatically restores the `netorch:last-known-good` image.
