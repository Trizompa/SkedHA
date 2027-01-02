"""WebSocket API for the SkedHA card: the whole configuration plus live state."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import DOMAIN, SIGNAL_UPDATE
from .device import category_title
from .engine import SkedHAEngine, _iso
from .model import flags_to_list, schedule_to_dict
from .timeline import Occurrence

WS_SUBSCRIBE = f"{DOMAIN}/subscribe"


def _occurrence(occ: Occurrence | None) -> dict[str, Any] | None:
    if occ is None:
        return None
    return {
        "group": occ.group_id,
        "slot_id": occ.slot_id,
        "start": _iso(occ.start),
        "end": _iso(occ.end),
    }


def snapshot(engine: SkedHAEngine) -> dict[str, Any]:
    """Everything the card shows: categories, schedules with slots, what runs now."""
    categories = []
    # In the order their first schedule appears (skedha.reorder sets it).
    for category in dict.fromkeys(s.category for s in engine.schedules.values()):
        winner = engine.winners.get(category)
        categories.append(
            {
                "id": category,
                "name": category_title(category),
                "flags": flags_to_list(engine.category_flags.get(category, ())),
                "active": winner.schedule_id if winner else None,
                "priority_logic": category not in engine.priority_off,
            }
        )
    schedules = []
    for key, schedule in engine.schedules.items():
        rt = engine.runtime.get(key)
        item = schedule_to_dict(schedule)
        item["entity_id"] = f"switch.{DOMAIN}_{schedule.entity_base}"
        item["active"] = _occurrence(rt.active) if rt else None
        item["next"] = _occurrence(rt.upcoming) if rt else None
        item["overridden"] = bool(rt and rt.overridden)
        schedules.append(item)
    return {"categories": categories, "schedules": schedules}


def _engine(hass: HomeAssistant) -> SkedHAEngine | None:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    return entries[0].runtime_data if entries else None


@websocket_api.websocket_command({vol.Required("type"): WS_SUBSCRIBE})
@callback
def ws_subscribe(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Send a snapshot now and again after every change or evaluation."""
    msg_id = msg["id"]
    last: list[dict[str, Any] | None] = [None]

    @callback
    def send() -> None:
        engine = _engine(hass)
        data = snapshot(engine) if engine else {"categories": [], "schedules": []}
        if data != last[0]:  # evaluations without changes send nothing
            last[0] = data
            connection.send_message(websocket_api.event_message(msg_id, data))

    connection.subscriptions[msg_id] = async_dispatcher_connect(hass, SIGNAL_UPDATE, send)
    connection.send_result(msg_id)
    send()


@callback
def async_setup_websocket(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_subscribe)
