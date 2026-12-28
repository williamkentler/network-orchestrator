"""Pluggable network & infrastructure drivers (hybrid in-process / RPC contract)."""

from .base import BaseDriver, DriverObservationResult, DriverRegistry
from .nut_ups import NutUpsDriver
from .omada import OmadaOpenApiDriver
from .ping_probe import PingProbeDriver

__all__ = [
    "BaseDriver",
    "DriverObservationResult",
    "DriverRegistry",
    "NutUpsDriver",
    "OmadaOpenApiDriver",
    "PingProbeDriver",
]
