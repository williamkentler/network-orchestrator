# Aims & Design Principles

## Vision: Home Assistant for Networks

Small-to-medium sites—such as multi-building campuses, community venues, schools, studios, and small businesses—rarely run a single homogeneous enterprise network stack. In practice, they operate **hybrid environments** made up of:

- Managed IT/Wi-Fi controllers (e.g., TP-Link Omada, Ubiquiti UniFi)
- Standalone managed routers and APs (e.g., OpenWrt, MikroTik)
- Legacy, unmanaged, or consumer hardware (unmanaged switches, ISP-supplied gateways, DD-WRT devices)
- Dedicated, physically isolated media/AV fabrics (e.g., AVB/Milan audio, NDI, Dante, AVoIP)
- Power infrastructure (UPS units, managed PDUs, smart outlets)
- Multi-WAN links (primary broadband plus 4G/5G cellular failover)

Existing tools force an uncomfortable trade-off:
- **Vendor controllers** handle heavy RF/switching management well for their own hardware, but are blind to other vendors, unmanaged switches, UPS units, and isolated AV fabrics.
- **Enterprise NMS / WISP stacks** require heavyweight infrastructure and specialist knowledge, creating a fragile *"community of one"* where only a single expert can operate the network.
- **Ad-hoc scripts** break easily and are unsafe for non-expert operators.

**`network-orchestrator`** aims to become the **single, unified control and visibility plane for hybrid networks**—inspired directly by Home Assistant. Just as Home Assistant lets hubs like Hue Bridge or Zigbee2MQTT act as efficient "black-box middlemen" while *also* talking directly to standalone devices and orchestrating across vendors, `network-orchestrator` lets vendor controllers (like TP-Link Omada) handle low-level RF/device mechanics while enabling **cross-provider workflows** (such as deploying one SSID across both Omada APs and an OpenWrt router) and **clearly surfacing which pieces of hardware restrict the capability of the system as a whole**.

---

## Core Design Principles

### 1. Observed Digital Twin & Control-Plane Independence ("The Wall-Switch Rule")
The core model starts from **live observed ground truth** (topology, power graph, interfaces, clients, runtime capabilities). Vendor controllers, gateways, and switches remain the live data/forwarding plane. **If `network-orchestrator` crashes, reboots, or is removed, the underlying network continues operating normally on its last configured state.**

### 2. Scoped Resource Leases & Human-Approved Apply (No Config Fighting)
Real hybrid networks have multiple writers—vendor mobile apps, controller auto-optimization, emergency fixes during live events, and ISP firmware pushes. `network-orchestrator` **never runs an unattended background reconciliation loop** that silently overwrites manual changes. Instead, it:
- Claims ownership only over **explicitly scoped resources** (e.g., tagged/managed SSIDs, delegated DHCP reservations, or operational ports).
- Detects out-of-band drift continuously and surfaces explicit human choices: **Adopt device change**, **Re-apply intent**, or **Ignore**.
- Executes writes only through **human-approved, dry-run diffed plans** (with tightly bounded, guardrailed self-healing reserved for operational power recovery).

### 3. Runtime Capability Probing & Bottleneck Surfacing
Hardware capability is never just a static model number—it depends on **firmware version, controller variant, installed packages, operating mode, and upstream topology** (e.g., a hardware controller whose firmware strips API access, an OpenWrt node missing full `wpad`, or an unmanaged switch sitting inline on a trunk).
- Drivers **probe live capabilities dynamically** at runtime (supplemented only by small quirk override files).
- Combining probed capabilities with the topology graph surfaces **which exact device is limiting a site-wide goal** and what unlocks if that device is reconfigured (e.g., bridged) or replaced.

### 4. Avoid "Community of One" Lock-In & Respect Blast Radius
A lead administrator designs the network, while intermediate operators or volunteers must be able to safely execute routine tasks (pre-event checks, client lookup, bouncing a stuck PoE port, toggling a temporary guest SSID) without touching raw vendor CLIs.
- **Physical domain separation:** Keep real-time AV/media fabrics (AVB/Milan, NDI, AVoIP) physically separate from general IT/Wi-Fi while still providing unified visibility.
- **Service-window guardrails & lockout protection:** Protect critical live-event windows and the orchestrator's own in-band management path from accidental destructive changes.

### 5. Strict Core vs. Community Plugin Quality Boundary
Following Home Assistant's **Integration Quality Scale** (`Bronze → Platinum`), every driver declares its reliability tier, transport type, and rollback support:
- **Core / Official Drivers** use documented APIs and standard protocols only (e.g., Omada Open API, OpenWrt `ubus`/UCI, SNMP, NUT UPS, FRITZ!Box TR-064).
- **Fragile consumer/scraper drivers** (e.g., carrier-locked ISP gateways, DD-WRT `nvram`) live strictly **out-of-core** as external community plugins over a versioned RPC SDK—explicitly badged `Experimental / No-Rollback` with mandatory firmware-fingerprint circuit breakers that degrade cleanly to read-only on any schema or auth change.

### 6. Unified Config Store & Strict Separation of Engine vs. Site Data
- **No YAML-vs-UI schism:** UI workflows and Git/YAML edits operate on the same canonical declarative store and pass through the same validation and planning engine.
- **Private site isolation:** `network-orchestrator` itself contains zero site-specific data. Real site topology, inventories, and policies live in an external private directory (`SITE_DIR`), with credentials injected strictly via environment variables or secret stores.

---

## Core Functional Aims

1. **Cross-Domain Visibility & Root-Cause Segmentation Mapping**
   Monitor managed controllers, standalone routers, unmanaged switches, inter-building links, AV endpoints, WAN links, and UPS/PDU power gear in one topology graph—surfacing the single root cause of power glitches or link drops instead of cascading downstream alert storms.

2. **Hardware Capability & Bottleneck Surfacing**
   Evaluate desired site goals against live-probed device capabilities and topology paths to report what works today, what is degraded, **which specific hardware restricts the network as a whole**, and what capabilities unlock from targeted upgrades or reconfigurations.

3. **Targeted Cross-Provider Intents & Hybrid Manual Plans**
   Orchestrate portable, high-value intents across mixed vendors—such as pushing a single SSID across **both** TP-Link Omada APs and an OpenWrt router, or managing delegated DHCP reservations on Tier-1 gateways. Where a site-wide change touches a non-automatable Tier-2/3 device (such as a consumer ISP modem or unmanaged switch), generate **deterministic guided manual steps** alongside automated Tier-1 steps and verify compliance via probes.

4. **Safe Operational & Automated Device Recovery**
   Support guardrailed power-cycling of hung hardware across both PoE ports (controller PoE bounce + Auto Recovery visibility) and non-PoE hardware (managed PDUs / smart outlets), protected by cooldowns, retry caps, and service-window lockouts.

5. **Role-Based Operator Dashboards & Pre-Flight Checks**
   Deliver clean, low-friction dashboards for intermediate operators (e.g., *Pre-Event Readiness Check*, *Client Lookup*, *Safe PoE Port Bounce*, *Temporary Event Wi-Fi*) with full audit logs and actionable `Repairs` cards.

6. **Critical Traffic, Power & Failover Readiness**
   Audit and monitor WAN upload headroom, latency/jitter, QoS readiness, cellular (4G/5G) failover transitions, and mains/UPS battery telemetry—paired with external dead-man's-switch heartbeats so alerts still fire during total site power or ISP outages.

7. **Clean Remote Management & Read-Only AI Interoperability**
   Integrate cleanly alongside secure overlay networks (e.g., Tailscale subnet routers) and expose structured APIs plus optional **read-only MCP tooling** strictly above the control plane for audits and guided diagnostics.

---

## Explicit Non-Goals

- **No blind unattended full-config reconciliation:** Never silently overwrite emergency human edits or fight vendor controllers' internal optimizations.
- **No universal QoS or deep firewall schema compiler:** QoS engines (SQM/CAKE vs. HTB/FastTrack vs. coarse gateway profiles) and firewall architectures are fundamentally non-isomorphic across vendors; model audit invariants and typed vendor profile bindings instead of broken lowest-common-denominator write schemas.
- **No fragile reverse-engineered ISP-modem scrapers in Core:** Carrier-locked consumer gateways receive silent TR-069 firmware updates and lack recovery paths; keep experimental scrapers strictly out-of-core and default to observe-only + Bridge Mode / upgrade advisories.
- **No collapsing isolated AV/media fabrics onto IT:** Always preserve physical separation between real-time audio/AVoIP networks and general-purpose IT/Wi-Fi.
