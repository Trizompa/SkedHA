"""Shared entity base."""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, SIGNAL_UPDATE
from .device import category_device_info
from .engine import SkedHAEngine
from .model import Schedule


class SkedHAScheduleEntity(Entity):
    """An entity that belongs to one schedule; its device is the schedule's category."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, engine: SkedHAEngine, key: str, platform: str, suffix: str) -> None:
        self.engine = engine
        self.key = key  # <category>.<id>; the category never changes
        schedule = engine.schedules[key]
        self.schedule_id = schedule.id
        self._attr_unique_id = f"{key}-{suffix}"
        tail = f"_{suffix}" if suffix != platform else ""
        # <platform>.skedha_<category>_<id>[_<suffix>]
        self.entity_id = f"{platform}.{DOMAIN}_{schedule.entity_base}{tail}"
        self._attr_device_info = category_device_info(schedule.category)

    @property
    def schedule(self) -> Schedule | None:
        return self.engine.schedules.get(self.key)

    @property
    def schedule_name(self) -> str:
        schedule = self.schedule
        return schedule.name if schedule else self.schedule_id

    @property
    def available(self) -> bool:
        return self.schedule is not None

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_UPDATE, self._handle_update)
        )

    @callback
    def _handle_update(self) -> None:
        if self.schedule is not None:
            self.async_write_ha_state()
