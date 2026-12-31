"""Switch: is a schedule enabled."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SkedHAConfigEntry
from .const import SIGNAL_SCHEDULE_ADDED
from .engine import SkedHAEngine, _iso
from .entity import SkedHAScheduleEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SkedHAConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    engine = entry.runtime_data

    @callback
    def add(key: str) -> None:
        async_add_entities([ScheduleSwitch(engine, key)])

    async_add_entities(ScheduleSwitch(engine, key) for key in engine.schedules)
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_SCHEDULE_ADDED, add))


class ScheduleSwitch(SkedHAScheduleEntity, SwitchEntity):
    _attr_translation_key = "schedule"  # icons

    @property
    def name(self) -> str:
        return self.schedule_name

    def __init__(self, engine: SkedHAEngine, key: str) -> None:
        super().__init__(engine, key, "switch", "switch")

    @property
    def is_on(self) -> bool:
        return bool(self.schedule and self.schedule.enabled)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        schedule = self.schedule
        if schedule is None:
            return {}
        rt = self.engine.runtime.get(self.key)
        attrs: dict[str, Any] = {"category": schedule.category}
        if schedule.priority is not None:  # no priority: no attribute
            attrs["priority"] = schedule.priority
        return attrs | {
            "groups": [
                {"id": g.id, "name": g.name, "days": list(g.days), "slots": len(g.slots)}
                for g in schedule.groups
            ],
            "next_start": _iso(rt.upcoming.start) if rt and rt.upcoming else None,
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)

    async def _set(self, enabled: bool) -> None:
        async with self.engine.lock:
            schedule = self.engine.schedules[self.key]
            if schedule.enabled != enabled:
                await self.engine.async_apply({self.key: replace(schedule, enabled=enabled)})
