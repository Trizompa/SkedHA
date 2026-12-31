"""SkedHA: time-slot scheduler for Home Assistant."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .engine import SkedHAEngine
from .services import async_setup_services
from .store import SkedHAStore

PLATFORMS = [Platform.BINARY_SENSOR, Platform.EVENT, Platform.SENSOR, Platform.SWITCH]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type SkedHAConfigEntry = ConfigEntry[SkedHAEngine]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: SkedHAConfigEntry) -> bool:
    engine = SkedHAEngine(hass, SkedHAStore(hass), entry.entry_id)
    await engine.async_load()
    entry.runtime_data = engine
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    engine.async_start()
    entry.async_on_unload(engine.async_stop)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SkedHAConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
