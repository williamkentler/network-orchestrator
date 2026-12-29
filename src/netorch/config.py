"""Runtime settings and external SITE_DIR YAML loader with ${ENV_VAR} interpolation."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from .models import SiteBundle, SiteMetadata, TopologySpec

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


class AppSettings(BaseSettings):
    """Application settings controlled via NETORCH_* environment variables."""

    model_config = SettingsConfigDict(env_prefix="NETORCH_", extra="ignore")

    site_dir: Path = Path("./examples/campus-site")
    data_dir: Path = Path("./data")
    read_only: bool = True
    poll_interval_seconds: int = 30
    telemetry_flush_seconds: int = 60
    burst_poll_seconds: int = 2
    burst_duration_seconds: int = 900
    raw_telemetry_retention_days: int = 14
    rollup_retention_days: int = 365
    incident_retention_days: int = 90
    heartbeat_url: str | None = None
    heartbeat_interval_seconds: int = 60
    mcp_bind_host: str = "127.0.0.1"
    mcp_port: int = 8090
    mcp_bearer_token: str | None = None
    api_trust_lan: bool = False
    cors_origins: list[str] = Field(default_factory=list)
    ui_dist_dir: Path | None = None


def _interpolate_env(value: Any) -> Any:
    """Resolve ${VAR} or ${VAR:-default} placeholders from process environment."""
    if isinstance(value, dict):
        return {k: _interpolate_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_interpolate_env(item) for item in value]
    if isinstance(value, str):
        def _replace(match: re.Match[str]) -> str:
            var_name = match.group(1)
            default_val = match.group(2)
            env_val = os.environ.get(var_name)
            if env_val is not None:
                return env_val
            if default_val is not None:
                return default_val
            return ""

        return _ENV_PATTERN.sub(_replace, value)
    return value


def load_site_bundle(site_dir: Path) -> SiteBundle:
    """Load and validate site.yaml and topology.yaml from an external SITE_DIR."""
    site_path = site_dir / "site.yaml"
    topology_path = site_dir / "topology.yaml"

    if not site_path.exists():
        raise FileNotFoundError(f"Missing site.yaml in SITE_DIR: {site_dir}")
    if not topology_path.exists():
        raise FileNotFoundError(f"Missing topology.yaml in SITE_DIR: {site_dir}")

    raw_site = yaml.safe_load(site_path.read_text(encoding="utf-8")) or {}
    raw_topo = yaml.safe_load(topology_path.read_text(encoding="utf-8")) or {}

    site_meta = SiteMetadata.model_validate(_interpolate_env(raw_site))
    topo_spec = TopologySpec.model_validate(_interpolate_env(raw_topo))
    return SiteBundle(site=site_meta, topology=topo_spec)
