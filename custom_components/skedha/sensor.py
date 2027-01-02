"""Sensors per category: which schedule wins right now, and when its slot started."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SkedHAConfigEntry
from .const import (
    CATEGORY_SENSOR_PREFIXES,
    DOMAIN,
    NO_WINNER,
    SIGNAL_CATEGORIES_CHANGED,
    SIGNAL_UPDATE,
    sensor_category,
)
from .device import category_device_info
from .engine import SkedHAEngine, _iso


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SkedHAConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    engine = entry.runtime_data
    known: set[str] = set()

    @callback
    def sync() -> None:
        # Only where one schedule wins: without priority logic there is no winner.
        current = engine.priority_categories
        new = current - known
        if new:
            async_add_entities(
                sensor
                for c in sorted(new)
                for sensor in (CategorySensor(engine, c), SlotSensor(engine, c))
            )
            known.update(new)
        registry = er.async_get(hass)
        for category in known - current:
            for prefix in CATEGORY_SENSOR_PREFIXES:
                entity_id = registry.async_get_entity_id("sensor", DOMAIN, prefix + category)
                if entity_id:
                    registry.async_remove(entity_id)
            known.discard(category)

    # Remove sensors of categories that disappeared while Home Assistant was off.
    registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if entity.domain != "sensor":
            continue
        category = sensor_category(entity.unique_id)
        if category is not None and category not in engine.priority_categories:
            registry.async_remove(entity.entity_id)

    sync()
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_CATEGORIES_CHANGED, sync))


class CategorySensor(SensorEntity):
    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_name = "Active schedule"
    _attr_translation_key = "active"  # icons

    def __init__(self, engine: SkedHAEngine, category: str) -> None:
        self.engine = engine
        self.category = category
        self._attr_unique_id = f"{CATEGORY_SENSOR_PREFIXES[0]}{category}"
        self.entity_id = f"sensor.{DOMAIN}_{category}_active"
        self._attr_device_info = category_device_info(category)

    @property
    def native_value(self) -> str:
        winner = self.engine.winners.get(self.category)
        return winner.schedule_id if winner and winner.schedule_id else NO_WINNER

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        winner = self.engine.winners.get(self.category)
        occ = winner.occurrence if winner else None
        schedule = self.engine.schedules.get(winner.key) if winner and winner.key else None
        return {
            "category": self.category,
            "schedule": schedule.id if schedule else None,
            "flags": self.engine.flags_dict(schedule, occ) if schedule else None,
            "slot_start": _iso(occ.start) if occ else None,
            "slot_end": _iso(occ.end) if occ else None,
            "group": occ.group_id if occ else None,
            "slot_id": occ.slot_id if occ else None,
            "candidates": list(winner.candidates) if winner else [],
        }

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_UPDATE, self.async_write_ha_state)
        )


class SlotSensor(SensorEntity):
    """Start of the winning slot: changes on every new slot, also between adjacent ones.

    Empty (unknown) when no slot is running. A state survives restarts and
    reconnections, unlike an event, so consumers can compare it with the last
    slot they handled (schedule + start).
    """

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_name = "Slot"
    _attr_translation_key = "slot"  # icons
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, engine: SkedHAEngine, category: str) -> None:
        self.engine = engine
        self.category = category
        self._attr_unique_id = f"{CATEGORY_SENSOR_PREFIXES[1]}{category}"
        self.entity_id = f"sensor.{DOMAIN}_{category}_slot"
        self._attr_device_info = category_device_info(category)

    @property
    def native_value(self) -> datetime | None:
        winner = self.engine.winners.get(self.category)
        return winner.occurrence.start if winner and winner.occurrence else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        winner = self.engine.winners.get(self.category)
        occ = winner.occurrence if winner else None
        schedule = self.engine.schedules.get(winner.key) if winner and winner.key else None
        return {
            "category": self.category,
            "schedule": schedule.id if schedule else None,
            "slot_end": _iso(occ.end) if occ else None,
            "flags": self.engine.flags_dict(schedule, occ) if schedule else None,
            "group": occ.group_id if occ else None,
            "slot_id": occ.slot_id if occ else None,
        }

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_UPDATE, self.async_write_ha_state)
        )
