"""Diagnostics: the stored schedules and the live state."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from . import SkedHAConfigEntry
from .engine import _iso


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SkedHAConfigEntry
) -> dict[str, Any]:
    engine = entry.runtime_data
    data = engine._data_to_save()
    data["winners"] = {
        category: {
            "schedule": w.schedule_id,
            "start": _iso(w.occurrence.start) if w.occurrence else None,
            "candidates": w.candidates,
        }
        for category, w in engine.winners.items()
    }
    return data
