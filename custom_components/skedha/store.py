"""Persistence in .storage/skedha."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import STORAGE_KEY, STORAGE_VERSION


class SkedHAStore(Store[dict[str, Any]]):
    """Versioned store.

    Bump STORAGE_VERSION and extend _async_migrate_func when the format changes.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(hass, STORAGE_VERSION, STORAGE_KEY, atomic_writes=True)

    async def _async_migrate_func(
        self, old_major_version: int, old_minor_version: int, old_data: dict[str, Any]
    ) -> dict[str, Any]:
        # Version 1 is the first format: nothing to migrate yet.
        return old_data


def empty_data() -> dict[str, Any]:
    return {"schedules": [], "runtime": {}}
