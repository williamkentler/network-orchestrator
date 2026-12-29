# Deployment & Rapid-Iteration Guide

`network-orchestrator` is designed for **low-end always-on edge hosts** (such as a Raspberry Pi co-hosted with an Omada Software Controller) with **zero heavy runtime overhead** and **automatic rollback** on failed deploys.

---

## Option A — One-Command Native Python `venv` + `systemd` Install (Recommended for Raspberry Pi)
Uses **~80–110 MB RAM** (no Docker daemon overhead), enforces a `MemoryMax=256M` cgroup guardrail so co-hosted controllers are never starved, includes an interactive `.env` setup wizard (with live Omada probe verification), and updates in ~5 seconds.

```bash
curl -fsSL https://raw.githubusercontent.com/williamkentler/network-orchestrator/main/deploy/install.sh | bash
```

Update any time afterwards with automatic 30-second `/healthz` rollback:
```bash
/opt/netorch/app/deploy/update-systemd.sh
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
