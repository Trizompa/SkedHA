"""Event entity: every slot start and end of a schedule."""

from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SkedHAConfigEntry
from .const import EVENT_TYPE_END, EVENT_TYPE_START, SIGNAL_SCHEDULE_ADDED, SIGNAL_SLOT_EVENT
from .engine import SkedHAEngine
from .entity import SkedHAScheduleEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SkedHAConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    engine = entry.runtime_data

    @callback
    def add(key: str) -> None:
        async_add_entities([SlotEvent(engine, key)])

    async_add_entities(SlotEvent(engine, key) for key in engine.schedules)
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_SCHEDULE_ADDED, add))


class SlotEvent(SkedHAScheduleEntity, EventEntity):
    _attr_translation_key = "slot_events"  # icons
    # Off by default: the binary sensor and the bus events cover most uses (see README).
    _attr_entity_registry_enabled_default = False

    @property
    def name(self) -> str:
        return f"{self.schedule_name} slot events"

    def __init__(self, engine: SkedHAEngine, key: str) -> None:
        super().__init__(engine, key, "event", "event")  # event.skedha_<category>_<id>
        self._attr_event_types = [EVENT_TYPE_START, EVENT_TYPE_END]
        self._shown_name: str | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, SIGNAL_SLOT_EVENT.format(self.key), self._handle_slot_event
            )
        )

    @callback
    def _handle_update(self) -> None:
        """Write only a rename: the state itself changes only when an event happens."""
        if self.schedule is not None and self.name != self._shown_name:
            self.async_write_ha_state()

    @callback
    def async_write_ha_state(self) -> None:
        self._shown_name = self.name
        super().async_write_ha_state()

    @callback
    def _handle_slot_event(self, kind: str, data: dict[str, Any]) -> None:
        self._trigger_event(kind, data)
        self.async_write_ha_state()
