# Development & Runtime Requirements

This document captures the practical engineering, hardware, diagnostic, and workflow requirements for building and running **`network-orchestrator`**—particularly during iterative development against live hybrid networks.

---

## 1. Target Hardware & Runtime Envelope

`network-orchestrator` must run comfortably on modest, always-on edge hardware without requiring a dedicated server rack.

- **Baseline Host:** Raspberry Pi 3–class hardware (**1 GB RAM**, quad-core ARM Cortex-A53, 32-bit `arm/v7` or 64-bit `arm64`, microSD storage).
- **Memory Budget:** Target **< 100–130 MB RSS** for the core process in steady state, leaving ample headroom for the Linux OS, Tailscale, and any companion tools on a 1 GB host.
- **CPU Budget:** **< 2–5% average CPU** during normal background monitoring; bursts allowed during active user sessions or change rollouts.
- **SD Card Wear Protection:**
  - Buffer high-frequency telemetry in RAM and flush to SQLite in batched intervals (**60–300 s**) rather than writing every poll tick.
  - Use SQLite WAL mode (`synchronous=NORMAL` for telemetry; `synchronous=FULL` for intent/audit writes).
  - Cap and rotate log files aggressively; place volatile scratch/cache files in memory (`tmpfs`) where appropriate.
- **Disposable-Host Disaster Recovery:** Assume microSD cards will eventually fail. All irreplaceable intent lives in the external Git-backed `SITE_DIR` and secrets live in an external password manager / `.env`, enabling full host recovery in under 5 minutes (re-flash → `git pull` → `docker compose up`).

---

## 2. Technology Stack

- **Backend / Core Engine:** **Python 3.11+**, `FastAPI`, `asyncio`, typed schemas (`Pydantic v2`), and embedded **SQLite** (separate database files or logical planes for Intent/Audit, Live Operational Cache, and Time-Series Telemetry—no external Redis, Postgres, or message broker required).
- **Driver Execution Model (Pi-3 Friendly):** All drivers implement the same strictly decoupled typed interface, running:
  - **In-process async** for Core Tier-1 drivers (single lightweight Python process, avoiding multi-container RAM overhead on 1 GB hosts), and
  - **Out-of-process RPC sidecar** optionally for external/untrusted community plugins or larger hosts.
- **Frontend:** Lightweight static SPA (e.g., Svelte or Preact) compiled at build time and served directly by FastAPI (zero Node.js runtime required on the Pi).
- **AI / Tooling Interface:** Official **Python MCP SDK** exposed strictly over a private overlay network (e.g., Tailscale).
- **Packaging:** Single lightweight multi-arch Docker image (`linux/arm64`, `linux/arm/v7`, `linux/amd64`).

---

## 3. Usage Model & Operator Experience

The system is designed for **part-time or non-specialist administrators** (engineers and technical volunteers who are not full-time network engineers), not 24/7 NOC staff.

- **Cadence:** Primarily light periodic check-ins (**1–2× per week**) punctuated by **intensive bursts** during hardware changes, troubleshooting, or site expansion.
- **"Since Last Visit" & Weekly Digest:** Landing view summarises what happened since the operator's last session (e.g., *"Quiet week: 0 outages, 2 brief mains voltage dips absorbed by UPS, 1 AP rebooted Tuesday 03:12"*) so operators don't have to hunt through raw charts.
- **Proactive Plain-English Anomaly Triage ("Spot Problems Before the Admin Does"):**
  - Detect subtle precursors—not just hard offline pings: sudden switch/AP **uptime resets** (overnight power glitches), creeping WAN latency/jitter, unexpected cellular failover transitions, flapping links, and DHCP pool exhaustion.
  - Present every issue in **plain English** with likely root cause and concrete suggested next checks.
- **Burst-Mode Interactive Diagnostics:** During active troubleshooting or change sessions, operators can toggle a temporary **High-Frequency Mode** (e.g., 2-second probes + live log streaming for 15 minutes) that automatically reverts to low-overhead background polling so the host is never left overloaded.
- **Honest Assurance & Graceful Degradation:**
  - Architect the core backbone for high-assurance Tier-1 hardware while remaining genuinely useful on lower-capability/legacy gear.
  - Tag every capability and finding with an explicit confidence badge: **`Verified (API)`**, **`Inferred (Ping/ARP/Uptime)`**, or **`Best-Effort (Legacy/Manual)`**.
  - Early-stage reliability is acceptable precisely because the **Wall-Switch Rule** guarantees the underlying network keeps operating normally even if `network-orchestrator` restarts or fails.

---

## 4. Diagnostic Metrics & Black-Box Flight Recorder

Because early development happens against real networks where glitches occur intermittently days before inspection, the system captures a bounded **"black-box flight recorder"** (~250–400 MB total disk cap):

| Tier | What Is Captured | Sampling / Trigger | Retention & Budget | Dev / Ops Purpose |
| :--- | :--- | :--- | :--- | :--- |
| **Tier A: Fault & Event Black Box** | Every state transition (`UP→DOWN`, uptime reset, WAN failover, UPS on-battery), every driver/API error, **plus zstd-compressed sanitized raw API payloads on error/schema mismatch** | Event-driven + automatic 5-minute high-res burst window around any fault | **60–90 days** (~100 MB) | Inspect the exact sequence and raw vendor payload days after an intermittent glitch occurs. |
| **Tier B: Operational Telemetry** | WAN latency/jitter/loss, throughput, UPS voltage/load/battery%, PoE port wattage, client counts per AP, host CPU/RAM/disk | **15–30 s** polls RAM-buffered; batched disk flush every **60–300 s** | **14 days** raw (~100 MB) → auto-downsampled to **5-min min/avg/max for 1 year** (~50 MB) | Spot slow degradation (creeping latency, voltage sags, memory leaks) with minimal SD wear. |
| **Tier C: Structured Logs & Replay Fixtures** | Structured JSON logs with live per-driver `DEBUG` toggle (no restart) + **"Export Redacted Fixture"** CLI/UI/MCP action | Ring-rotated logs (5 × 10 MB cap) | **50 MB max**; fixtures exported on demand | Convert any live-site vendor API quirk into a secret-scrubbed unit test fixture in seconds. |

- **Secret Scrubbing Guarantee:** All captured raw error snapshots, exported fixtures, and diagnostic bundles must pass through a centralized redaction filter (stripping passwords, Wi-Fi PSKs, bearer tokens, OAuth secrets, cookies, SNMP communities, and SSH keys) **before** writing to disk or returning over API/MCP.

---

## 5. Development Velocity & Rapid Deployment

Early development requires shipping fixes rapidly—often remotely—without risking remote access to the host.

- **Off-Device Builds:** Never compile or build Docker images on a Pi 3. Build multi-arch images in **GitHub Actions** (published to GHCR) or cross-build on a dev workstation; the Pi only pulls prebuilt images.
- **Health-Checked Auto-Rollback:** Update scripts pull the new image tag, start the container, and validate `/healthz` within 30 seconds—automatically rolling back to the `last-known-good` image tag if startup or health checks fail.
- **Independent Rescue Plane:** Keep **Tailscale and SSH managed at the host OS level**, completely independent of `network-orchestrator`'s container, so a bad release can never sever remote administration.
- **Shadow / Dev-Laptop Mode (`--read-only`):** Support running a local dev checkout on a developer's laptop over Tailscale pointed directly at a live site's controllers/SNMP/UPS in strict **read-only mode**. This enables sub-minute edit/test cycles against real hardware without disturbing the production Pi instance.

---

## 6. Direct AI-Assisted Dev & Operations (Tailscale + MCP)

Exposing a built-in **MCP (Model Context Protocol)** server over Tailscale lets an AI coding assistant inspect real incidents, diagnose live hardware quirks, and pull redacted test fixtures directly during development and weekly check-ins.

- **Network & Auth Boundary:**
  - Bind the MCP endpoint **strictly to the Tailscale interface** (e.g., `100.x.y.z`) plus a bearer token—never exposed to `0.0.0.0`, general LAN, or the public internet.
  - Apply mandatory secret scrubbing to all MCP tool outputs.
- **Progressive Permission Ladder:**
  1. **`v0.1` — Read-Only & Diagnostic MCP (Default):** `get_since_last_visit`, `get_topology_and_bottlenecks`, `get_recent_incidents`, `get_raw_error_snapshot`, `run_preflight_check`, `export_redacted_fixture`.
  2. **`v0.2` — Dry-Run Plan & Audit MCP:** Propose change plans, compute capability/lockout checks, and return human-readable diffs without executing writes.
  3. **`v0.3+` — Guardrailed Actions (Opt-In):** Trigger bounded safe actions only outside protected service windows and with explicit human confirmation.
