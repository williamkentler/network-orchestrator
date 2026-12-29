"""Dynamic PluginManager loading built-in and external entry-point plugins."""

from __future__ import annotations

import logging
from importlib.metadata import entry_points
from typing import Any, TypeVar

from ..models import ManagementScope
from .contracts import BasePlugin, PluginManifest, plugin_traits

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP = "netorch.plugins"
T = TypeVar("T")


class PluginManager:
    """Central registry for vendor-neutral plugin discovery and trait queries."""

    def __init__(self, *, autoload_entrypoints: bool = True) -> None:
        self._plugins: dict[str, BasePlugin] = {}
        if autoload_entrypoints:
            self.load_entrypoints()

    def register(self, plugin: BasePlugin, *, source: str | None = None) -> None:
        if source in ("builtin", "external"):
            plugin.manifest = plugin.manifest.model_copy(update={"source": source})
        self._plugins[plugin.manifest.plugin_id] = plugin

    def load_entrypoints(self) -> int:
        """Discover and instantiate all plugins registered under ``netorch.plugins``."""
        loaded = 0
        eps = entry_points(group=ENTRY_POINT_GROUP)
        for ep in eps:
            if ep.name in self._plugins:
                continue
            try:
                factory = ep.load()
                plugin = factory() if callable(factory) else factory
                src = "builtin" if ep.value.startswith("netorch.plugins.") else "external"
                self.register(plugin, source=src)
                loaded += 1
            except Exception:
                logger.exception("Failed to load plugin entry point '%s' (%s)", ep.name, ep.value)
        return loaded

    def get(self, plugin_id: str) -> BasePlugin:
        if plugin_id in self._plugins:
            return self._plugins[plugin_id]
        if "passive" in self._plugins:
            return self._plugins["passive"]
        raise KeyError(f"Plugin '{plugin_id}' not registered and no 'passive' fallback available")

    def has(self, plugin_id: str) -> bool:
        return plugin_id in self._plugins

    def is_controller_hub(self, plugin_id: str) -> bool:
        """Return True if the plugin manages child devices as a controller hub."""
        if plugin_id not in self._plugins:
            return False
        return self._plugins[plugin_id].manifest.management_scope == ManagementScope.CONTROLLER_HUB

    def with_trait(self, trait: type[T]) -> list[T]:
        """Return all registered plugins implementing a specific Trait Protocol."""
        return [p for p in self._plugins.values() if isinstance(p, trait)]  # type: ignore[misc]

    def list_manifests(self) -> list[dict[str, Any]]:
        """Serialize all registered plugin manifests + implemented trait lists for API/UI/MCP."""
        items: list[dict[str, Any]] = []
        for plugin in sorted(self._plugins.values(), key=lambda p: p.manifest.plugin_id):
            dumped = plugin.manifest.model_dump(mode="json")
            dumped["traits"] = plugin_traits(plugin)
            items.append(dumped)
        return items

    def manifests_raw(self) -> list[PluginManifest]:
        return [p.manifest for p in self._plugins.values()]
