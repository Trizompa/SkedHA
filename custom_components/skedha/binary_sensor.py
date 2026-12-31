"""Binary sensor: is a schedule (enabled and) inside a slot."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorEntity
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
        async_add_entities([SlotBinarySensor(engine, key)])

    async_add_entities(SlotBinarySensor(engine, key) for key in engine.schedules)
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_SCHEDULE_ADDED, add))


class SlotBinarySensor(SkedHAScheduleEntity, BinarySensorEntity):
    _attr_translation_key = "slot"  # icons

    @property
    def name(self) -> str:
        return f"{self.schedule_name} slot"

    def __init__(self, engine: SkedHAEngine, key: str) -> None:
        super().__init__(engine, key, "binary_sensor", "slot")

    @property
    def is_on(self) -> bool:
        return self.engine.is_on(self.key)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        schedule = self.schedule
        rt = self.engine.runtime.get(self.key)
        if schedule is None or rt is None:
            return {}
        active = rt.active if schedule.enabled else None
        nxt = rt.upcoming
        return {
            "flags": self.engine.flags_dict(schedule, active),
            "slot_start": _iso(active.start) if active else None,
            "slot_end": _iso(active.end) if active else None,
            "group": active.group_id if active else None,
            "slot_id": active.slot_id if active else None,
            "next_start": _iso(nxt.start) if nxt else None,
            "next_end": _iso(nxt.end) if nxt else None,
            "next_flags": self.engine.flags_dict(schedule, nxt),
            "last_start": _iso(rt.last_start),
            "last_end": _iso(rt.last_end),
            "overridden": rt.overridden,
            "category": schedule.category,
        }
