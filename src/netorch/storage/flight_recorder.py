"""Three-plane SQLite WAL Black-Box Flight Recorder.

Designed specifically for Raspberry Pi 3 SD-card longevity (~250–400 MB budget):
- Plane 1 (``intent_audit.db`` / WAL, synchronous=FULL): Incidents, immutable audit log,
  and zstd-compressed secret-scrubbed raw API fault snapshots (Tier A, 60–90d retention).
- Plane 2 (``telemetry.db`` / WAL, synchronous=NORMAL): RAM-buffered numeric samples
  flushed in batches every 60–300 s (14d raw + 1-year 5-min min/avg/max rollups).
- Plane 3 (In-Memory Digital Twin Cache): Latest ``DeviceObservation`` and
  ``CapabilityProfile`` per ``role_id`` — zero disk churn for volatile live state.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import zstandard as zstd

from ..models import (
    CapabilityProfile,
    DeviceObservation,
    FaultSnapshot,
    IncidentEvent,
    TelemetrySample,
)
from ..redaction import redact_data


class FlightRecorder:
    """Manages separated Intent/Fault, Telemetry, and Live-Cache planes."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)

        self._compressor = zstd.ZstdCompressor(level=6)
        self._decompressor = zstd.ZstdDecompressor()

        # Plane 3: Ephemeral in-memory Digital Twin cache
        self.observations: dict[str, DeviceObservation] = {}
        self.capabilities: dict[str, CapabilityProfile] = {}

        # Plane 2: In-memory telemetry write buffer (SD-card wear protection)
        self._telemetry_buffer: list[TelemetrySample] = []

        # Plane 1 & Plane 2 SQLite connections
        self._events_conn = sqlite3.connect(
            self.data_dir / "events.db", check_same_thread=False
        )
        self._events_conn.execute("PRAGMA journal_mode=WAL;")
        self._events_conn.execute("PRAGMA synchronous=FULL;")

        self._telemetry_conn = sqlite3.connect(
            self.data_dir / "telemetry.db", check_same_thread=False
        )
        self._telemetry_conn.execute("PRAGMA journal_mode=WAL;")
        self._telemetry_conn.execute("PRAGMA synchronous=NORMAL;")

        self._init_schema()

    def _init_schema(self) -> None:
        with self._events_conn:
            self._events_conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS incidents (
                    incident_id TEXT PRIMARY KEY,
                    ts TEXT NOT NULL,
                    role_id TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    category TEXT NOT NULL,
                    title TEXT NOT NULL,
                    plain_english_summary TEXT NOT NULL,
                    suggested_next_check TEXT,
                    root_cause_role_id TEXT,
                    affected_downstream_json TEXT NOT NULL,
                    has_raw_snapshot INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_incidents_ts ON incidents(ts DESC);
                CREATE INDEX IF NOT EXISTS idx_incidents_role ON incidents(role_id, ts DESC);

                CREATE TABLE IF NOT EXISTS fault_snapshots (
                    incident_id TEXT PRIMARY KEY,
                    captured_at TEXT NOT NULL,
                    driver_name TEXT NOT NULL,
                    role_id TEXT NOT NULL,
                    endpoint TEXT,
                    http_status INTEGER,
                    payload_zstd BLOB NOT NULL
                );
                """
            )
        with self._telemetry_conn:
            self._telemetry_conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS telemetry_raw (
                    ts INTEGER NOT NULL,
                    role_id TEXT NOT NULL,
                    metric TEXT NOT NULL,
                    value REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_telemetry_raw_lookup
                    ON telemetry_raw(role_id, metric, ts DESC);

                CREATE TABLE IF NOT EXISTS telemetry_rollup_5m (
                    bucket_ts INTEGER NOT NULL,
                    role_id TEXT NOT NULL,
                    metric TEXT NOT NULL,
                    min_val REAL NOT NULL,
                    avg_val REAL NOT NULL,
                    max_val REAL NOT NULL,
                    sample_count INTEGER NOT NULL,
                    PRIMARY KEY (bucket_ts, role_id, metric)
                );
                """
            )

    def close(self) -> None:
        self.flush_telemetry()
        self._events_conn.close()
        self._telemetry_conn.close()

    # ------------------------------------------------------------------
    # Plane 3: Live Operational Cache
    # ------------------------------------------------------------------
    def update_observation(self, obs: DeviceObservation) -> DeviceObservation | None:
        """Store latest observation in RAM and return the previous observation."""
        prev = self.observations.get(obs.role_id)
        self.observations[obs.role_id] = obs
        return prev

    def update_capabilities(self, profile: CapabilityProfile) -> None:
        self.capabilities[profile.role_id] = profile

    # ------------------------------------------------------------------
    # Plane 1: Tier-A Black-Box Incidents & Sanitized Raw Fault Snapshots
    # ------------------------------------------------------------------
    def record_incident(
        self,
        *,
        role_id: str,
        severity: str,
        category: str,
        title: str,
        plain_english_summary: str,
        suggested_next_check: str | None = None,
        root_cause_role_id: str | None = None,
        affected_downstream: list[str] | None = None,
        raw_snapshot: dict[str, Any] | list[Any] | str | None = None,
        driver_name: str = "core",
        endpoint: str | None = None,
        http_status: int | None = None,
    ) -> IncidentEvent:
        incident_id = f"inc-{uuid.uuid4().hex[:12]}"
        now = datetime.now(UTC)
        has_snap = raw_snapshot is not None
        event = IncidentEvent(
            incident_id=incident_id,
            ts=now,
            role_id=role_id,
            severity=severity,  # type: ignore[arg-type]
            category=category,  # type: ignore[arg-type]
            title=title,
            plain_english_summary=plain_english_summary,
            suggested_next_check=suggested_next_check,
            root_cause_role_id=root_cause_role_id,
            affected_downstream=affected_downstream or [],
            has_raw_snapshot=has_snap,
        )

        with self._events_conn:
            self._events_conn.execute(
                """
                INSERT INTO incidents (
                    incident_id, ts, role_id, severity, category, title,
                    plain_english_summary, suggested_next_check, root_cause_role_id,
                    affected_downstream_json, has_raw_snapshot
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.incident_id,
                    event.ts.isoformat(),
                    event.role_id,
                    event.severity,
                    event.category,
                    event.title,
                    event.plain_english_summary,
                    event.suggested_next_check,
                    event.root_cause_role_id,
                    json.dumps(event.affected_downstream),
                    1 if has_snap else 0,
                ),
            )
            if has_snap:
                scrubbed = redact_data(raw_snapshot)
                blob = self._compressor.compress(json.dumps(scrubbed).encode("utf-8"))
                self._events_conn.execute(
                    """
                    INSERT INTO fault_snapshots (
                        incident_id, captured_at, driver_name, role_id,
                        endpoint, http_status, payload_zstd
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        event.incident_id,
                        now.isoformat(),
                        driver_name,
                        role_id,
                        endpoint,
                        http_status,
                        blob,
                    ),
                )
        return event

    def list_incidents(self, *, since_hours: int = 168, limit: int = 100) -> list[IncidentEvent]:
        cutoff = (datetime.now(UTC) - timedelta(hours=since_hours)).isoformat()
        rows = self._events_conn.execute(
            """
            SELECT incident_id, ts, role_id, severity, category, title,
                   plain_english_summary, suggested_next_check, root_cause_role_id,
                   affected_downstream_json, has_raw_snapshot
            FROM incidents
            WHERE ts >= ?
            ORDER BY ts DESC
            LIMIT ?
            """,
            (cutoff, limit),
        ).fetchall()
        return [
            IncidentEvent(
                incident_id=r[0],
                ts=datetime.fromisoformat(r[1]),
                role_id=r[2],
                severity=r[3],
                category=r[4],
                title=r[5],
                plain_english_summary=r[6],
                suggested_next_check=r[7],
                root_cause_role_id=r[8],
                affected_downstream=json.loads(r[9]),
                has_raw_snapshot=bool(r[10]),
            )
            for r in rows
        ]

    def get_fault_snapshot(self, incident_id: str) -> FaultSnapshot | None:
        row = self._events_conn.execute(
            """
            SELECT incident_id, captured_at, driver_name, role_id,
                   endpoint, http_status, payload_zstd
            FROM fault_snapshots
            WHERE incident_id = ?
            """,
            (incident_id,),
        ).fetchone()
        if not row:
            return None
        raw_bytes = self._decompressor.decompress(row[6])
        payload = json.loads(raw_bytes.decode("utf-8"))
        return FaultSnapshot(
            incident_id=row[0],
            captured_at=datetime.fromisoformat(row[1]),
            driver_name=row[2],
            role_id=row[3],
            endpoint=row[4],
            http_status=row[5],
            payload=payload,
        )

    def export_redacted_fixture(self, incident_id: str) -> dict[str, Any] | None:
        """Export a self-contained, secret-scrubbed unit-test fixture for a real incident."""
        snap = self.get_fault_snapshot(incident_id)
        if snap is None:
            return None
        return redact_data(
            {
                "fixture_schema_version": 1,
                "incident_id": snap.incident_id,
                "captured_at": snap.captured_at.isoformat(),
                "driver_name": snap.driver_name,
                "endpoint": snap.endpoint,
                "http_status": snap.http_status,
                "payload": snap.payload,
            }
        )

    # ------------------------------------------------------------------
    # Plane 2: Tier-B RAM-Buffered Batched Telemetry & 5-Min Rollups
    # ------------------------------------------------------------------
    def buffer_telemetry(self, sample: TelemetrySample) -> None:
        """Append sample to RAM buffer (flushed periodically to protect SD card)."""
        self._telemetry_buffer.append(sample)

    def flush_telemetry(self) -> int:
        """Flush buffered telemetry samples to SQLite in a single transaction."""
        if not self._telemetry_buffer:
            return 0
        batch = self._telemetry_buffer[:]
        self._telemetry_buffer.clear()
        rows = [(int(s.ts.timestamp()), s.role_id, s.metric, float(s.value)) for s in batch]
        with self._telemetry_conn:
            self._telemetry_conn.executemany(
                "INSERT INTO telemetry_raw (ts, role_id, metric, value) VALUES (?, ?, ?, ?)",
                rows,
            )
        return len(rows)

    def rollup_and_prune(
        self, *, raw_retention_days: int = 14, rollup_retention_days: int = 365
    ) -> dict[str, int]:
        """Downsample raw samples into 5-min min/avg/max buckets and prune aged data."""
        self.flush_telemetry()
        now_ts = int(datetime.now(UTC).timestamp())
        raw_cutoff = now_ts - raw_retention_days * 86400
        rollup_cutoff = now_ts - rollup_retention_days * 86400

        with self._telemetry_conn:
            cur_rollup = self._telemetry_conn.execute(
                """
                INSERT OR REPLACE INTO telemetry_rollup_5m (
                    bucket_ts, role_id, metric, min_val, avg_val, max_val, sample_count
                )
                SELECT
                    (ts / 300) * 300 AS bucket_ts,
                    role_id,
                    metric,
                    MIN(value),
                    AVG(value),
                    MAX(value),
                    COUNT(*)
                FROM telemetry_raw
                GROUP BY bucket_ts, role_id, metric
                """
            )
            cur_raw_del = self._telemetry_conn.execute(
                "DELETE FROM telemetry_raw WHERE ts < ?", (raw_cutoff,)
            )
            cur_rollup_del = self._telemetry_conn.execute(
                "DELETE FROM telemetry_rollup_5m WHERE bucket_ts < ?", (rollup_cutoff,)
            )
        return {
            "rollups_written": cur_rollup.rowcount,
            "raw_pruned": cur_raw_del.rowcount,
            "rollups_pruned": cur_rollup_del.rowcount,
        }

    def query_recent_telemetry(
        self, role_id: str, metric: str, *, limit: int = 100
    ) -> list[dict[str, Any]]:
        self.flush_telemetry()
        rows = self._telemetry_conn.execute(
            """
            SELECT ts, value FROM telemetry_raw
            WHERE role_id = ? AND metric = ?
            ORDER BY ts DESC LIMIT ?
            """,
            (role_id, metric, limit),
        ).fetchall()
        return [{"ts": r[0], "value": r[1]} for r in rows]
