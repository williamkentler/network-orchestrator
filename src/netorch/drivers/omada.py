"""Backward-compatible shim — see ``netorch.plugins.omada``."""

from ..plugins.omada import (
    OMADA_RATE_LIMIT_CODE,
    OMADA_TOKEN_EXPIRED_CODE,
    OmadaApiError,
    parse_omada_uptime,
)
from ..plugins.omada import OmadaOpenApiPlugin as OmadaOpenApiDriver

__all__ = [
    "OMADA_RATE_LIMIT_CODE",
    "OMADA_TOKEN_EXPIRED_CODE",
    "OmadaApiError",
    "OmadaOpenApiDriver",
    "parse_omada_uptime",
]
