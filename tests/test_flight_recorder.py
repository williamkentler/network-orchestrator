"""Tests for the 3-plane SQLite WAL Black-Box Flight Recorder."""

from pathlib import Path

from netorch.models import TelemetrySample
from netorch.redaction import REDACTED
from netorch.storage import FlightRecorder


def test_flight_recorder_incidents_redacted_zstd_snapshots_and_rollups(tmp_path: Path) -> None:
    rec = FlightRecorder(tmp_path / "data")
    try:
        inc = rec.record_incident(
            role_id="ctrl-1",
            severity="warning",
            category="driver_error",
            title="Omada API schema mismatch",
            plain_english_summary="Unexpected response code from controller.",
            raw_snapshot={
                "errorCode": -1600,
                "accessToken": "secret-jwt-token",
                "msg": "missing api-version v2 header",
            },
            driver_name="omada",
            endpoint="/openapi/v1/abc/sites/s1/devices",
            http_status=404,
        )

        listed = rec.list_incidents(since_hours=24)
        assert len(listed) == 1
        assert listed[0].incident_id == inc.incident_id
        assert listed[0].has_raw_snapshot is True

        snap = rec.get_fault_snapshot(inc.incident_id)
        assert snap is not None
        assert snap.payload["accessToken"] == REDACTED
        assert snap.payload["errorCode"] == -1600

        fixture = rec.export_redacted_fixture(inc.incident_id)
        assert fixture is not None
        assert fixture["fixture_schema_version"] == 1
        assert fixture["payload"]["accessToken"] == REDACTED

        # Telemetry RAM buffering + batch flush + 5-min rollup
        rec.buffer_telemetry(TelemetrySample(role_id="gw-1", metric="latency_ms", value=12.5))
        rec.buffer_telemetry(TelemetrySample(role_id="gw-1", metric="latency_ms", value=18.5))
        flushed = rec.flush_telemetry()
        assert flushed == 2

        rows = rec.query_recent_telemetry("gw-1", "latency_ms")
        assert len(rows) == 2

        stats = rec.rollup_and_prune()
        assert stats["rollups_written"] >= 1
    finally:
        rec.close()
