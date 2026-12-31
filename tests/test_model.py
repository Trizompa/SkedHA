"""Tests for the data model and structural validation (no calendar involved)."""

from __future__ import annotations

import pytest

from custom_components.skedha.model import (
    ValidationError,
    parse_time,
    schedule_from_dict,
    schedule_to_dict,
    slugify,
)


def make(**overrides):
    data = {
        "name": "Main",
        "flags": [{"id": "comfort", "name": "Comfort"}],
        "groups": [
            {
                "name": "Working Days",
                "days": ["mon", "tue", "wed", "thu", "fri"],
                "slots": [
                    {"start": "06:30", "end": "07:00", "flags": ["comfort"]},
                    {"start": "18:00", "end": "18:30"},
                ],
            },
            {"name": "Weekend", "days": ["sat", "sun"], "slots": []},
        ],
    }
    data.update(overrides)
    return data


def code_of(data) -> str:
    with pytest.raises(ValidationError) as err:
        schedule_from_dict(data)
    return err.value.code


# --------------------------------------------------------------------------- times


@pytest.mark.parametrize(
    ("text", "is_end", "expected"),
    [
        ("06:30", False, "06:30"),
        ("6:05", False, "06:05"),
        ("06:30:00", False, "06:30"),
        ("00:00", False, "00:00"),
        ("23:59", True, "23:59"),
        ("24:00", True, "24:00"),
        ("00:00", True, "24:00"),
        ("sunrise", False, "sunrise"),
        ("SUNSET", False, "sunset"),
        ("sunset-00:15", False, "sunset-00:15"),
        ("sunrise+1:30", True, "sunrise+01:30"),
        ("sunset+06:00", True, "sunset+06:00"),
        ("sunset-00:00", False, "sunset"),
    ],
)
def test_parse_time_valid(text, is_end, expected):
    assert str(parse_time(text, is_end=is_end)) == expected


@pytest.mark.parametrize(
    ("text", "is_end", "code"),
    [
        ("24:00", False, "invalid_time"),
        ("25:00", True, "invalid_time"),
        ("12:60", False, "invalid_time"),
        ("06:30:15", False, "invalid_time"),
        ("noon", False, "invalid_time"),
        ("sunset+06:01", False, "invalid_offset"),
        ("sunrise-7:00", True, "invalid_offset"),
        (630, False, "invalid_time"),
    ],
)
def test_parse_time_invalid(text, is_end, code):
    with pytest.raises(ValidationError) as err:
        parse_time(text, is_end=is_end)
    assert err.value.code == code


def test_nominal_minutes_and_midnight_crossing():
    sched = schedule_from_dict(
        make(
            groups=[
                {
                    "name": "All",
                    "days": ["mon"],
                    "slots": [
                        {"start": "sunset", "end": "sunrise"},
                        {"start": "12:00", "end": "sunset"},
                    ],
                },
                {"name": "Tue", "days": ["tue"], "slots": [{"start": "22:00", "end": "02:00"}]},
                {"name": "Wed", "days": ["wed"], "slots": [{"start": "00:00", "end": "24:00"}]},
                {"name": "Thu", "days": ["thu"], "slots": [{"start": "18:00", "end": "sunset"}]},
            ]
        )
    )
    by_group = {g.id: g.slots for g in sched.groups}
    noon_to_sunset, sunset_to_sunrise = by_group["all"]
    assert sunset_to_sunrise.crosses_midnight
    assert not noon_to_sunset.crosses_midnight
    assert by_group["tue"][0].crosses_midnight
    assert not by_group["wed"][0].crosses_midnight
    # Equal nominal times (18:00 and sunset): same day; on winter days it simply does not exist.
    assert not by_group["thu"][0].crosses_midnight


# --------------------------------------------------------------------------- building


def test_defaults_and_ids():
    sched = schedule_from_dict(make())
    assert sched.id == "main"
    assert sched.enabled is True
    assert sched.category == "generic"
    assert sched.priority is None
    assert "priority" not in schedule_to_dict(sched)  # no priority: no key, not null
    assert [g.id for g in sched.groups] == ["working_days", "weekend"]
    ids = [s.id for _, s in sched.iter_slots()]
    assert len(ids) == len(set(ids)) == 2
    assert all(len(i) == 8 for i in ids)


def test_slugify():
    assert slugify("Garden Lights Evening") == "garden_lights_evening"
    assert slugify("  Main -- 2 ") == "main_2"


def test_days_and_slots_are_normalized():
    sched = schedule_from_dict(
        make(
            groups=[
                {
                    "name": "G",
                    "days": "fri, mon WED",
                    "slots": [
                        {"start": "18:00", "end": "19:00"},
                        {"start": "06:00", "end": "07:00"},
                    ],
                }
            ]
        )
    )
    group = sched.groups[0]
    assert group.days == ("mon", "wed", "fri")
    assert [str(s.start) for s in group.slots] == ["06:00", "18:00"]


def test_round_trip_keeps_ids_and_export_drops_them():
    sched = schedule_from_dict(make(category="heating", priority=1))
    stored = schedule_to_dict(sched)
    assert schedule_from_dict(stored) == sched

    exported = schedule_to_dict(sched, include_ids=False)
    assert all("id" not in slot for g in exported["groups"] for slot in g["slots"])
    again = schedule_to_dict(schedule_from_dict(exported), include_ids=False)
    assert again == exported
    assert exported["groups"][0]["slots"][0]["flags"] == ["comfort"]
    assert "flags" not in exported["groups"][0]["slots"][1]


def test_empty_schedule_and_empty_groups_allowed():
    sched = schedule_from_dict({"name": "Away"})
    assert sched.groups == ()
    sched = schedule_from_dict(make(groups=[{"name": "Weekend", "days": ["sat"], "slots": []}]))
    assert sched.groups[0].slots == ()


def test_flags_given_as_plain_ids_and_text():
    sched = schedule_from_dict(
        make(
            flags=["comfort", "boost"],
            groups=[
                {
                    "name": "G",
                    "days": ["mon"],
                    "slots": [{"start": "06:00", "end": "07:00", "flags": "boost comfort"}],
                }
            ],
        )
    )
    assert [f.name for f in sched.flags] == ["comfort", "boost"]
    assert sched.groups[0].slots[0].flags == ("comfort", "boost")  # declaration order


def test_one_minute_and_24_hour_slots():
    schedule_from_dict(
        make(groups=[{"name": "G", "days": ["mon"], "slots": [{"start": "06:00", "end": "06:01"}]}])
    )
    for end in ("24:00", "00:00"):
        schedule_from_dict(
            make(groups=[{"name": "G", "days": ["mon"], "slots": [{"start": "00:00", "end": end}]}])
        )


# --------------------------------------------------------------------------- structural errors


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"id": "Main"}, "invalid_id"),
        ({"id": "main__x"}, "invalid_id"),
        ({"category": "Heating"}, "invalid_id"),
        ({"name": ""}, "invalid_name"),
        ({"priority": "high"}, "invalid_priority"),
        ({"priority": True}, "invalid_priority"),
        ({"priority": 0}, "invalid_priority"),
        ({"priority": 6}, "invalid_priority"),
        ({"enabled": "yes"}, "invalid_structure"),
        ({"flags": ["comfort", "comfort"]}, "duplicate_flag"),
        ({"flags": ["Comfort"]}, "invalid_id"),
        ({"flags": []}, "unknown_flag"),
        ({"groups": "nope"}, "invalid_structure"),
        (
            {"groups": [{"name": "A", "days": ["mon"]}, {"name": "A", "days": ["tue"]}]},
            "duplicate_group",
        ),
        (
            {"groups": [{"name": "A", "days": ["mon"]}, {"name": "B", "days": ["mon"]}]},
            "day_in_two_groups",
        ),
        ({"groups": [{"name": "A", "days": ["monday"]}]}, "invalid_day"),
        (
            {"groups": [{"name": "A", "days": ["mon"], "slots": [{"start": "06:00"}]}]},
            "invalid_structure",
        ),
        (
            {
                "groups": [
                    {"name": "A", "days": ["mon"], "slots": [{"start": "6:00", "end": "06:00"}]}
                ]
            },
            "zero_length",
        ),
        (
            {
                "groups": [
                    {"name": "A", "days": ["mon"], "slots": [{"start": "sunset", "end": "sunset"}]}
                ]
            },
            "zero_length",
        ),
        (
            {
                "groups": [
                    {
                        "name": "A",
                        "days": ["mon"],
                        "slots": [
                            {"id": "abc", "start": "06:00", "end": "07:00"},
                            {"id": "abc", "start": "08:00", "end": "09:00"},
                        ],
                    }
                ]
            },
            "duplicate_slot_id",
        ),
    ],
)
def test_structural_errors(overrides, code):
    assert code_of(make(**overrides)) == code


def test_version_matches_manifest():
    import json
    from pathlib import Path

    from custom_components.skedha.const import VERSION

    manifest = Path(__file__).parents[1] / "custom_components/skedha/manifest.json"
    assert json.loads(manifest.read_text())["version"] == VERSION
