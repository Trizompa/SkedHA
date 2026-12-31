"""Shared fixtures."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.setup import async_setup_component

from custom_components.skedha.const import (
    DOMAIN,
    EVENT_ACTIVE_CHANGED,
    EVENT_SLOT_END,
    EVENT_SLOT_START,
)

from .common import MockConfigEntry


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load custom_components/ in every test."""


@pytest.fixture
def event_entities_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Create the event entities enabled (they are disabled by default)."""
    from custom_components.skedha.event import SlotEvent

    monkeypatch.setattr(SlotEvent, "_attr_entity_registry_enabled_default", True)


@pytest.fixture
async def london(hass: HomeAssistant) -> HomeAssistant:
    await hass.config.async_set_time_zone("Europe/London")
    hass.config.latitude = 51.5
    hass.config.longitude = -0.12
    return hass


@pytest.fixture
async def setup(london: HomeAssistant) -> Callable[[], Any]:
    """Set up the integration (call again after unload to simulate a restart)."""
    entry = MockConfigEntry(domain=DOMAIN, title="SkedHA")
    entry.add_to_hass(london)

    async def _setup() -> MockConfigEntry:
        await async_setup_component(london, DOMAIN, {})
        if entry.state.name != "LOADED":
            await london.config_entries.async_setup(entry.entry_id)
        await london.async_block_till_done()
        return entry

    return _setup


@pytest.fixture
def events(hass: HomeAssistant) -> list[tuple[str, dict[str, Any]]]:
    """Every SkedHA bus event, in order, as (type, data)."""
    seen: list[tuple[str, dict[str, Any]]] = []

    @callback  # runs in the event loop, in firing order (a plain function would run in a thread)
    def record(event: Event) -> None:
        seen.append((event.event_type, dict(event.data)))

    for event_type in (EVENT_SLOT_START, EVENT_SLOT_END, EVENT_ACTIVE_CHANGED):
        hass.bus.async_listen(event_type, record)
    return seen
