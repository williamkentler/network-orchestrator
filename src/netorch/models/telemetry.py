"""Operational observations, typed domain sub-models, flight-recorder events, and repairs."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from .capabilities import AssuranceLevel


class SystemObservation(BaseModel):
    """Normalized live system health metrics reported by managed devices."""

    cpu_pct: float | None = None
    memory_pct: float | None = None
    load_1m: float | None = None
    temperature_c: float | None = None
    firmware_version: str | None = None
    model: str | None = None
    observed_ip: str | None = None
    uptime_display: str | None = None
    nvram_used_bytes: int | None = None
    nvram_total_bytes: int | None = None


class UplinkObservation(BaseModel):
    """Normalized live upstream connection state observed on a device."""

    parent_role_id: str | None = None
    parent_name: str | None = None
    parent_mac: str | None = None
    parent_port: str | None = None
    link_speed_mbps: int | None = None
    vlan_id: int | None = None


class PluginIssue(BaseModel):
    """Stateful, deduplicated repair/warning issue (Home Assistant Repairs pattern)."""

    issue_id: str
    role_id: str
    plugin_id: str
    severity: Literal["info", "warning", "critical"] = "warning"
    category: str = "plugin_health"
    title: str
    summary: str
    remediation: str | None = None
    auto_clear_on_success: bool = True
    first_seen_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_seen_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class DeviceObservation(BaseModel):
    """Latest live operational snapshot for a single device (ephemeral cache plane)."""

    role_id: str
    observed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    status: Literal["up", "degraded", "down", "unknown"] = "unknown"
    assurance: AssuranceLevel = AssuranceLevel.INFERRED
    latency_ms: float | None = None
    packet_loss_pct: float | None = None
    uptime_seconds: int | None = None
    client_count: int | None = None
    poe_watts: float | None = None
    ups_on_battery: bool | None = None
    ups_battery_pct: float | None = None
    ups_load_pct: float | None = None
    ups_input_voltage: float | None = None
    system: SystemObservation | None = None
    uplink: UplinkObservation | None = None
    # Vendor-specific escape hatch for raw diagnostic inspection only
    metrics: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


class TelemetrySample(BaseModel):
    """Single numeric time-series point buffered in RAM and batch-flushed to SQLite."""

    ts: datetime = Field(default_factory=lambda: datetime.now(UTC))
    role_id: str
    metric: str
    value: float


class IncidentEvent(BaseModel):
    """Tier-A flight-recorder event (state transitions, uptime resets, driver/API errors)."""

    incident_id: str
    ts: datetime = Field(default_factory=lambda: datetime.now(UTC))
    role_id: str
    severity: Literal["info", "warning", "critical"] = "warning"
    category: Literal[
        "state_transition",
        "uptime_reset",
        "power_event",
        "driver_error",
        "wan_failover",
        "segmentation",
    ]
    title: str
    plain_english_summary: str
    suggested_next_check: str | None = None
    root_cause_role_id: str | None = None
    affected_downstream: list[str] = Field(default_factory=list)
    has_raw_snapshot: bool = False


class FaultSnapshot(BaseModel):
    """Sanitized raw vendor payload captured on error/schema mismatch (stored zstd-compressed)."""

    incident_id: str
    captured_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    driver_name: str
    role_id: str
    endpoint: str | None = None
    http_status: int | None = None
    payload: dict[str, Any] | list[Any] | str


class WhatIfUpgrade(BaseModel):
    """Actionable upgrade/reconfiguration suggestion showing unlocked capabilities."""

    target_role_id: str
    action: str
    unlocks: list[str] = Field(default_factory=list)


class BottleneckFinding(BaseModel):
    """Hardware or topology bottleneck restricting a site-wide capability goal."""

    goal_id: str
    goal_title: str
    status: Literal["ready", "degraded", "blocked"]
    assurance: AssuranceLevel = AssuranceLevel.INFERRED
    limiting_devices: list[str] = Field(default_factory=list)
    affected_downstream: list[str] = Field(default_factory=list)
    plain_english_reason: str
    manual_workaround: str | None = None
    what_if_upgrade: WhatIfUpgrade | None = None


class SinceLastVisitSummary(BaseModel):
    """Compact digest tailored for 1–2x/week operator check-ins."""

    site_name: str
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    window_hours: int = 168
    overall_health: Literal["healthy", "attention_needed", "degraded"]
    headline: str
    devices_total: int
    devices_up: int
    devices_down: int
    devices_unknown: int
    incidents_count: int
    uptime_resets_count: int
    power_events_count: int
    blocked_goals_count: int
    degraded_goals_count: int
    active_issues_count: int = 0
    recent_incidents: list[IncidentEvent] = Field(default_factory=list)
