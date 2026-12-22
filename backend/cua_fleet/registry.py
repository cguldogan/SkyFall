"""Fleet machine registry, health cache, per-machine leases, and live frame store."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from cua_fleet.adapters import NodeAdapter, build_adapter
from cua_fleet.config import FleetConfig, MachineConfig
from cua_fleet.events import EventBus
from cua_fleet.models import FrameSnapshot, NodeHealth


class FleetRegistry:
    def __init__(self, config: FleetConfig, events: EventBus) -> None:
        self.config = config
        self._events = events
        self._adapters: dict[str, NodeAdapter] = {}
        self._health: dict[str, NodeHealth] = {}
        self._frames: dict[str, FrameSnapshot] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._active_owners: dict[str, str] = {}

        for m in config.machines:
            # Keep screenshots available for Web UI manual frame capture;
            # FleetToolExecutor strips image blocks when calling text-only LLMs.
            self._adapters[m.id] = build_adapter(m, text_only=False)
            self._locks[m.id] = asyncio.Lock()
            self._health[m.id] = NodeHealth(
                machine_id=m.id,
                online=False,
                transport=m.transport,
                tier=m.tier,
                viewer_mode="spacesd_iframe" if m.transport == "spacesd" else "scoped_frames",
                viewer_url=f"/proxy/{m.id}/viewer/" if m.transport == "spacesd" else None,
                error="Not probed yet",
            )

    def list_configs(self) -> list[MachineConfig]:
        return list(self.config.machines)

    def get_config(self, machine_id: str) -> MachineConfig | None:
        return self.config.get_machine(machine_id)

    def get_adapter(self, machine_id: str) -> NodeAdapter:
        adapter = self._adapters.get(machine_id)
        if adapter is None:
            raise KeyError(f"Unknown machine '{machine_id}'")
        return adapter

    def get_health(self, machine_id: str) -> NodeHealth | None:
        return self._health.get(machine_id)

    def list_health(self) -> list[NodeHealth]:
        return [self._health[m.id] for m in self.config.machines if m.id in self._health]

    def active_owner(self, machine_id: str) -> str | None:
        return self._active_owners.get(machine_id)

    def get_latest_frame(self, machine_id: str) -> FrameSnapshot | None:
        return self._frames.get(machine_id)

    async def update_frame(self, snapshot: FrameSnapshot) -> None:
        self._frames[snapshot.machine_id] = snapshot
        await self._events.publish(
            "frame_update",
            {
                "machine_id": snapshot.machine_id,
                "source": snapshot.source,
                "window_title": snapshot.window_title,
                "captured_at": snapshot.captured_at,
                "mime": snapshot.mime,
                "image_b64": snapshot.image_b64,
            },
        )

    async def probe_one(self, machine_id: str) -> NodeHealth:
        adapter = self.get_adapter(machine_id)
        health = await adapter.health()
        self._health[machine_id] = health
        await self._events.publish("machine_health", health.model_dump(mode="json"))
        return health

    async def probe_all(self) -> list[NodeHealth]:
        tasks = [self.probe_one(m.id) for m in self.config.machines]
        if not tasks:
            return []
        return list(await asyncio.gather(*tasks))

    @asynccontextmanager
    async def acquire(self, machine_id: str, owner: str) -> AsyncIterator[NodeAdapter]:
        lock = self._locks.get(machine_id)
        if lock is None:
            raise KeyError(f"Unknown machine '{machine_id}'")
        async with lock:
            self._active_owners[machine_id] = owner
            await self._events.publish(
                "machine_lease", {"machine_id": machine_id, "owner": owner, "active": True}
            )
            try:
                yield self._adapters[machine_id]
            finally:
                self._active_owners.pop(machine_id, None)
                await self._events.publish(
                    "machine_lease", {"machine_id": machine_id, "owner": None, "active": False}
                )

    async def upsert_machine(self, machine: MachineConfig) -> MachineConfig:
        """Add or update a machine in the live fleet without restarting the server."""
        if machine.id in self._active_owners:
            raise RuntimeError(
                f"Machine '{machine.id}' is currently busy with {self._active_owners[machine.id]}"
            )

        old_adapter = self._adapters.get(machine.id)
        if old_adapter is not None:
            try:
                await old_adapter.close()
            except Exception:
                pass

        replaced = False
        for idx, existing in enumerate(self.config.machines):
            if existing.id == machine.id:
                self.config.machines[idx] = machine
                replaced = True
                break
        if not replaced:
            self.config.machines.append(machine)

        self._adapters[machine.id] = build_adapter(machine, text_only=False)
        self._locks.setdefault(machine.id, asyncio.Lock())
        self._health[machine.id] = NodeHealth(
            machine_id=machine.id,
            online=False,
            transport=machine.transport,
            tier=machine.tier,
            viewer_mode="spacesd_iframe" if machine.transport == "spacesd" else "scoped_frames",
            viewer_url=f"/proxy/{machine.id}/viewer/" if machine.transport == "spacesd" else None,
            error="Not probed yet",
        )
        await self._events.publish("machines_updated", {"action": "upsert", "machine_id": machine.id})
        return machine

    async def remove_machine(self, machine_id: str) -> bool:
        """Remove a machine from the live fleet."""
        if machine_id in self._active_owners:
            raise RuntimeError(
                f"Machine '{machine_id}' is currently busy with {self._active_owners[machine_id]}"
            )
        before = len(self.config.machines)
        self.config.machines = [m for m in self.config.machines if m.id != machine_id]
        if len(self.config.machines) == before:
            return False

        old_adapter = self._adapters.pop(machine_id, None)
        if old_adapter is not None:
            try:
                await old_adapter.close()
            except Exception:
                pass
        self._health.pop(machine_id, None)
        self._frames.pop(machine_id, None)
        self._locks.pop(machine_id, None)
        await self._events.publish("machines_updated", {"action": "delete", "machine_id": machine_id})
        return True

    async def replace_machines(self, machines: list[MachineConfig]) -> None:
        """Replace the full machine list safely (used by config import)."""
        if self._active_owners:
            busy = ", ".join(sorted(self._active_owners))
            raise RuntimeError(f"Cannot import config while machines are busy: {busy}")
        await self.close_all()
        self.config.machines = list(machines)
        self._adapters.clear()
        self._health.clear()
        self._frames.clear()
        self._locks.clear()
        for m in self.config.machines:
            self._adapters[m.id] = build_adapter(m, text_only=False)
            self._locks[m.id] = asyncio.Lock()
            self._health[m.id] = NodeHealth(
                machine_id=m.id,
                online=False,
                transport=m.transport,
                tier=m.tier,
                viewer_mode="spacesd_iframe" if m.transport == "spacesd" else "scoped_frames",
                viewer_url=f"/proxy/{m.id}/viewer/" if m.transport == "spacesd" else None,
                error="Not probed yet",
            )
        await self._events.publish("machines_updated", {"action": "replace"})

    async def close_all(self) -> None:
        await asyncio.gather(
            *(a.close() for a in self._adapters.values()), return_exceptions=True
        )
