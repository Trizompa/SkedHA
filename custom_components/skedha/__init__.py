"""SkedHA: time-slot scheduler for Home Assistant."""

from __future__ import annotations

import logging
from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import CARD_FILE, CARD_URL, DOMAIN, VERSION
from .engine import SkedHAEngine
from .services import async_setup_services
from .store import SkedHAStore
from .websocket import async_setup_websocket

PLATFORMS = [Platform.BINARY_SENSOR, Platform.EVENT, Platform.SENSOR, Platform.SWITCH]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type SkedHAConfigEntry = ConfigEntry[SkedHAEngine]


_LOGGER = logging.getLogger(__name__)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async_setup_services(hass)
    async_setup_websocket(hass)
    await _async_register_card(hass)
    return True


async def _async_register_card(hass: HomeAssistant) -> None:
    """Serve the Lovelace card and load it on every dashboard: no resource to add by hand."""
    if hass.http is None:  # no web server (tests)
        return
    from homeassistant.components.http import StaticPathConfig

    try:
        await hass.http.async_register_static_paths(
            [
                StaticPathConfig(
                    CARD_URL, str(Path(__file__).parent / CARD_FILE), cache_headers=False
                )
            ]
        )
    except RuntimeError as err:  # web server already running and not accepting new paths
        _LOGGER.warning("The SkedHA card could not be registered: %s", err)
        return
    if "frontend" in hass.config.components:
        from homeassistant.components.frontend import add_extra_js_url

        # The version in the URL makes browsers load the new card after an update.
        add_extra_js_url(hass, f"{CARD_URL}?v={VERSION}")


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
