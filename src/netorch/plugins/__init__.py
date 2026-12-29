"""Composable Plugin Architecture for network-orchestrator.

Core interacts strictly through ``PluginManager`` and the six Trait Protocols below
with zero concrete vendor imports. External packages can register plugins via the
``netorch.plugins`` Python entry-point group.
"""

from .contracts import (
    ActionExecutor,
    ActionRequest,
    ActionResult,
    BasePlugin,
    CapabilityProber,
    ChangePlan,
    ClientSource,
    DiscoveryFact,
    DiscoverySource,
    IntentPlanner,
    ObservationBatch,
    ObservedClient,
    PluginManifest,
    StateObserver,
    plugin_traits,
)
from .manager import PluginManager

__all__ = [
    "ActionExecutor",
    "ActionRequest",
    "ActionResult",
    "BasePlugin",
    "CapabilityProber",
    "ChangePlan",
    "ClientSource",
    "DiscoveryFact",
    "DiscoverySource",
    "IntentPlanner",
    "ObservationBatch",
    "ObservedClient",
    "PluginManager",
    "PluginManifest",
    "StateObserver",
    "plugin_traits",
]
