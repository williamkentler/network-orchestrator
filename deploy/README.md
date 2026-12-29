# Deployment & Rapid-Iteration Guide

`network-orchestrator` is designed for **low-end always-on edge hosts** (such as a Raspberry Pi co-hosted with an Omada Software Controller) with **zero heavy runtime overhead** and **automatic rollback** on failed deploys.

---

## Option A — Native Python `venv` + `systemd` (Recommended for Pi Hosts Without Docker)
Uses **~80–110 MB RAM** (no Docker daemon overhead), enforces a `MemoryMax=256M` cgroup guardrail so co-hosted controllers are never starved, and updates in ~5 seconds.

1. Clone the repo to `/opt/netorch/app` and run [install-systemd.sh](install-systemd.sh):
   ```bash
   sudo mkdir -p /opt/netorch && sudo chown "$(id -u):$(id -g)" /opt/netorch
   git clone https://github.com/williamkentler/network-orchestrator.git /opt/netorch/app
   chmod +x /opt/netorch/app/deploy/*.sh
   /opt/netorch/app/deploy/install-systemd.sh
   ```
2. Create `/opt/netorch/site.env` (`chmod 600`) pointing `NETORCH_SITE_DIR` at your private site config directory and supplying `OMADA_*` / `NETORCH_*` variables.
3. Start & verify:
   ```bash
   sudo systemctl start netorch
   curl -s http://127.0.0.1:8080/healthz
   ```
4. Update any time with 30-second health-checked auto-rollback:
   ```bash
   SITE_REPO_DIR=/opt/site-repo /opt/netorch/app/deploy/update-systemd.sh
   ```

---

## Option B — Docker Compose + Multi-Arch GHCR (`linux/amd64`, `linux/arm64`)
Every push to `main` (or `v*` tag) runs [.github/workflows/ci-and-release.yml](../.github/workflows/ci-and-release.yml) to test, lint, and publish multi-arch Docker images to GHCR.

1. Run [bootstrap-pi.sh](bootstrap-pi.sh) to verify Docker + Compose and create `/opt/netorch`.
2. Copy `docker-compose.yml` and [update.sh](update.sh) into `/opt/netorch/`, create a `chmod 600` `.env`, and run:
   ```bash
   SITE_REPO_DIR=/opt/site-repo /opt/netorch/update.sh
   ```

---

## Fast Inner Dev Loop: Shadow Mode from Your Laptop
During active development, connect to your site over Tailscale and run `network-orchestrator` locally in strict read-only shadow mode:

```bash
netorch omada-probe --env-file /path/to/private-site/.env
netorch serve --site-dir /path/to/private-site --env-file /path/to/private-site/.env --read-only
```
