"""0.0.4: flags shared by the category, whole-group saves, category services, card API."""

from __future__ import annotations

from pathlib import Path

import pytest
from homeassistant.exceptions import ServiceValidationError

from custom_components.skedha.const import CARD_FILE, DOMAIN, STORAGE_KEY
from custom_components.skedha.websocket import snapshot

from .test_init import call, goto, make_main, t


def engine_of(hass):
    return hass.config_entries.async_loaded_entries(DOMAIN)[0].runtime_data


def flags_of(hass, schedule):
    return (
        hass.config_entries.async_loaded_entries(DOMAIN)[0]
        .runtime_data.schedule(schedule, "heating")
        .flags
    )


async def test_old_storage_gets_category_flags(hass, setup, freezer, hass_storage):
    """Before 0.0.4 flags lived on schedules: their union becomes the category's."""
    freezer.move_to(t(4, 5))
    hass_storage[STORAGE_KEY] = {
        "version": 1,
        "minor_version": 1,
        "key": STORAGE_KEY,
        "data": {
            "schedules": [
                {
                    "id": "main",
                    "name": "Main",
                    "category": "heating",
                    "flags": [{"id": "comfort", "name": "Comfort"}],
                    "groups": [
                        {
                            "id": "all",
                            "name": "All",
                            "days": ["mon"],
                            "slots": [{"start": "06:00", "end": "07:00", "flags": ["comfort"]}],
                        }
                    ],
                },
                {"id": "away", "name": "Away", "category": "heating", "flags": ["eco"]},
                {"id": "garden", "name": "Garden", "category": "water"},
            ],
            "runtime": {},
        },
    }
    await setup()
    engine = engine_of(hass)
    assert [f.id for f in engine.category_flags["heating"]] == ["comfort", "eco"]
    assert engine.category_flags["water"] == ()
    assert [f.id for f in flags_of(hass, "away")] == ["comfort", "eco"]
    assert engine._data_to_save()["categories"]["heating"]["flags"] == [
        {"id": "comfort", "name": "Comfort"},
        {"id": "eco", "name": "eco"},
    ]


async def test_new_schedule_shares_category_flags(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass)
    await call(hass, "create_schedule", name="Away", category="heating")
    assert [f.id for f in flags_of(hass, "away")] == ["comfort"]
    # A new flag brought by a schedule is added to the whole category.
    await call(hass, "create_schedule", name="Night", category="heating", flags=["boost"])
    assert [f.id for f in flags_of(hass, "main")] == ["comfort", "boost"]


async def test_edit_category_labels_and_removal(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass, ("06:00", "07:00", "comfort"))
    await call(hass, "create_schedule", name="Away", category="heating")
    await call(
        hass,
        "edit_category",
        category="heating",
        flags=[{"id": "comfort", "name": "Comfort", "off_name": "Standard"}],
    )
    for schedule in ("main", "away"):
        assert flags_of(hass, schedule)[0].off_name == "Standard"
    export = await call(hass, "export", response=True, schedule="main")
    assert export["schedules"][0]["flags"] == [
        {"id": "comfort", "name": "Comfort", "off_name": "Standard"}
    ]

    # An id alone keeps the labels.
    await call(hass, "edit_category", category="heating", flags=["comfort"])
    assert flags_of(hass, "main")[0].off_name == "Standard"

    await call(hass, "edit_category", category="heating", flags=[])
    schedule = engine_of(hass).schedule("main", "heating")
    assert schedule.flags == ()
    assert schedule.groups[0].slots[0].flags == ()

    with pytest.raises(ServiceValidationError, match="does not exist"):
        await call(hass, "edit_category", category="nope", flags=[])


async def test_edit_schedule_flags_change_the_category(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass, ("06:00", "07:00", "comfort"))
    await call(hass, "create_schedule", name="Away", category="heating")
    await call(hass, "edit_schedule", schedule="away", flags=["comfort", "eco"])
    assert [f.id for f in flags_of(hass, "main")] == ["comfort", "eco"]


async def test_flag_label_change_does_not_touch_running_slot(hass, setup, freezer, events):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass, ("06:00", "07:00", "comfort"))
    await goto(hass, freezer, t(4, 6, 30))
    events.clear()
    await call(
        hass,
        "edit_category",
        category="heating",
        flags=[{"id": "comfort", "name": "Warm", "off_name": "Normal"}],
    )
    assert events == []
    assert hass.states.get("binary_sensor.skedha_heating_main_slot").state == "on"


async def test_delete_category(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass)
    await call(hass, "create_schedule", name="Away", category="heating")
    await call(hass, "create_schedule", name="Garden", category="water")
    await call(hass, "delete_category", category="heating")
    await hass.async_block_till_done()
    engine = engine_of(hass)
    assert {s.category for s in engine.schedules.values()} == {"water"}
    assert "heating" not in engine.category_flags
    assert hass.states.get("switch.skedha_heating_main") is None


async def test_set_groups_replaces_all_and_keeps_running_slot(hass, setup, freezer, events):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass, ("06:00", "07:00"))
    await goto(hass, freezer, t(4, 6, 30))
    events.clear()
    result = await call(
        hass,
        "set_groups",
        response=True,
        schedule="main",
        groups=[
            {
                "id": "working_days",
                "name": "Weekdays",
                "days": ["mon", "tue", "wed", "thu", "fri"],
                "slots": [
                    {"start": "06:00", "end": "06:45", "flags": ["comfort"]},
                    {"start": "20:00", "end": "21:00"},
                ],
            },
            {"name": "Weekend", "days": ["sat", "sun"], "slots": []},
        ],
    )
    assert events == []
    assert hass.states.get("binary_sensor.skedha_heating_main_slot").state == "on"
    schedule = engine_of(hass).schedule("main", "heating")
    assert [(g.id, g.name) for g in schedule.groups] == [
        ("working_days", "Weekdays"),
        ("weekend", "Weekend"),
    ]
    assert [len(g["slot_ids"]) for g in result["groups"]] == [2, 0]

    with pytest.raises(ServiceValidationError, match="in group"):
        await call(
            hass,
            "set_groups",
            schedule="main",
            groups=[
                {"name": "A", "days": ["mon"], "slots": []},
                {"name": "B", "days": ["mon"], "slots": []},
            ],
        )


async def test_snapshot_for_the_card(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass, ("06:00", "07:00", "comfort"))
    await goto(hass, freezer, t(4, 6, 30))
    data = snapshot(engine_of(hass))
    assert data["categories"] == [
        {
            "id": "heating",
            "name": "Heating",
            "flags": [{"id": "comfort", "name": "comfort"}],
            "active": "main",
            "priority_logic": True,
        }
    ]
    main = data["schedules"][0]
    assert main["entity_id"] == "switch.skedha_heating_main"
    assert main["active"]["group"] == "working_days"
    assert main["next"]["start"].startswith("2027-01-05T06:00")
    assert main["groups"][0]["slots"][0]["flags"] == ["comfort"]


async def test_websocket_subscription(hass, setup, freezer, hass_ws_client):
    client = await hass_ws_client(hass)  # before moving the clock: the token must be valid
    freezer.move_to(t(4, 5))
    await setup()
    await make_main(hass)
    await client.send_json({"id": 1, "type": "skedha/subscribe"})
    assert (await client.receive_json())["success"]
    first = await client.receive_json()
    assert [s["id"] for s in first["event"]["schedules"]] == ["main"]
    await call(hass, "create_schedule", name="Away", category="heating")
    update = await client.receive_json()
    assert [s["id"] for s in update["event"]["schedules"]] == ["main", "away"]


def test_card_file_is_shipped():
    card = Path(__file__).parents[1] / "custom_components" / DOMAIN / CARD_FILE
    text = card.read_text(encoding="utf-8")
    assert 'customElements.define("skedha-card"' in text


async def test_create_schedule_can_start_off(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await call(hass, "create_schedule", name="Night", category="heating", enabled=False)
    assert hass.states.get("switch.skedha_heating_night").state == "off"


async def test_reorder_schedules_and_categories(hass, setup, freezer):
    freezer.move_to(t(4, 5))
    await setup()
    await call(hass, "create_schedule", name="Main", category="heating", priority="1")
    await call(hass, "create_schedule", name="Garden", category="water")
    await call(hass, "create_schedule", name="Away", category="heating", priority="1")

    def order():
        data = snapshot(engine_of(hass))
        return [c["id"] for c in data["categories"]], [
            f"{s['category']}.{s['id']}" for s in data["schedules"]
        ]

    assert order() == (["heating", "water"], ["heating.main", "water.garden", "heating.away"])
    await call(hass, "reorder", category="heating", order=["away"])
    assert order()[1] == ["heating.away", "water.garden", "heating.main"]
    await call(hass, "reorder", order=["water"])
    assert order() == (["water", "heating"], ["water.garden", "heating.away", "heating.main"])
    # Only visual: the same winner whatever the order.
    assert engine_of(hass).schedule("main", "heating").priority == 1

    await hass.config_entries.async_reload(engine_of(hass).entry_id)
    await hass.async_block_till_done()
    assert order() == (["water", "heating"], ["water.garden", "heating.away", "heating.main"])

    with pytest.raises(ServiceValidationError):
        await call(hass, "reorder", category="heating", order=["nope"])
    with pytest.raises(ServiceValidationError):
        await call(hass, "reorder", order=["nope"])


def test_card_css_has_no_bare_now_rule():
    """`.slot.now` marks the running slot row: a bare `.now` rule would restyle that row."""
    import re

    src = (Path(__file__).parents[1] / "custom_components" / DOMAIN / CARD_FILE).read_text()
    assert not re.search(r"(^|[\s,}])\.now\b", src)
