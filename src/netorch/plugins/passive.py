"""Built-in Tier-3 passive digital twin plugin (unmanaged switches, static topology nodes)."""

from __future__ import annotations

from ..models import (
    CapabilityProfile,
    DeviceObservation,
    DeviceSpec,
    DriverQualityTier,
    ManagementScope,
    TransportClass,
)
from .contracts import BasePlugin, ObservationBatch, PluginManifest


class PassivePlugin(BasePlugin):
    """Tier-3 passive twin implementing CapabilityProber and StateObserver."""

    manifest = PluginManifest(
        plugin_id="passive",
        display_name="Passive / Manual Twin",
        version="0.1.0",
        description="Models unmanaged switches and non-API hardware in topology and bottleneck analysis.",
        quality_tier=DriverQualityTier.BRONZE,
        management_scope=ManagementScope.PASSIVE_TWIN,
        transport_class=TransportClass.PASSIVE,
    )

    async def probe_capabilities(
        self, device: DeviceSpec, managed_children: list[DeviceSpec] | None = None
    ) -> list[CapabilityProfile]:
        return [
            CapabilityProfile(
                role_id=device.identity.role_id,
                driver_name=self.manifest.plugin_id,
                quality_tier=self.manifest.quality_tier,
                management_scope=self.manifest.management_scope,
                transport_class=self.manifest.transport_class,
                operating_mode=device.operating_mode,
                capabilities=dict(device.capability_overrides),
            )
        ]

    async def observe(
        self, device: DeviceSpec, managed_children: list[DeviceSpec] | None = None
    ) -> ObservationBatch:
        return ObservationBatch(
            observations=[
                DeviceObservation(
                    role_id=device.identity.role_id,
                    status="unknown",
                    metrics={"passive": True},
                )
            ]
        )


def create_plugin() -> PassivePlugin:
    return PassivePlugin()
