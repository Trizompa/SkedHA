"""Categories with priority logic disabled: schedules run on their own."""

from __future__ import annotations

import pytest
from homeassistant.exceptions import ServiceValidationError

from custom_components.skedha.const import STORAGE_KEY
from custom_components.skedha.websocket import snapshot

from .test_card_api import engine_of
from .test_init import call, goto, t


async def _lights(hass, *, overlap=True):
    for name, start, end in (("Garden", "15:30", "23:00"), ("Porch", "15:00", "16:00")):
        await call(hass, "create_schedule", name=name, category="lighting")
        await call(
            hass, "add_group", schedule=name.lower(), category="lighting", name="All", days=["mon"]
        )
        if name == "Porch" and not overlap:
            start, end = "23:00", "23:30"
        await call(
            hass,
            "add_slot",
            schedule=name.lower(),
            category="lighting",
            group="all",
            start=start,
            end=end,
        )


async def test_overlap_refused_with_priority_logic(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    with pytest.raises(ServiceValidationError):
        await _lights(hass)


async def test_disabled_allows_overlaps_and_has_no_winner(hass, setup, freezer, events):
    freezer.move_to(t(4, 5))
    await setup()
    await _lights(hass, overlap=False)
    await call(hass, "edit_category", category="lighting", priority_logic=False)
    await hass.async_block_till_done()
    # Category sensors go away: there is no winner.
    assert hass.states.get("sensor.skedha_lighting_active") is None
    assert hass.states.get("sensor.skedha_lighting_slot") is None

    # Now an overlapping slot is accepted.
    await call(
        hass,
        "add_slot",
        schedule="porch",
        category="lighting",
        group="all",
        start="15:00",
        end="16:00",
    )
    await goto(hass, freezer, t(4, 15, 45))
    for sid in ("garden", "porch"):
        state = hass.states.get(f"binary_sensor.skedha_lighting_{sid}_slot")
        assert state.state == "on"
        assert state.attributes["overridden"] is False
    assert not [d for k, d in events if k == "skedha_active_changed"]
    snap = next(c for c in snapshot(engine_of(hass))["categories"] if c["id"] == "lighting")
    assert snap["priority_logic"] is False and snap["active"] is None


async def test_enable_refused_while_overlapping_then_allowed(hass, setup, freezer, hass_storage):
    freezer.move_to(t(4, 5))
    await setup()
    await _lights(hass, overlap=False)
    await call(hass, "edit_category", category="lighting", priority_logic=False)
    await call(
        hass,
        "add_slot",
        schedule="porch",
        category="lighting",
        group="all",
        start="15:00",
        end="16:00",
    )

    with pytest.raises(ServiceValidationError):
        await call(hass, "edit_category", category="lighting", priority_logic=True)
    assert "lighting" in engine_of(hass).priority_off

    await call(hass, "edit_schedule", schedule="porch", category="lighting", priority=1)
    await call(hass, "edit_category", category="lighting", priority_logic=True)
    await hass.async_block_till_done()
    assert "lighting" not in engine_of(hass).priority_off
    assert hass.states.get("sensor.skedha_lighting_active") is not None
    assert hass.states.get("sensor.skedha_lighting_slot") is not None


async def test_setting_is_saved_and_flags_kept(hass, setup, freezer, hass_storage):
    freezer.move_to(t(4, 5))
    await setup()
    await call(hass, "create_schedule", name="Garden", category="lighting", flags=["bright"])
    await call(hass, "edit_category", category="lighting", priority_logic=False)
    await hass.async_block_till_done()
    engine = engine_of(hass)
    assert [f.id for f in engine.category_flags["lighting"]] == ["bright"]  # flags untouched
    await hass.config_entries.async_reload(engine.entry_id)
    await hass.async_block_till_done()
    assert "lighting" in engine_of(hass).priority_off
    stored = hass_storage[STORAGE_KEY]["data"]["categories"]["lighting"]
    assert stored["priority_logic"] is False

    # Deleting the category forgets the setting.
    await call(hass, "delete_category", category="lighting")
    await call(hass, "create_schedule", name="Garden", category="lighting")
    assert "lighting" not in engine_of(hass).priority_off
