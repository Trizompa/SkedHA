"""Integration tests: entities, events, switch, edits, priorities, restart, services."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import voluptuous as vol
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.skedha.const import DOMAIN

from .common import async_fire_time_changed

LONDON = ZoneInfo("Europe/London")


def t(day: int, hh: int, mm: int = 0, month: int = 1) -> datetime:
    return datetime(2027, month, day, hh, mm, tzinfo=LONDON)


async def call(hass: HomeAssistant, service: str, response: bool = False, **data):
    return await hass.services.async_call(
        DOMAIN, service, data, blocking=True, return_response=response
    )


async def goto(hass: HomeAssistant, freezer: FrozenDateTimeFactory, moment: datetime) -> None:
    freezer.move_to(moment)
    async_fire_time_changed(hass, moment)
    await hass.async_block_till_done()


async def make_main(hass: HomeAssistant, *slots, days=("mon", "tue", "wed", "thu", "fri"), **extra):
    await call(hass, "create_schedule", name="Main", category="heating", flags=["comfort"], **extra)
    await call(hass, "add_group", schedule="main", name="Working Days", days=list(days))
    for start, end, *flags in slots:
        await call(
            hass,
            "add_slot",
            schedule="main",
            group="working_days",
            start=start,
            end=end,
            flags=flags,
        )


def kinds(events):
    return [(e[0].removeprefix("skedha_"), e[1].get("reason", e[1].get("to"))) for e in events]


# --------------------------------------------------------------------------- basics


async def test_event_entity_disabled_by_default(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass)
    entry = er.async_get(hass).async_get("event.skedha_heating_main")
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get("event.skedha_heating_main") is None


@pytest.mark.usefixtures("event_entities_enabled")
async def test_event_entity_follows_rename(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass, ("06:30", "07:00"))
    await goto(hass, freezer, t(4, 6, 30))
    before = hass.states.get("event.skedha_heating_main")

    await call(hass, "edit_schedule", schedule="main", name="1 - Main")
    await hass.async_block_till_done()
    after = hass.states.get("event.skedha_heating_main")
    assert after.attributes["friendly_name"] == "Heating 1 - Main slot events"
    assert after.state == before.state  # no new event
    assert after.attributes["event_type"] == "slot_start"


@pytest.mark.usefixtures("event_entities_enabled")
async def test_entities_and_ids(hass, setup, freezer):
    freezer.move_to(t(4, 5))  # Monday 05:00
    await setup()
    await make_main(hass, ("06:30", "07:00", "comfort"))

    assert hass.states.get("switch.skedha_heating_main").state == "on"
    assert hass.states.get("binary_sensor.skedha_heating_main_slot").state == "off"
    assert hass.states.get("event.skedha_heating_main") is not None
    assert hass.states.get("sensor.skedha_heating_active").state == "none"
    attrs = hass.states.get("binary_sensor.skedha_heating_main_slot").attributes
    assert attrs["next_start"] == t(4, 6, 30).isoformat()
    assert attrs["next_flags"] == {"comfort": True}
    assert attrs["flags"] is None
    names = {
        e: hass.states.get(e).attributes["friendly_name"]
        for e in (
            "switch.skedha_heating_main",
            "binary_sensor.skedha_heating_main_slot",
            "event.skedha_heating_main",
            "sensor.skedha_heating_active",
        )
    }
    assert names == {
        "switch.skedha_heating_main": "Heating Main",
        "binary_sensor.skedha_heating_main_slot": "Heating Main slot",
        "event.skedha_heating_main": "Heating Main slot events",
        "sensor.skedha_heating_active": "Heating Active schedule",
    }


@pytest.mark.usefixtures("event_entities_enabled")
async def test_slot_start_and_end(hass, setup, freezer, events):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass, ("06:30", "07:00", "comfort"))

    await goto(hass, freezer, t(4, 6, 30))
    state = hass.states.get("binary_sensor.skedha_heating_main_slot")
    assert state.state == "on"
    assert state.attributes["flags"] == {"comfort": True}
    assert state.attributes["slot_end"] == t(4, 7).isoformat()
    assert hass.states.get("sensor.skedha_heating_active").state == "main"
    ev = hass.states.get("event.skedha_heating_main")
    assert ev.attributes["event_type"] == "slot_start"

    await goto(hass, freezer, t(4, 7))
    assert hass.states.get("binary_sensor.skedha_heating_main_slot").state == "off"
    assert kinds(events) == [
        ("slot_start", "time"),
        ("active_changed", "main"),
        ("slot_end", "time"),
        ("active_changed", "none"),
    ]
    start = events[0][1]
    assert start["start"] == t(4, 6, 30).isoformat()
    assert start["flags"] == {"comfort": True}
    assert start["overridden"] is False
    assert "fired_at" in start
    attrs = hass.states.get("binary_sensor.skedha_heating_main_slot").attributes
    assert attrs["last_start"] == t(4, 6, 30).isoformat()
    assert attrs["last_end"] == t(4, 7).isoformat()


async def test_adjacent_slots_end_then_start_and_stay_on(hass, setup, freezer, events):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass, ("06:00", "07:00"), ("07:00", "08:00", "comfort"))
    await goto(hass, freezer, t(4, 6))
    events.clear()
    states = []
    hass.bus.async_listen(
        "state_changed",
        lambda e: (
            states.append(e.data["new_state"].state)
            if e.data["entity_id"] == "binary_sensor.skedha_heating_main_slot"
            else None
        ),
    )
    await goto(hass, freezer, t(4, 7))
    assert [k for k, _ in kinds(events)] == ["slot_end", "slot_start", "active_changed"]
    assert "off" not in states
    assert hass.states.get("binary_sensor.skedha_heating_main_slot").attributes["flags"] == {
        "comfort": True
    }


async def test_crossing_midnight(hass, setup, freezer, events):
    freezer.move_to(t(8, 22))  # Friday
    await setup()
    await make_main(hass, ("23:00", "01:00"), days=("fri",))
    await goto(hass, freezer, t(8, 23))
    await goto(hass, freezer, t(9, 0, 30))
    assert hass.states.get("binary_sensor.skedha_heating_main_slot").state == "on"
    await goto(hass, freezer, t(9, 1))
    assert hass.states.get("binary_sensor.skedha_heating_main_slot").state == "off"
    assert [k for k, _ in kinds(events) if k != "active_changed"] == ["slot_start", "slot_end"]


# --------------------------------------------------------------------------- switch (A, B)


async def test_switch_off_and_on_mid_slot(hass, setup, freezer, events):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass, ("06:00", "08:00"))
    await goto(hass, freezer, t(4, 6))
    events.clear()

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.skedha_heating_main"}, blocking=True
    )
    assert hass.states.get("binary_sensor.skedha_heating_main_slot").state == "off"
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.skedha_heating_main"}, blocking=True
    )
    assert hass.states.get("binary_sensor.skedha_heating_main_slot").state == "on"
    assert [x for x in kinds(events) if x[0] != "active_changed"] == [
        ("slot_end", "disabled"),
        ("slot_start", "enabled"),
    ]


# --------------------------------------------------------------------------- edits (§4.4, D)


async def test_edit_running_slot_keeps_original_end(hass, setup, freezer, events):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass, ("06:00", "07:00"))
    await goto(hass, freezer, t(4, 6, 30))
    await call(
        hass, "edit_slot", schedule="main", group="working_days", slot_start="06:00", end="09:00"
    )
    assert (
        hass.states.get("binary_sensor.skedha_heating_main_slot").attributes["slot_end"]
        == t(4, 7).isoformat()
    )
    await goto(hass, freezer, t(4, 7))
    assert hass.states.get("binary_sensor.skedha_heating_main_slot").state == "off"
    # Tomorrow the new end applies.
    await goto(hass, freezer, t(5, 6))
    assert (
        hass.states.get("binary_sensor.skedha_heating_main_slot").attributes["slot_end"]
        == t(5, 9).isoformat()
    )


async def test_set_slots_with_same_start_does_not_end_running_slot(hass, setup, freezer, events):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass, ("06:00", "07:00"))
    await goto(hass, freezer, t(4, 6, 30))
    events.clear()
    await call(
        hass,
        "set_slots",
        schedule="main",
        group="working_days",
        slots=[{"start": "06:00", "end": "06:45"}, {"start": "20:00", "end": "21:00"}],
    )
    assert events == []
    assert hass.states.get("binary_sensor.skedha_heating_main_slot").state == "on"


async def test_remove_running_slot_ends_it(hass, setup, freezer, events):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass, ("06:00", "07:00"))
    await goto(hass, freezer, t(4, 6, 30))
    events.clear()
    await call(hass, "remove_slot", schedule="main", group="working_days", slot_start="06:00")
    assert hass.states.get("binary_sensor.skedha_heating_main_slot").state == "off"
    assert kinds(events)[0] == ("slot_end", "removed")


async def test_new_slot_containing_now_waits_for_next_turn(hass, setup, freezer, events):
    freezer.move_to(t(4, 6, 30))
    await setup()
    await make_main(hass, ("06:00", "07:00"))
    assert hass.states.get("binary_sensor.skedha_heating_main_slot").state == "off"
    await goto(hass, freezer, t(4, 6, 45))
    assert hass.states.get("binary_sensor.skedha_heating_main_slot").state == "off"
    await goto(hass, freezer, t(5, 6))
    assert hass.states.get("binary_sensor.skedha_heating_main_slot").state == "on"
    assert kinds(events)[0] == ("slot_start", "time")


# --------------------------------------------------------------------------- priorities (§5bis)


async def test_nested_higher_priority_and_resume(hass, setup, freezer, events):
    freezer.move_to(t(4, 5))
    await setup()
    await call(hass, "create_schedule", name="Low", category="heating", priority=4)
    await call(hass, "add_group", schedule="low", name="All", days=["mon"])
    await call(hass, "add_slot", schedule="low", group="all", start="06:00", end="08:00")
    await make_main(hass, ("06:30", "07:00", "comfort"), priority=2)

    await goto(hass, freezer, t(4, 6))
    assert hass.states.get("sensor.skedha_heating_active").state == "low"
    await goto(hass, freezer, t(4, 6, 30))
    sensor = hass.states.get("sensor.skedha_heating_active")
    assert sensor.state == "main"
    assert sensor.attributes["flags"] == {"comfort": True}
    assert sensor.attributes["candidates"] == ["main", "low"]
    assert hass.states.get("binary_sensor.skedha_heating_low_slot").attributes["overridden"] is True
    await goto(hass, freezer, t(4, 7))
    assert hass.states.get("sensor.skedha_heating_active").state == "low"
    await goto(hass, freezer, t(4, 8))
    assert hass.states.get("sensor.skedha_heating_active").state == "none"

    changes = [d for k, d in events if k == "skedha_active_changed"]
    assert [(d["from"], d["to"], d["resumed"]) for d in changes] == [
        ("none", "low", False),
        ("low", "main", False),
        ("main", "low", True),
        ("low", "none", False),
    ]
    low_slot = [d for k, d in events if k != "skedha_active_changed" and d["schedule"] == "low"]
    assert [d["start"] for d in low_slot] == [t(4, 6).isoformat()] * 2  # not split


async def test_same_priority_overlap_rejected(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass, ("06:00", "08:00"))
    await call(hass, "create_schedule", name="Other", category="heating")
    await call(hass, "add_group", schedule="other", name="G", days=["mon"])
    with pytest.raises(ServiceValidationError, match="no priority"):
        await call(hass, "add_slot", schedule="other", group="g", start="07:00", end="07:30")
    # A different category is independent.
    await call(hass, "create_schedule", name="Other", category="lighting")
    await call(hass, "add_group", schedule="other", category="lighting", name="G", days=["mon"])
    await call(
        hass,
        "add_slot",
        schedule="other",
        category="lighting",
        group="g",
        start="07:00",
        end="07:30",
    )
    assert hass.states.get("sensor.skedha_lighting_active") is not None


async def test_priority_range(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass)
    for bad in (0, 6):
        with pytest.raises(vol.Invalid):
            await call(hass, "edit_schedule", schedule="main", priority=bad)
    await call(hass, "edit_schedule", schedule="main", priority=1)
    assert hass.states.get("switch.skedha_heating_main").attributes["priority"] == 1
    await call(hass, "edit_schedule", schedule="main", priority="3")  # as the UI sends it
    assert hass.states.get("switch.skedha_heating_main").attributes["priority"] == 3
    await call(hass, "edit_schedule", schedule="main", priority="none")
    assert "priority" not in hass.states.get("switch.skedha_heating_main").attributes


async def test_no_priority_comes_last(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await call(hass, "create_schedule", name="Fallback", category="heating")
    await call(hass, "add_group", schedule="fallback", name="All", days=["mon"])
    await call(hass, "add_slot", schedule="fallback", group="all", start="06:00", end="08:00")
    await make_main(hass, ("06:30", "07:00"), priority=5)
    await goto(hass, freezer, t(4, 6, 30))
    sensor = hass.states.get("sensor.skedha_heating_active")
    assert sensor.state == "main"
    assert sensor.attributes["candidates"] == ["main", "fallback"]


async def test_same_id_in_two_categories(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass)
    await call(hass, "create_schedule", name="Main", category="irrigation")
    await hass.async_block_till_done()
    assert hass.states.get("switch.skedha_heating_main") is not None
    assert hass.states.get("switch.skedha_irrigation_main") is not None
    # The id alone is ambiguous now; with the category it is not.
    with pytest.raises(ServiceValidationError, match="several categories"):
        await call(hass, "edit_schedule", schedule="main", priority=5)
    await call(hass, "edit_schedule", schedule="main", category="irrigation", priority=5)
    assert hass.states.get("switch.skedha_irrigation_main").attributes["priority"] == 5
    assert "priority" not in hass.states.get("switch.skedha_heating_main").attributes
    # The category is fixed: naming another one only looks the schedule up there.
    with pytest.raises(ServiceValidationError, match="in category 'lighting'"):
        await call(hass, "edit_schedule", schedule="main", category="lighting", name="X")
    # Two schedules must not end up with the same entity ids.
    await call(hass, "create_schedule", name="B", id="b_c", category="a")
    with pytest.raises(ServiceValidationError, match="same entity ids"):
        await call(hass, "create_schedule", name="C", id="c", category="a_b")


async def test_category_sensor_removed_when_unused(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await call(hass, "create_schedule", name="Lights", category="lighting")
    await call(hass, "create_schedule", name="Lawn", category="garden")
    assert hass.states.get("sensor.skedha_lighting_active") is not None
    await call(hass, "delete_schedule", schedule="lights")
    await hass.async_block_till_done()
    assert hass.states.get("sensor.skedha_lighting_active") is None
    assert hass.states.get("sensor.skedha_garden_active") is not None


# --------------------------------------------------------------------------- restart (E)


def category_devices(hass, entry_id):
    """{device name: sorted entity ids} for the entry."""
    dev_reg, ent_reg = dr.async_get(hass), er.async_get(hass)
    return {
        d.name: sorted(
            e.entity_id
            for e in er.async_entries_for_device(ent_reg, d.id, include_disabled_entities=True)
        )
        for d in dr.async_entries_for_config_entry(dev_reg, entry_id)
    }


async def test_one_device_per_category(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    entry = await setup()
    await make_main(hass)
    await call(hass, "create_schedule", name="Lights", category="garden_lights")
    await hass.async_block_till_done()
    heating = [
        "binary_sensor.skedha_heating_main_slot",
        "event.skedha_heating_main",
        "sensor.skedha_heating_active",
        "sensor.skedha_heating_slot",
        "switch.skedha_heating_main",
    ]
    lights = [
        "binary_sensor.skedha_garden_lights_lights_slot",
        "event.skedha_garden_lights_lights",
        "sensor.skedha_garden_lights_active",
        "sensor.skedha_garden_lights_slot",
        "switch.skedha_garden_lights_lights",
    ]
    assert category_devices(hass, entry.entry_id) == {"Heating": heating, "Garden Lights": lights}
    device = dr.async_get(hass).async_get_device_by_identifier(
        ("skedha", "category-heating"), entry.entry_id
    )
    assert (device.manufacturer, device.model, device.entry_type) == (
        "Trizompa",
        "SkedHA",
        dr.DeviceEntryType.SERVICE,
    )

    assert (
        hass.states.get("switch.skedha_garden_lights_lights").attributes["friendly_name"]
        == "Garden Lights Lights"
    )

    # Deleting the last schedule of a category removes its device.
    await call(hass, "delete_schedule", schedule="lights")
    await hass.async_block_till_done()
    assert category_devices(hass, entry.entry_id) == {"Heating": heating}


async def test_restart_mid_slot_has_no_events(hass, setup, freezer, events):
    freezer.move_to(t(4, 5))
    entry = await setup()
    await make_main(hass, ("06:00", "07:00"))
    await goto(hass, freezer, t(4, 6, 30))
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    events.clear()
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.skedha_heating_main_slot").state == "on"
    assert events == []
    await goto(hass, freezer, t(4, 7))
    assert kinds(events)[0] == ("slot_end", "time")


# --------------------------------------------------------------------------- services


async def test_delete_and_rename(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass)
    await call(hass, "edit_schedule", schedule="main", name="Main heating")
    await hass.async_block_till_done()
    assert (
        hass.states.get("switch.skedha_heating_main").attributes["friendly_name"]
        == "Heating Main heating"
    )
    await call(hass, "delete_schedule", schedule="main")
    await hass.async_block_till_done()
    assert hass.states.get("switch.skedha_heating_main") is None
    assert er.async_get(hass).async_get("binary_sensor.skedha_heating_main_slot") is None


async def test_validation_errors(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass, ("06:00", "07:00"))
    with pytest.raises(ServiceValidationError, match="overlaps"):
        await call(
            hass, "add_slot", schedule="main", group="working_days", start="06:30", end="08:00"
        )
    with pytest.raises(ServiceValidationError, match="does not declare"):
        await call(
            hass,
            "add_slot",
            schedule="main",
            group="working_days",
            start="09:00",
            end="10:00",
            flags=["boost"],
        )
    with pytest.raises(ServiceValidationError, match="does not exist"):
        await call(hass, "add_group", schedule="nope", name="X")
    with pytest.raises(ServiceValidationError, match="already exists"):
        await call(hass, "create_schedule", name="Main", category="heating")


async def test_export_import_round_trip(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass, ("06:30", "07:00", "comfort"), ("sunset-00:15", "23:00"))
    exported = await call(hass, "export", response=True)
    await call(hass, "delete_schedule", schedule="main")
    await call(hass, "import", data=exported)
    again = await call(hass, "export", response=True)
    assert again == exported


async def test_import_csv_file_and_path_checks(hass, setup, freezer, tmp_path: Path):
    freezer.move_to(t(4, 5))
    await setup()
    hass.config.config_dir = str(tmp_path)
    (tmp_path / "main.csv").write_text(
        "schedule,group,days,start,end,flags\n"
        "main,working_days,mon tue wed thu fri,06:30,07:00,comfort\n"
        "main,weekend,sat sun,,,\n"
    )
    await call(hass, "import", path="main.csv")
    exported = await call(hass, "export", response=True, schedule="main")
    groups = exported["schedules"][0]["groups"]
    assert [g["id"] for g in groups] == ["working_days", "weekend"]
    assert groups[0]["slots"] == [{"start": "06:30", "end": "07:00", "flags": ["comfort"]}]
    assert groups[1]["slots"] == []
    with pytest.raises(ServiceValidationError, match="inside"):
        await call(hass, "import", path="../outside.csv")


async def test_import_csv_with_category_column(hass, setup, freezer, tmp_path: Path):
    freezer.move_to(t(4, 5))
    await setup()
    hass.config.config_dir = str(tmp_path)
    (tmp_path / "two.csv").write_text(
        "category,schedule,group,days,start,end,flags\n"
        "heating,main,working_days,mon tue wed thu fri,06:30,07:00,\n"
        "irrigation,main,every_day,mon tue wed thu fri sat sun,05:00,05:20,\n"
    )
    await call(hass, "import", path="two.csv")
    await hass.async_block_till_done()
    assert hass.states.get("switch.skedha_heating_main") is not None
    assert hass.states.get("switch.skedha_irrigation_main") is not None
    exported = await call(hass, "export", response=True, category="irrigation")
    assert [(s["category"], s["id"]) for s in exported["schedules"]] == [("irrigation", "main")]


async def test_import_merge_adds_slots(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass, ("06:30", "07:00"))
    await call(
        hass,
        "import",
        mode="merge",
        data={
            "id": "main",
            "groups": [{"id": "working_days", "slots": [{"start": "18:00", "end": "18:30"}]}],
        },
    )
    exported = await call(hass, "export", response=True, schedule="main")
    assert [s["start"] for s in exported["schedules"][0]["groups"][0]["slots"]] == [
        "06:30",
        "18:00",
    ]


async def test_sun_slot_moves_with_the_season(hass, setup, freezer):
    freezer.move_to(t(4, 12))
    await setup()
    await make_main(
        hass, ("sunset", "23:00"), days=("mon", "tue", "wed", "thu", "fri", "sat", "sun")
    )
    winter = hass.states.get("binary_sensor.skedha_heating_main_slot").attributes["next_start"]
    freezer.move_to(t(21, 12, month=6))
    async_fire_time_changed(hass, t(21, 12, month=6))
    await call(hass, "edit_schedule", schedule="main", name="Main")  # re-evaluate
    await hass.async_block_till_done()
    summer = hass.states.get("binary_sensor.skedha_heating_main_slot").attributes["next_start"]
    assert winter.startswith("2027-01-04T16") and summer.startswith("2027-06-21T21")


async def test_only_one_instance(hass, setup):
    await setup()
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] == "abort"
    assert result["reason"] == "single_instance_allowed"
