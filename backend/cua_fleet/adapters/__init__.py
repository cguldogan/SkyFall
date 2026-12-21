"""Adapter factory for fleet machines."""

from __future__ import annotations

from cua_fleet.adapters.base import NodeAdapter, TierViolationError
from cua_fleet.adapters.driver_stdio import DriverStdioAdapter
from cua_fleet.adapters.spacesd import SpacesdAdapter
from cua_fleet.config import MachineConfig


def build_adapter(config: MachineConfig, *, text_only: bool = False) -> NodeAdapter:
    if config.transport == "spacesd":
        return SpacesdAdapter(config)
    return DriverStdioAdapter(config, text_only=text_only)


__all__ = ["DriverStdioAdapter", "NodeAdapter", "SpacesdAdapter", "TierViolationError", "build_adapter"]
