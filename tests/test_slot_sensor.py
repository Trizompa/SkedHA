"""sensor.skedha_<category>_slot: start of the winning slot as a state."""

from __future__ import annotations

from homeassistant.util import dt as dt_util

from .test_card_api import engine_of
from .test_init import call, goto, make_main, t

SLOT = "sensor.skedha_heating_slot"


def start_of(hass) -> str:
    return hass.states.get(SLOT).state


def iso(moment) -> str:
    return dt_util.as_utc(moment).isoformat()


async def test_adjacent_slots_change_state_and_end_is_unknown(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass, ("06:00", "06:30"), ("06:30", "07:00", "comfort"))

    state = hass.states.get(SLOT)
    assert state.state == "unknown"
    assert state.attributes["device_class"] == "timestamp"
    assert state.attributes["friendly_name"] == "Heating Slot"
    assert state.attributes["schedule"] is None

    await goto(hass, freezer, t(4, 6))
    state = hass.states.get(SLOT)
    assert state.state == iso(t(4, 6))
    assert state.attributes["schedule"] == "main"
    assert state.attributes["slot_end"] == t(4, 6, 30).isoformat()
    assert state.attributes["flags"] == {"comfort": False}
    assert state.attributes["group"] == "working_days"

    # Adjacent slot of the same schedule: the binary sensor stays on, this changes.
    await goto(hass, freezer, t(4, 6, 30))
    assert hass.states.get("binary_sensor.skedha_heating_main_slot").state == "on"
    assert start_of(hass) == iso(t(4, 6, 30))
    assert hass.states.get(SLOT).attributes["flags"] == {"comfort": True}

    await goto(hass, freezer, t(4, 7))
    assert start_of(hass) == "unknown"
    assert hass.states.get(SLOT).attributes["slot_end"] is None


async def test_priority_override_and_resume(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await call(hass, "create_schedule", name="Low", category="heating", priority=4)
    await call(hass, "add_group", schedule="low", name="All", days=["mon"])
    await call(hass, "add_slot", schedule="low", group="all", start="06:00", end="08:00")
    await make_main(hass, ("06:30", "07:00"), priority=2)

    seen = []
    for moment in (t(4, 6), t(4, 6, 30), t(4, 7), t(4, 8)):
        await goto(hass, freezer, moment)
        state = hass.states.get(SLOT)
        seen.append((state.attributes["schedule"], state.state))
    assert seen == [
        ("low", iso(t(4, 6))),
        ("main", iso(t(4, 6, 30))),
        ("low", iso(t(4, 6))),  # resumed: same start, different schedule from the last one
        (None, "unknown"),
    ]


async def test_same_value_after_reload(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass, ("06:00", "07:00"))
    await goto(hass, freezer, t(4, 6, 20))
    before = start_of(hass)
    await hass.config_entries.async_reload(engine_of(hass).entry_id)
    await hass.async_block_till_done()
    assert start_of(hass) == before == iso(t(4, 6))


async def test_removed_with_its_category(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass)
    await call(hass, "create_schedule", name="Garden", category="water")
    await hass.async_block_till_done()
    assert hass.states.get("sensor.skedha_water_slot") is not None
    await call(hass, "delete_category", category="heating")
    await hass.async_block_till_done()
    assert hass.states.get(SLOT) is None
    assert hass.states.get("sensor.skedha_heating_active") is None
    assert hass.states.get("sensor.skedha_water_slot") is not None
