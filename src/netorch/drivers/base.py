"""Hybrid Driver Contract supporting in-process async (Pi 3) & RPC sidecars."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, Field

from ..models import (
    CapabilityProfile,
    DeviceObservation,
    DeviceSpec,
    DriverQualityTier,
    ManagementScope,
    TransportClass,
)


class DriverObservationResult(BaseModel):
    """Normalized batch returned by a driver observe() call (controller or device)."""

    observations: list[DeviceObservation] = Field(default_factory=list)
    capabilities: list[CapabilityProfile] = Field(default_factory=list)
    raw_error_payload: dict[str, Any] | list[Any] | str | None = None
    error_endpoint: str | None = None
    error_http_status: int | None = None


class BaseDriver(ABC):
    """Strict decoupled contract implemented by all Core and External drivers."""

    driver_name: str = "base"
    quality_tier: DriverQualityTier = DriverQualityTier.BRONZE
    management_scope: ManagementScope = ManagementScope.PASSIVE_TWIN
    transport_class: TransportClass = TransportClass.PASSIVE

    @abstractmethod
    async def probe_capabilities(
        self, device: DeviceSpec, managed_children: list[DeviceSpec] | None = None
    ) -> list[CapabilityProfile]:
        """Dynamically probe live capabilities of the device (and any managed children)."""

    @abstractmethod
    async def observe(
        self, device: DeviceSpec, managed_children: list[DeviceSpec] | None = None
    ) -> DriverObservationResult:
        """Fetch live read-only operational state for the device (and managed children)."""


class PassiveDriver(BaseDriver):
    """Tier-3 passive digital twin (unmanaged switches, static topology nodes)."""

    driver_name = "passive"
    quality_tier = DriverQualityTier.BRONZE
    management_scope = ManagementScope.PASSIVE_TWIN
    transport_class = TransportClass.PASSIVE

    async def probe_capabilities(
        self, device: DeviceSpec, managed_children: list[DeviceSpec] | None = None
    ) -> list[CapabilityProfile]:
        return [
            CapabilityProfile(
                role_id=device.identity.role_id,
                driver_name=self.driver_name,
                quality_tier=self.quality_tier,
                management_scope=self.management_scope,
                transport_class=self.transport_class,
                operating_mode=device.operating_mode,
                capabilities=dict(device.capability_overrides),
            )
        ]

    async def observe(
        self, device: DeviceSpec, managed_children: list[DeviceSpec] | None = None
    ) -> DriverObservationResult:
        return DriverObservationResult(
            observations=[
                DeviceObservation(
                    role_id=device.identity.role_id,
                    status="unknown",
                    metrics={"passive": True},
                )
            ]
        )


class DriverRegistry:
    """Registry mapping driver names in topology.yaml to driver instances."""

    def __init__(self) -> None:
        self._drivers: dict[str, BaseDriver] = {"passive": PassiveDriver()}

    def register(self, driver: BaseDriver) -> None:
        self._drivers[driver.driver_name] = driver

    def get(self, name: str) -> BaseDriver:
        return self._drivers.get(name, self._drivers["passive"])
