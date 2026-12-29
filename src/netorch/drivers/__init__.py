"""Backward-compatible re-exports pointing to ``netorch.plugins``."""

from ..plugins import ObservationBatch as DriverObservationResult
from ..plugins import PluginManager as DriverRegistry
from ..plugins.nut_ups import NutUpsPlugin as NutUpsDriver
from ..plugins.omada import OmadaApiError, parse_omada_uptime
from ..plugins.omada import OmadaOpenApiPlugin as OmadaOpenApiDriver
from ..plugins.passive import PassivePlugin as PassiveDriver
from ..plugins.ping_probe import PingProbePlugin as PingProbeDriver

__all__ = [
    "DriverObservationResult",
    "DriverRegistry",
    "NutUpsDriver",
    "OmadaApiError",
    "OmadaOpenApiDriver",
    "PassiveDriver",
    "PingProbeDriver",
    "parse_omada_uptime",
]
