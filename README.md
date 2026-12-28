# network-orchestrator

**Home Assistant for Networks** — a lightweight, vendor-agnostic visibility, capability-analysis, and cross-provider orchestration layer for hybrid networks.

`network-orchestrator` lets existing vendor controllers (like TP-Link Omada, UniFi, or Netgear Engage) handle heavy low-level device management as efficient "black-box middlemen" while unifying them with standalone managed devices (like OpenWrt), unmanaged switches, isolated AV/media fabrics, multi-WAN links, and UPS/PDU power gear. It enables safe cross-provider workflows (such as deploying an SSID across both Omada and OpenWrt) and surfaces exactly **which pieces of hardware restrict the capabilities of your network as a whole**.

## Documentation

- [Aims & Design Principles](docs/aims-and-principles.md) — Vision, hybrid-network problem statement, core principles, functional aims, and explicit non-goals
- [Architecture & Roadmap](docs/architecture-and-roadmap.md) — Observed Digital Twin, 3-tier identity, runtime capability probing & bottleneck surfacing, RPC driver quality tiers, and phased milestones (`v0.1`–`v0.4`)

## Status

Currently in early architecture and design (`pre-v0.1`).
