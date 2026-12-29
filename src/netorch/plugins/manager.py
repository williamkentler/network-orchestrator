"""Dynamic PluginManager loading built-in and external entry-point plugins."""

from __future__ import annotations

import logging
from importlib.metadata import entry_points
from typing import TypeVar

from ..models import ManagementScope
from .contracts import (
    PLUGIN_API_VERSION,
    BasePlugin,
    PluginDescriptor,
    PluginManifest,
    plugin_traits,
)

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP = "netorch.plugins"
T = TypeVar("T")


class PluginManager:
    """Central registry for vendor-neutral plugin discovery, lifecycle, and trait queries."""

    def __init__(self, *, autoload_entrypoints: bool = True) -> None:
        self._plugins: dict[str, BasePlugin] = {}
        self.load_errors: dict[str, str] = {}
        if autoload_entrypoints:
            self.load_entrypoints()

    def register(self, plugin: BasePlugin, *, source: str | None = None) -> None:
        pid = plugin.manifest.plugin_id
        if plugin.manifest.api_version != PLUGIN_API_VERSION:
            raise ValueError(
                f"Plugin '{pid}' targets api_version={plugin.manifest.api_version}, "
                f"expected {PLUGIN_API_VERSION}"
            )
        existing = self._plugins.get(pid)
        if existing is not None and existing.manifest.source == "builtin" and source == "external":
            raise ValueError(f"External plugin cannot shadow built-in plugin_id '{pid}'")
        if source in ("builtin", "external"):
            plugin.manifest = plugin.manifest.model_copy(update={"source": source})
        self._plugins[pid] = plugin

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
                dist_name = getattr(getattr(ep, "dist", None), "name", "")
                src = "builtin" if dist_name == "network-orchestrator" else "external"
                self.register(plugin, source=src)
                loaded += 1
            except Exception as exc:
                logger.exception("Failed to load plugin entry point '%s' (%s)", ep.name, ep.value)
                self.load_errors[ep.name] = str(exc)
        return loaded

    def resolve(self, plugin_id: str) -> BasePlugin | None:
        """Return the registered plugin for ``plugin_id``, or None if missing/failed."""
        return self._plugins.get(plugin_id)

    def get(self, plugin_id: str) -> BasePlugin:
        """Return the registered plugin for ``plugin_id``; raise KeyError if missing."""
        plugin = self._plugins.get(plugin_id)
        if plugin is None:
            raise KeyError(f"Plugin '{plugin_id}' is not registered or failed to load")
        return plugin

    def has(self, plugin_id: str) -> bool:
        return plugin_id in self._plugins

    def is_controller_hub(self, plugin_id: str) -> bool:
        plugin = self._plugins.get(plugin_id)
        if plugin is None:
            return False
        return plugin.manifest.management_scope == ManagementScope.CONTROLLER_HUB

    def with_trait(self, trait: type[T]) -> list[T]:
        return [p for p in self._plugins.values() if isinstance(p, trait)]  # type: ignore[misc]

    async def startup_all(self) -> None:
        for plugin in self._plugins.values():
            try:
                await plugin.startup()
            except Exception:
                logger.exception("Plugin '%s' startup failed", plugin.manifest.plugin_id)

    async def shutdown_all(self) -> None:
        for plugin in self._plugins.values():
            try:
                await plugin.shutdown()
            except Exception:
                logger.exception("Plugin '%s' shutdown failed", plugin.manifest.plugin_id)

    def list_descriptors(self) -> list[PluginDescriptor]:
        items: list[PluginDescriptor] = []
        for plugin in sorted(self._plugins.values(), key=lambda p: p.manifest.plugin_id):
            items.append(
                PluginDescriptor(
                    **plugin.manifest.model_dump(),
                    traits=plugin_traits(plugin),
                )
            )
        return items

    def list_manifests(self) -> list[dict[str, object]]:
        return [d.model_dump(mode="json") for d in self.list_descriptors()]

    def manifests_raw(self) -> list[PluginManifest]:
        return [p.manifest for p in self._plugins.values()]
