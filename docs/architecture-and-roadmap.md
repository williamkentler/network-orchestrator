# Architecture & Roadmap

This document defines the Day-1 architectural commitments and phased roadmap for **`network-orchestrator`**. It incorporates lessons from both Home Assistant's integration ecosystem and real-world network automation systems (NetBox/Nautobot, NAPALM, OpenWISP, Cisco NSO), sized to the hardware and development constraints in [requirements.md](requirements.md) (Python 3.11+ `FastAPI` + `asyncio` + embedded `SQLite` on Raspberry Pi 3–class hardware).

---

## High-Level System Architecture

```mermaid
flowchart TB
    subgraph Inputs["Unified Configuration (UI & External SITE_DIR YAML)"]
        Intent["Scoped Site Intents & Audits\n(Managed SSIDs, Delegated DHCP, Guardrails)"]
        Topo["Topology & Power Graph\n(managed_by + uplink_via + powered_by)"]
    end

    subgraph Core["network-orchestrator Core"]
        Twin["Observed Digital Twin\n(Live State + Runtime-Probed Capabilities)"]
        Bottleneck["Capability & Bottleneck Engine\n(Effective Capabilities + Limiting Hardware + Upgrade Impact)"]
        Planner["DAG Change Planner & Guardrails\n(Diff → Lockout Check → Service Window → Human Approval)"]
        Exec["Hybrid Execution Engine\n(Staged Auto-Apply for Tier 1 + Guided Manual Steps for Tier 2/3)"]
    end

    subgraph Drivers["Isolated Driver Boundary (Typed RPC + Quality Scale)"]
        D1["Core Tier-1A Hubs\n(Omada Open API, UniFi, Netgear Engage)"]
        D2["Core Tier-1B Direct\n(OpenWrt ubus/UCI, MikroTik, NUT UPS, PDUs)"]
        D3["Core Read-Only / Probes\n(SNMP, ICMP/HTTP, LLDP, FRITZ!Box TR-064)"]
        D4["External Community Plugins (Out-of-Core)\n(Consumer ISP Gateways / DD-WRT — Experimental + Circuit Breakers)"]
    end

    Inputs --> Core
    Twin <--> Bottleneck
    Bottleneck --> Planner
    Planner --> Exec
    Exec <--> Drivers
    Drivers --> Twin
```

---

## Day-1 Non-Regret Architectural Primitives

These six foundational decisions are designed carefully upfront because they are expensive to retrofit later:

### 1. Three-Tier Device Identity (Survives Hardware RMA)
Every managed or observed device has three distinct identifiers:
1. **`Logical Role ID`** (e.g., `ap-main-01`, `sw-core-01/port-24`) — targeted by all intents, zones, policies, and automations.
2. **`Device Registry UUID`** — internal stable reference for state history and telemetry.
3. **`Hardware Anchor`** (serial number / base MAC / controller device ID) — bound to the Logical Role ID.

Swapping a failed switch, AP, or router simply re-binds the new Hardware Anchor to the existing Logical Role ID without breaking site policies or automations.

### 2. Four-Plane Network State & Three Storage Planes
Networking cannot conflate desired config with live operational state. Core separates:
- **Four Conceptual Planes:** `Intended (Scoped)` ≠ `Candidate (Staged Plan)` ≠ `Running / Startup Config` ≠ `Operational State`.
- **Three Physical Storage Planes:**
  1. **Intent & Audit Store** (versioned declarative store + immutable change audit log)
  2. **Live Operational Cache** (ephemeral latest snapshot: ARP/MAC tables, active clients, LLDP neighbors, link state)
  3. **Time-Series Telemetry** (ring buffer / TSDB for throughput, latency, PoE wattage, UPS runtime/voltage)

### 3. Unified Config Store (No YAML-vs-UI Schism)
UI Config Flows and external `SITE_DIR` YAML/Git files both read and write the **same canonical schema** and pass through the same validator and dry-run planner. Credentials are never stored in site config—only referenced via environment variable placeholders (e.g., `${OMADA_CLIENT_SECRET}`) and automatically scrubbed from diagnostic bundles.

### 4. Runtime Capability Probing & Bottleneck Attribution
Rather than maintaining a massive, brittle static database of router models, each driver dynamically probes live capabilities at discovery and reconnect time:
- Evaluates `f(api_endpoints, firmware_version, installed_packages, operating_mode)` and returns typed `CapabilityFlags` + numeric limits (e.g., `supports_ssid_write`, `supports_vlan_tagging`, `supports_atomic_rollback`, `max_ssids`, `has_80211r_wpad`).
- Small static quirk files are used *only* as targeted overrides (e.g., known firmware regressions).
- Combining live probed capabilities with the directed **Topology & Power Graph** (`managed_by`, `uplink_via`, `powered_by`) enables the **Capability & Bottleneck Engine** to:
  - Pinpoint which exact device, firmware, or inline unmanaged switch blocks or degrades a desired site-wide feature.
  - Model **"What-If" upgrade impact** (showing which blocked capabilities unlock if a limiting gateway or switch is bridged, offloaded, or replaced).

### 5. Scoped Ownership, DAG Planning & Management-Path Lockout Protection
- **Scoped Resource Leases:** Intents bind only to explicitly managed resources (e.g., orchestrator-tagged SSIDs or delegated DHCP reservations), leaving RF tuning, core uplinks, and vendor-app workflows untouched.
- **DAG Execution Planner:** Computes dependency-safe execution order (e.g., gateway/switch VLAN verification before AP SSID broadcast; rolling one-AP-at-a-time Wi-Fi updates) and classifies actions as **automated (Tier 1)** or **guided manual checklist (Tier 2/3)**.
- **Management-Path Guard:** Tracks the live control path (`Orchestrator → Switch Port → Gateway → Target`). Plans touching that path trigger a high-severity lockout warning, require native rollback timers (`uci apply` + `confirm`, `commit-confirmed`) where available, and are blocked during protected live-event windows.

### 6. Hybrid Driver Isolation Boundary & Driver Quality Scale
All drivers implement the same strictly decoupled typed interface and run in one of two deployment modes without changing driver code:
- **In-process async mode** for Core Tier-1 drivers on constrained hosts (keeping steady-state RAM < 100–130 MB on a 1 GB Raspberry Pi 3).
- **Out-of-process RPC sidecar mode** for untrusted/experimental external community plugins (preventing driver crashes or blocking I/O from destabilising the core) or larger multi-container deployments.

Every driver is graded on a machine-checked **Driver Quality Scale**:

| Quality Tier | Requirements |
| :--- | :--- |
| **Bronze (Observe & Probe)** | Config flow + `test-before-configure`, stable hardware anchor, normalized read-only inventory, live capability probing, redacted diagnostics, fixture unit tests. |
| **Silver (Safe Operational Actions)** | Idempotent `plan/diff` + `apply` for scoped actions, strict error taxonomy (`AuthError`, `ValidationError`, `LockoutRisk`, `TransportError`), clean unload/reauth, drift detection, `unavailable` propagation. |
| **Gold (Resilient Production)** | Auto-discovery (LLDP/SNMP/mDNS/controller), pre-flight validation, backup-before-write, documented capability & limitation matrix, rate limiting & concurrency caps. |
| **Platinum (Zero-Downtime Grade)** | Native atomic rollback (`commit-confirmed` / `uci confirm`), push/streaming telemetry, non-blocking async transport, strict typed schema conformance tests. |

---

## Driver Tiers & Hardware Reality Guidelines

| Tier | Scope | Examples & Engineering Guardrails |
| :--- | :--- | :--- |
| **Core Tier-1A (Controller Hubs)** | Official controller APIs acting as efficient "black-box middlemen" | **TP-Link Omada Open API** (Software/OC300/CBC — runtime-probes controller version and flags stripped hardware like OC200 v5.15+; handles `api-version: v2` headers, OAuth token refresh, CBC rate limits, and read-modify-write PoE fallback); future **UniFi**, **Netgear Engage**. |
| **Core Tier-1B (Direct Managed)** | Standard RPC/API direct device management | **OpenWrt (`ubus`/`rpcd` over HTTPS)** with pinned-session `uci apply` + `rollback` + `confirm`, soft (`wifi reconf`) vs. hard (`wifi reload`) classification, `wpad` check for 802.11r, and rolling AP waves; **NUT UPS**, **Managed PDUs**, future **MikroTik REST**. |
| **Core Tier-1C (Standard Read/Probes)** | Vendor-agnostic read-only observability | **ICMP/HTTP Probes**, **SNMP**, **LLDP/ARP**, **External Heartbeat**, **Tailscale Status**, **FRITZ!Box TR-064** (WAN status, hosts, Wi-Fi toggle, port forwards — no DHCP write claims). |
| **Out-of-Core Community Plugins (Tier-2 Experimental)** | Best-effort / scraper drivers outside Core | **Consumer ISP Gateways** (e.g., carrier-locked Technicolor/Sagemcom OEM modems) and **DD-WRT (`nvram`)**. Explicitly badged `Experimental / No-Rollback`, with mandatory firmware-fingerprint circuit breakers that degrade immediately to `READ_ONLY` on auth/schema changes. |
| **Tier-3 (Passive / Manual Twins)** | Non-managed hardware modeled in topology | Unmanaged switches and locked-down appliances—tracked via ping/ARP/port map so bottleneck analysis and guided manual checklists remain accurate. |

---

## Phased Roadmap

### `v0.1` — Observed Digital Twin, Capability Probing, Flight Recorder & Diagnostic MCP
**Goal:** Deliver immediate read-only visibility, hardware bottleneck analysis, and live-dev diagnostics on a single lightweight container (Raspberry Pi 3 / Linux).
- Python (`FastAPI` + `asyncio` + `SQLite` WAL) core with unified `SITE_DIR` schema, 3-tier identity, and 3 separated storage planes
- Directed Topology & Power Graph (`managed_by`, `uplink_via`, `powered_by`)
- Core driver interface + `DataUpdateCoordinator` batching + 3-tier **Black-Box Flight Recorder** (fault snapshots, RAM-buffered batched telemetry, redacted fixture export)
- Initial Core drivers: **TP-Link Omada Open API (read + probe)**, **Generic Ping/HTTP/SNMP**, **NUT UPS**, **External Heartbeat**
- **Capability & Bottleneck Explorer:** Runtime capability probing, root-cause segmentation view, honest assurance badges (`Verified` / `Inferred` / `Best-Effort`), "Since Last Visit" summary, and limiting-hardware advisories
- **Read-Only Diagnostic MCP server** (bound strictly to Tailscale + bearer token) & `--read-only` Shadow / Dev-Laptop mode
- Health-checked container update/rollback workflow + anonymized `examples/campus-site/` reference configuration

### `v0.2` — Operator Dashboard, Repairs & Safe Operational Actions
**Goal:** Empower intermediate operators/volunteers with safe day-2 workflows and blast-radius protection.
- Role-based access control (Admin / Operator / Viewer) and immutable audit log
- Task-oriented Operator UI: **Pre-Event Readiness Check**, Client/Device Lookup, actionable **`Repairs`** cards (drift, expired auth, UPS warnings, hardware bottlenecks)
- Guardrailed operational actions: **PoE Port Bounce** (with Omada profile-override read-modify-write fallback), **Smart PDU Cycle** (cooldown + max-retry cap), **Client Block/Reconnect**, **Temporary Event SSID Toggle**
- Protected **Service/Event Windows** blocking high-blast-radius actions without admin override

### `v0.3` — Cross-Provider Portable Intents & Hybrid Apply
**Goal:** Orchestrate high-value intents seamlessly across heterogeneous controllers and direct devices without config fighting.
- **OpenWrt (`ubus`/`rpcd`)** Tier-1B driver with atomic `uci apply`/`confirm`, `wpad` capability probing, and staggered rolling AP updates
- **Cross-Provider `wlan` (SSID) Orchestration:** Create/update a scoped managed SSID across **Omada + OpenWrt** from one intent, surfacing cross-vendor nuances (e.g., 802.11r domain boundaries) transparently
- **Delegated `dhcp` Role & Reservations** across supported Tier-1 gateways (including Omada orphan-lease reconciliation)
- **Hybrid Execution Plans:** Automated staged apply for Tier-1 devices paired with deterministic manual checklists + probe verification for Tier-2/3 devices
- Event-driven YAML automations (UPS mains-loss alerts, WAN failover verification, bounded non-core power recovery)

### `v0.4` — Open-Source Plugin Ecosystem & Extended Adapters
**Goal:** Polish for broader community adoption and extensibility.
- Versioned **External Out-of-Process Driver SDK** + Quality Scale CI validator (enabling safe out-of-core community plugins for consumer/legacy hardware)
- Additional Core adapters (**Netgear AV / Engage** read-only, **Ubiquiti UniFi**, **MikroTik REST**, **FRITZ!Box TR-064**)
- Guardrailed write-capable MCP actions (opt-in, outside protected windows, with explicit human confirmation)
- Interactive demo/mock mode and polished self-hosting documentation
