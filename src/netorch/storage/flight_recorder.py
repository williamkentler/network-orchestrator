"""Three-plane SQLite WAL Black-Box Flight Recorder (thread-safe & SD-card friendly).

Hardened design:
- Guarded by ``threading.Lock`` + ``PRAGMA busy_timeout=5000`` for safe concurrent access.
- Scrubs ALL persisted text fields (title, summary, next_check, endpoint, raw_snapshot).
- Clears RAM ``_telemetry_buffer`` ONLY AFTER the SQLite commit succeeds.
- Queries telemetry by merging SQLite (``raw`` or ``5m`` rollups) + RAM buffer in memory
  WITHOUT forcing an SD-card flush on every UI chart render.
- Prunes aged ``incidents`` and ``fault_snapshots`` alongside telemetry rollups.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import zstandard as zstd

from ..models import (
    CapabilityProfile,
    DeviceObservation,
    FaultSnapshot,
    IncidentEvent,
    PluginIssue,
    TelemetrySample,
)
from ..redaction import redact_data, redact_text


class FlightRecorder:
    """Manages separated Intent/Fault, Telemetry, and Live-Cache planes."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)

        self._lock = threading.Lock()
        self._compressor = zstd.ZstdCompressor(level=6)
        self._decompressor = zstd.ZstdDecompressor()

        # Plane 3: Ephemeral in-memory Digital Twin cache
        self.observations: dict[str, DeviceObservation] = {}
        self.capabilities: dict[str, CapabilityProfile] = {}
        self.active_issues: dict[str, PluginIssue] = {}

        # Plane 2: In-memory telemetry write buffer (SD-card wear protection)
        self._telemetry_buffer: list[TelemetrySample] = []

        self._events_conn = sqlite3.connect(
            self.data_dir / "events.db", check_same_thread=False
        )
        self._events_conn.execute("PRAGMA journal_mode=WAL;")
        self._events_conn.execute("PRAGMA synchronous=FULL;")
        self._events_conn.execute("PRAGMA busy_timeout=5000;")

        self._telemetry_conn = sqlite3.connect(
            self.data_dir / "telemetry.db", check_same_thread=False
        )
        self._telemetry_conn.execute("PRAGMA journal_mode=WAL;")
        self._telemetry_conn.execute("PRAGMA synchronous=NORMAL;")
        self._telemetry_conn.execute("PRAGMA busy_timeout=5000;")

        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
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
        with self._lock:
            self._events_conn.close()
            self._telemetry_conn.close()

    # ------------------------------------------------------------------
    # Plane 3: Live Operational Cache & Stateful Issues (Repairs)
    # ------------------------------------------------------------------
    def update_observation(self, obs: DeviceObservation) -> DeviceObservation | None:
        if obs.error:
            obs = obs.model_copy(update={"error": redact_text(obs.error)})
        prev = self.observations.get(obs.role_id)
        self.observations[obs.role_id] = obs
        return prev

    def update_capabilities(self, profile: CapabilityProfile) -> None:
        if profile.warnings:
            profile = profile.model_copy(
                update={"warnings": [redact_text(w) for w in profile.warnings]}
            )
        self.capabilities[profile.role_id] = profile

    def upsert_issue(self, issue: PluginIssue) -> None:
        now = datetime.now(UTC)
        clean = issue.model_copy(
            update={
                "title": redact_text(issue.title),
                "summary": redact_text(issue.summary),
                "remediation": redact_text(issue.remediation) if issue.remediation else None,
                "last_seen_at": now,
            }
        )
        existing = self.active_issues.get(clean.issue_id)
        if existing is not None:
            clean.first_seen_at = existing.first_seen_at
        self.active_issues[clean.issue_id] = clean

    def clear_auto_issues_for(self, role_id: str, plugin_id: str, keep_ids: set[str]) -> None:
        to_remove = [
            iid
            for iid, iss in self.active_issues.items()
            if iss.role_id == role_id
            and iss.plugin_id == plugin_id
            and iss.auto_clear_on_success
            and iid not in keep_ids
        ]
        for iid in to_remove:
            self.active_issues.pop(iid, None)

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
            title=redact_text(title),
            plain_english_summary=redact_text(plain_english_summary),
            suggested_next_check=redact_text(suggested_next_check)
            if suggested_next_check
            else None,
            root_cause_role_id=root_cause_role_id,
            affected_downstream=affected_downstream or [],
            has_raw_snapshot=has_snap,
        )
        safe_endpoint = redact_text(endpoint) if endpoint else None

        with self._lock, self._events_conn:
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
                        safe_endpoint,
                        http_status,
                        blob,
                    ),
                )
        return event

    def list_incidents(
        self,
        *,
        since_hours: int = 168,
        limit: int = 100,
        role_id: str | None = None,
        category: str | None = None,
    ) -> list[IncidentEvent]:
        cutoff = (datetime.now(UTC) - timedelta(hours=since_hours)).isoformat()
        clauses = ["ts >= ?"]
        params: list[Any] = [cutoff]
        if role_id:
            clauses.append("role_id = ?")
            params.append(role_id)
        if category:
            clauses.append("category = ?")
            params.append(category)
        params.append(limit)
        sql = f"""
            SELECT incident_id, ts, role_id, severity, category, title,
                   plain_english_summary, suggested_next_check, root_cause_role_id,
                   affected_downstream_json, has_raw_snapshot
            FROM incidents
            WHERE {' AND '.join(clauses)}
            ORDER BY ts DESC
            LIMIT ?
        """
        with self._lock:
            rows = self._events_conn.execute(sql, params).fetchall()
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
        with self._lock:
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
        with self._lock:
            self._telemetry_buffer.append(sample)

    def flush_telemetry(self) -> int:
        """Flush buffered telemetry samples to SQLite; clear buffer ONLY after commit."""
        with self._lock:
            if not self._telemetry_buffer:
                return 0
            batch = self._telemetry_buffer[:]
            rows = [(int(s.ts.timestamp()), s.role_id, s.metric, float(s.value)) for s in batch]
            with self._telemetry_conn:
                self._telemetry_conn.executemany(
                    "INSERT INTO telemetry_raw (ts, role_id, metric, value) VALUES (?, ?, ?, ?)",
                    rows,
                )
            # Only remove flushed samples after commit succeeds
            del self._telemetry_buffer[: len(batch)]
            return len(rows)

    def rollup_and_prune(
        self,
        *,
        raw_retention_days: int = 14,
        rollup_retention_days: int = 365,
        incident_retention_days: int = 90,
    ) -> dict[str, int]:
        """Downsample raw telemetry into 5-min rollups and prune aged telemetry & incidents."""
        self.flush_telemetry()
        now_dt = datetime.now(UTC)
        now_ts = int(now_dt.timestamp())
        raw_cutoff = now_ts - raw_retention_days * 86400
        rollup_cutoff = now_ts - rollup_retention_days * 86400
        inc_cutoff = (now_dt - timedelta(days=incident_retention_days)).isoformat()

        with self._lock:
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
            with self._events_conn:
                cur_snap_del = self._events_conn.execute(
                    "DELETE FROM fault_snapshots WHERE captured_at < ?", (inc_cutoff,)
                )
                cur_inc_del = self._events_conn.execute(
                    "DELETE FROM incidents WHERE ts < ?", (inc_cutoff,)
                )
        return {
            "rollups_written": cur_rollup.rowcount,
            "raw_pruned": cur_raw_del.rowcount,
            "rollups_pruned": cur_rollup_del.rowcount,
            "incidents_pruned": cur_inc_del.rowcount,
            "snapshots_pruned": cur_snap_del.rowcount,
        }

    def query_recent_telemetry(
        self, role_id: str, metric: str, *, limit: int = 100
    ) -> list[dict[str, Any]]:
        """Read recent samples merging SQLite + RAM buffer WITHOUT forcing a disk flush."""
        with self._lock:
            rows = self._telemetry_conn.execute(
                """
                SELECT ts, value FROM telemetry_raw
                WHERE role_id = ? AND metric = ?
                ORDER BY ts DESC LIMIT ?
                """,
                (role_id, metric, limit),
            ).fetchall()
            mem_rows = [
                (int(s.ts.timestamp()), float(s.value))
                for s in self._telemetry_buffer
                if s.role_id == role_id and s.metric == metric
            ]
        combined = sorted(rows + mem_rows, key=lambda r: r[0], reverse=True)[:limit]
        return [{"ts": r[0], "value": r[1]} for r in combined]

    def query_telemetry_series(
        self,
        role_id: str,
        metric: str,
        *,
        hours: int = 24,
        resolution: Literal["auto", "raw", "5m"] = "auto",
    ) -> tuple[Literal["raw", "5m"], list[dict[str, Any]]]:
        """Query time-ordered telemetry series for charts without forcing an SD-card flush."""
        now_ts = int(datetime.now(UTC).timestamp())
        cutoff = now_ts - hours * 3600
        effective_res: Literal["raw", "5m"] = (
            ("5m" if hours > 72 else "raw") if resolution == "auto" else resolution
        )

        with self._lock:
            if effective_res == "5m":
                rows = self._telemetry_conn.execute(
                    """
                    SELECT bucket_ts, min_val, avg_val, max_val
                    FROM telemetry_rollup_5m
                    WHERE role_id = ? AND metric = ? AND bucket_ts >= ?
                    ORDER BY bucket_ts ASC
                    """,
                    (role_id, metric, cutoff),
                ).fetchall()
                points = [
                    {"ts": r[0], "value": round(float(r[2]), 3), "min": r[1], "max": r[3]}
                    for r in rows
                ]
                return "5m", points

            rows = self._telemetry_conn.execute(
                """
                SELECT ts, value FROM telemetry_raw
                WHERE role_id = ? AND metric = ? AND ts >= ?
                ORDER BY ts ASC
                """,
                (role_id, metric, cutoff),
            ).fetchall()
            mem_rows = [
                (int(s.ts.timestamp()), float(s.value))
                for s in self._telemetry_buffer
                if s.role_id == role_id and s.metric == metric and int(s.ts.timestamp()) >= cutoff
            ]

        combined = sorted(rows + mem_rows, key=lambda r: r[0])
        return "raw", [{"ts": r[0], "value": round(float(r[1]), 3)} for r in combined]

    def list_available_metrics(self, role_id: str) -> list[str]:
        with self._lock:
            rows = self._telemetry_conn.execute(
                "SELECT DISTINCT metric FROM telemetry_raw WHERE role_id = ?", (role_id,)
            ).fetchall()
            mem_metrics = {s.metric for s in self._telemetry_buffer if s.role_id == role_id}
        return sorted({r[0] for r in rows} | mem_metrics)
